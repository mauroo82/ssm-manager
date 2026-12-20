"""Generate a CycloneDX SBOM of what is actually bundled in the SSM Manager exe.

Why a custom generator
----------------------
Generic tools describe a whole Python environment, but the build venv also
contains development tools (PyInstaller, Pillow, PyMuPDF, ...) that are NOT
shipped. Conversely, PyInstaller keeps ``*.dist-info`` metadata for only a few
of the packages it bundles, so the exe alone cannot be inspected either.

This script reads PyInstaller's own build analysis:

* ``PYZ-00.toc``     - every pure-Python module compiled into the exe archive;
* ``COLLECT-00.toc`` - every file placed next to the exe (DLLs, .pyd, data).

Each bundled file's *source path* is matched against the RECORD files written
by pip for every installed distribution, which tells exactly which package
(and version) it came from. Files from the Python installation map to the
CPython runtime, files from ``static/vendor`` to the vendored front-end
libraries (``static/vendor/vendor-manifest.json``), the rest of the project to
the application itself, and the exe launcher to the PyInstaller bootloader.

Must be run with the SAME interpreter/venv used for the build, right after
``pyinstaller`` (build.ps1 does this).

Usage:
    python generate_sbom.py --installer installer/SSM-Manager-vX.Y-setup.exe \
        --output installer/sbom.cdx.json --check-vulns

Exit codes: 0 = OK, 1 = error, 2 = known vulnerabilities found (--check-vulns).
"""

import argparse
import ast
import datetime
import hashlib
import importlib.metadata as md
import json
import os
import platform
import re
import sqlite3
import ssl
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Optional

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

# CycloneDX specification version produced by this script.
SPEC_VERSION = "1.5"

# OSV.dev batch API (public, no key) used for the vulnerability check.
OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"
OSV_VULN_URL = "https://api.osv.dev/v1/vulns/"
OSV_TIMEOUT_SECONDS = 30

# Project metadata for the root component.
APP_NAME = "SSM Manager"
APP_PURL_BASE = "pkg:github/mauroo82/ssm-manager"
APP_REPO_URL = "https://github.com/mauroo82/ssm-manager"


def norm(path: str) -> str:
    """Normalise a filesystem path for comparisons on Windows (case, slashes)."""
    return os.path.normcase(os.path.abspath(path))


def load_toc_entries(toc_file: Path) -> list:
    """Read a PyInstaller ``.toc`` file and return its list of entries.

    TOC files are Python literals (tuples/lists of strings), so they are parsed
    with ``ast.literal_eval`` - never executed.

    Args:
        toc_file: Path to e.g. ``build/SSM Manager/COLLECT-00.toc``.

    Returns:
        The list of ``(name, source_path, typecode)`` tuples.
    """
    data = ast.literal_eval(toc_file.read_text(encoding="utf-8"))
    for item in data:
        if isinstance(item, list):
            return item
    raise ValueError(f"No entry list found in {toc_file}")


def index_installed_files() -> dict:
    """Map every file installed by pip in this environment to its distribution.

    Returns:
        Dict ``normalised absolute path -> importlib.metadata.Distribution``.
    """
    index = {}
    for dist in md.distributions():
        for rel in dist.files or []:
            index[norm(str(dist.locate_file(rel)))] = dist
    return index


def purl_pypi(name: str, version: str) -> str:
    """Package URL for a PyPI distribution (name canonicalised per PEP 503)."""
    return f"pkg:pypi/{canonicalize_name(name)}@{version}"


def dist_licenses(dist: md.Distribution) -> list:
    """Extract license information from a distribution's metadata.

    Preference order: ``License-Expression`` (SPDX, PEP 639), a short
    ``License`` field, then ``License ::`` trove classifiers.

    Returns:
        A CycloneDX ``licenses`` array (possibly empty).
    """
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return [{"expression": expression.strip()}]
    text = (meta.get("License") or "").strip()
    if text and len(text) <= 100 and "\n" not in text:
        return [{"license": {"name": text}}]
    names = [
        c.split(" :: ")[-1]
        for c in (meta.get_all("Classifier") or [])
        if c.startswith("License ::")
    ]
    return [{"license": {"name": n}} for n in dict.fromkeys(names)]


def version_from_text(text: str) -> str:
    """Return the first dotted version number found in ``text`` (or 'unknown')."""
    match = re.search(r"\d+\.\d+(?:\.\d+)*[a-z]?", text or "")
    return match.group(0) if match else "unknown"


class Collector:
    """Classifies bundled files and accumulates SBOM components."""

    def __init__(self, project_root: Path, build_dir: Path, vendor_manifest: dict):
        self.project_root = norm(str(project_root))
        self.vendor_root = norm(str(project_root / "static" / "vendor"))
        self.build_dir = norm(str(build_dir))
        self.base_prefix = norm(sys.base_prefix)
        self.file_index = index_installed_files()
        self.vendor = {c["path"]: c for c in vendor_manifest["components"]}
        # bom-ref -> number of bundled files, per category.
        self.dists: dict = {}          # canonical name -> [Distribution, file count]
        self.python_files = 0
        self.app_files = 0
        self.bootloader_files = 0
        self.vendor_files: dict = {}   # vendor path -> file count
        self.native_libs: set = set()  # lowercase DLL names from the Python install
        self.unmapped: list = []

    def add(self, source: str, typecode: str) -> None:
        """Attribute one bundled file (by its source path) to a component."""
        path = norm(source)
        dist = self.file_index.get(path)
        if dist is not None:
            key = canonicalize_name(dist.metadata["Name"])
            self.dists.setdefault(key, [dist, 0])[1] += 1
        elif typecode == "EXECUTABLE" or path.startswith(self.build_dir):
            # The exe launcher and files PyInstaller generates (base_library.zip
            # holds stdlib modules; it is counted as Python runtime below).
            if path.endswith("base_library.zip"):
                self.python_files += 1
            else:
                self.bootloader_files += 1
        elif path.startswith(self.base_prefix):
            self.python_files += 1
            self.native_libs.add(os.path.basename(path).lower())
        elif path.startswith(self.vendor_root + os.sep):
            top = Path(path).relative_to(self.vendor_root).parts[0]
            if top in self.vendor:
                self.vendor_files[top] = self.vendor_files.get(top, 0) + 1
            else:
                self.app_files += 1   # README / manifest shipped with the app
        elif path.startswith(self.project_root + os.sep) and not self._in_venv(path):
            self.app_files += 1
        else:
            # Includes files of a venv inside the project (e.g. .venv-build)
            # that no RECORD claims: never counted as application code.
            self.unmapped.append(source)

    def _in_venv(self, path: str) -> bool:
        """True if ``path`` lies in a virtualenv or site-packages directory.

        Build venvs live inside the project folder (.venv-build), so a plain
        "under the project root" test would wrongly count their packages as
        application files when they cannot be matched to a distribution.
        """
        relative = Path(path).relative_to(self.project_root).parts
        return any(part.startswith(".venv") or part == "site-packages"
                   for part in relative)


def file_sha256(path: Path) -> str:
    """SHA-256 hex digest of a file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_app_version(project_root: Path) -> str:
    """Read ``__version__`` from version.py without importing project code."""
    tree = ast.parse((project_root / "version.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and node.targets[0].id == "__version__":
            return node.value.value
    raise ValueError("__version__ not found in version.py")


def direct_requirements(project_root: Path) -> set:
    """Canonical names listed in requirements.txt (the app's direct deps)."""
    names = set()
    for line in (project_root / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            try:
                names.add(canonicalize_name(Requirement(line).name))
            except InvalidRequirement:
                pass
    return names


def build_sbom(collector: Collector, project_root: Path,
               installer: Optional[Path]) -> dict:
    """Assemble the CycloneDX document from the classified files."""
    app_version = read_app_version(project_root)
    root_ref = f"{APP_PURL_BASE}@{app_version}"
    components, dependencies = [], []

    # --- Python distributions ------------------------------------------------
    included = {}
    for key, (dist, count) in sorted(collector.dists.items()):
        name, version = dist.metadata["Name"], dist.version
        ref = purl_pypi(name, version)
        included[key] = ref
        comp = {
            "type": "library",
            "bom-ref": ref,
            "name": name,
            "version": version,
            "purl": ref,
            "properties": [{"name": "ssm:bundled-files", "value": str(count)}],
        }
        licenses = dist_licenses(dist)
        if licenses:
            comp["licenses"] = licenses
        summary = dist.metadata.get("Summary")
        if summary:
            comp["description"] = summary.strip()
        components.append(comp)

    # Dependency edges between bundled packages (markers evaluated for this
    # platform, extras ignored: only what the build actually pulled in).
    for key, (dist, _count) in sorted(collector.dists.items()):
        depends = set()
        for raw in dist.requires or []:
            try:
                req = Requirement(raw)
            except InvalidRequirement:
                continue
            if req.marker and not req.marker.evaluate({"extra": ""}):
                continue
            target = included.get(canonicalize_name(req.name))
            if target:
                depends.add(target)
        dependencies.append({"ref": included[key], "dependsOn": sorted(depends)})

    # --- CPython runtime and the native libraries it ships --------------------
    py_version = platform.python_version()
    python_ref = f"pkg:generic/python@{py_version}"
    components.append({
        "type": "platform",
        "bom-ref": python_ref,
        "name": "CPython",
        "version": py_version,
        "purl": python_ref,
        "licenses": [{"expression": "PSF-2.0"}],
        "description": "Python runtime and standard library embedded in the exe",
        "properties": [{"name": "ssm:bundled-files", "value": str(collector.python_files)}],
    })
    python_deps = []
    if any(n.startswith(("libcrypto", "libssl", "_ssl")) for n in collector.native_libs):
        ref = f"pkg:generic/openssl@{version_from_text(ssl.OPENSSL_VERSION)}?package-id=cpython"
        components.append({
            "type": "library", "bom-ref": ref, "name": "OpenSSL",
            "version": version_from_text(ssl.OPENSSL_VERSION), "purl": ref,
            "licenses": [{"expression": "Apache-2.0"}],
            "description": f"Shipped with CPython ({ssl.OPENSSL_VERSION})",
        })
        python_deps.append(ref)
    if any(n.startswith(("sqlite3", "_sqlite3")) for n in collector.native_libs):
        ref = f"pkg:generic/sqlite@{sqlite3.sqlite_version}?package-id=cpython"
        components.append({
            "type": "library", "bom-ref": ref, "name": "SQLite",
            "version": sqlite3.sqlite_version, "purl": ref,
            "licenses": [{"license": {"name": "Public Domain"}}],
            "description": "Shipped with CPython",
        })
        python_deps.append(ref)
    dependencies.append({"ref": python_ref, "dependsOn": python_deps})

    # OpenSSL statically linked into the cryptography wheel (separate copy).
    if "cryptography" in collector.dists:
        try:
            from cryptography.hazmat.backends.openssl.backend import backend
            text = backend.openssl_version_text()
            ref = f"pkg:generic/openssl@{version_from_text(text)}?package-id=cryptography"
            components.append({
                "type": "library", "bom-ref": ref, "name": "OpenSSL",
                "version": version_from_text(text), "purl": ref,
                "licenses": [{"expression": "Apache-2.0"}],
                "description": f"Statically linked in the cryptography wheel ({text})",
            })
            for dep in dependencies:
                if dep["ref"] == included["cryptography"]:
                    dep["dependsOn"] = sorted(set(dep["dependsOn"]) | {ref})
        except ImportError:
            pass

    # --- PyInstaller bootloader (the exe launcher itself) ---------------------
    pyinstaller_ref = None
    if collector.bootloader_files:
        try:
            pi_version = md.version("pyinstaller")
            pyinstaller_ref = purl_pypi("pyinstaller", pi_version)
            components.append({
                "type": "application",
                "bom-ref": pyinstaller_ref,
                "name": "PyInstaller bootloader",
                "version": pi_version,
                "purl": pyinstaller_ref,
                "licenses": [{"expression": "GPL-2.0-or-later WITH Bootloader-exception"}],
                "description": "Executable launcher generated by PyInstaller (only the bootloader is shipped)",
            })
            dependencies.append({"ref": pyinstaller_ref, "dependsOn": []})
        except md.PackageNotFoundError:
            pass

    # --- Vendored front-end libraries ----------------------------------------
    vendor_refs = []
    for path, info in collector.vendor.items():
        if path not in collector.vendor_files:
            continue
        integrity = info["npm_integrity"].split("-", 1)[1]
        import base64
        components.append({
            "type": "library",
            "bom-ref": info["purl"],
            "name": info["name"],
            "version": info["version"],
            "purl": info["purl"],
            "licenses": [{"expression": info["license"]}],
            "hashes": [{"alg": "SHA-512", "content": base64.b64decode(integrity).hex()}],
            "externalReferences": [{"type": "website", "url": info["website"]}],
            "description": "Vendored front-end library (static/vendor), npm package tarball hash",
            "properties": [{"name": "ssm:bundled-files",
                            "value": str(collector.vendor_files[path])}],
        })
        dependencies.append({"ref": info["purl"], "dependsOn": []})
        vendor_refs.append(info["purl"])

    # --- Root component (the application) ------------------------------------
    direct = direct_requirements(project_root)
    root_depends = sorted(
        {ref for key, ref in included.items() if key in direct}
        | {python_ref} | set(vendor_refs)
        | ({pyinstaller_ref} if pyinstaller_ref else set())
    )
    dependencies.insert(0, {"ref": root_ref, "dependsOn": root_depends})

    root = {
        "type": "application",
        "bom-ref": root_ref,
        "name": APP_NAME,
        "version": app_version,
        "purl": root_ref,
        "licenses": [{"license": {"name": "See repository LICENSE"}}],
        "externalReferences": [
            {"type": "vcs", "url": APP_REPO_URL},
            {"type": "distribution", "url": f"{APP_REPO_URL}/releases/tag/{app_version}"},
        ],
        "properties": [{"name": "ssm:app-files", "value": str(collector.app_files)}],
    }
    if installer is not None and installer.is_file():
        root["hashes"] = [{"alg": "SHA-256", "content": file_sha256(installer)}]
        root["properties"].append({"name": "ssm:installer", "value": installer.name})

    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.datetime.now(datetime.timezone.utc)
            .replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "tools": {"components": [{
                "type": "application", "name": "generate_sbom.py",
                "version": app_version,
                "description": "SSM Manager SBOM generator (PyInstaller analysis based)",
            }]},
            "component": root,
            "properties": [
                {"name": "ssm:unmapped-files", "value": str(len(collector.unmapped))},
            ],
        },
        "components": components,
        "dependencies": dependencies,
    }


def check_vulnerabilities(sbom: dict) -> Optional[list]:
    """Query OSV.dev for every PyPI / npm component of the SBOM.

    Returns:
        A list of CycloneDX ``vulnerabilities`` entries (empty if none), or
        None when OSV could not be reached (check skipped, build not blocked).
    """
    targets = []
    for comp in sbom["components"]:
        purl = comp.get("purl", "")
        if purl.startswith("pkg:pypi/"):
            targets.append((comp, "PyPI"))
        elif purl.startswith("pkg:npm/"):
            targets.append((comp, "npm"))
    body = {"queries": [
        {"package": {"name": c["name"], "ecosystem": eco}, "version": c["version"]}
        for c, eco in targets
    ]}
    try:
        request = urllib.request.Request(
            OSV_BATCH_URL, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=OSV_TIMEOUT_SECONDS) as resp:
            results = json.loads(resp.read())["results"]
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        print(f"WARNING: vulnerability check skipped (OSV unreachable: {exc})")
        return None

    found = {}
    for (comp, _eco), result in zip(targets, results):
        for vuln in result.get("vulns") or []:
            entry = found.setdefault(vuln["id"], {
                "id": vuln["id"],
                "source": {"name": "OSV", "url": f"https://osv.dev/vulnerability/{vuln['id']}"},
                "affects": [],
            })
            entry["affects"].append({"ref": comp["bom-ref"]})
    # Fetch a short summary for each vulnerability (best effort).
    for vuln_id, entry in found.items():
        try:
            with urllib.request.urlopen(OSV_VULN_URL + vuln_id,
                                        timeout=OSV_TIMEOUT_SECONDS) as resp:
                detail = json.loads(resp.read())
            entry["description"] = (detail.get("summary") or "")[:300]
        except (urllib.error.URLError, OSError, ValueError):
            pass
    return list(found.values())


def main(argv: Optional[list] = None) -> int:
    """Command-line entry point. See the module docstring for usage."""
    project_root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--build-dir", type=Path,
                        default=project_root / "build" / "SSM Manager",
                        help="PyInstaller work dir containing PYZ-00.toc / COLLECT-00.toc")
    parser.add_argument("--installer", type=Path, default=None,
                        help="Installer .exe whose SHA-256 is recorded in the SBOM")
    parser.add_argument("--output", type=Path, required=True,
                        help="Where to write the CycloneDX JSON")
    parser.add_argument("--check-vulns", action="store_true",
                        help="Query OSV.dev; exit 2 if known vulnerabilities are found")
    args = parser.parse_args(argv)

    pyz_toc = args.build_dir / "PYZ-00.toc"
    collect_toc = args.build_dir / "COLLECT-00.toc"
    for toc in (pyz_toc, collect_toc):
        if not toc.is_file():
            print(f"ERROR: {toc} not found - run PyInstaller first.")
            return 1

    manifest = json.loads(
        (project_root / "static" / "vendor" / "vendor-manifest.json").read_text(encoding="utf-8")
    )
    collector = Collector(project_root, args.build_dir, manifest)
    for name, source, typecode in load_toc_entries(pyz_toc):
        collector.add(source, typecode)
    for name, source, typecode in load_toc_entries(collect_toc):
        collector.add(source, typecode)

    sbom = build_sbom(collector, project_root, args.installer)

    vulns = check_vulnerabilities(sbom) if args.check_vulns else None
    if vulns:
        sbom["vulnerabilities"] = vulns

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(sbom, indent=2) + "\n", encoding="utf-8")

    pypi = sum(1 for c in sbom["components"] if c["purl"].startswith("pkg:pypi/"))
    print(f"SBOM written: {args.output} ({len(sbom['components'])} components, "
          f"{pypi} Python packages)")
    if collector.unmapped:
        # An incomplete SBOM must never be published. The usual cause is running
        # this script with a different interpreter/venv than the one used for
        # the PyInstaller build (file paths then do not match any RECORD).
        print(f"ERROR: {len(collector.unmapped)} bundled file(s) not attributed to "
              f"any component (first 20 below). Run generate_sbom.py with the "
              f"Python of the venv used for the build (.venv-build).")
        for path in collector.unmapped[:20]:
            print(f"   {path}")
        return 1
    if args.check_vulns:
        if vulns is None:
            print("Vulnerability check: SKIPPED (offline)")
        elif vulns:
            print(f"Vulnerability check: {len(vulns)} KNOWN VULNERABILITIES")
            for v in vulns:
                refs = ", ".join(a["ref"] for a in v["affects"])
                print(f"   {v['id']}  {refs}  {v.get('description', '')[:100]}")
            return 2
        else:
            print("Vulnerability check: no known vulnerabilities (OSV.dev)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
