"""Tests for generate_sbom.py.

Run from the project root with:
    python -m unittest discover -s tests -t .

The integration test needs a PyInstaller build (build/SSM Manager/*.toc,
produced by build.ps1) and is skipped otherwise. Schema validation needs the
dev dependency cyclonedx-python-lib (requirements-dev.txt).
"""

import json
import tempfile
import unittest
from pathlib import Path

import generate_sbom as gs

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "build" / "SSM Manager"
HAS_BUILD = (BUILD_DIR / "PYZ-00.toc").is_file() and (BUILD_DIR / "COLLECT-00.toc").is_file()

try:
    from cyclonedx.schema import SchemaVersion
    from cyclonedx.validation.json import JsonStrictValidator
    HAS_VALIDATOR = True
except ImportError:
    HAS_VALIDATOR = False


class HelperTests(unittest.TestCase):
    def test_purl_is_canonical(self) -> None:
        self.assertEqual(gs.purl_pypi("Flask", "3.1.3"), "pkg:pypi/flask@3.1.3")
        self.assertEqual(gs.purl_pypi("jaraco.text", "4.2.0"), "pkg:pypi/jaraco-text@4.2.0")
        self.assertEqual(gs.purl_pypi("typing_extensions", "4.15.0"),
                         "pkg:pypi/typing-extensions@4.15.0")

    def test_version_from_text(self) -> None:
        self.assertEqual(gs.version_from_text("OpenSSL 3.0.13 30 Jan 2024"), "3.0.13")
        self.assertEqual(gs.version_from_text("no version"), "unknown")

    def test_app_version_read_without_import(self) -> None:
        namespace: dict = {}
        exec((ROOT / "version.py").read_text(encoding="utf-8"), namespace)
        self.assertEqual(gs.read_app_version(ROOT), namespace["__version__"])

    def test_missing_build_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = gs.main(["--build-dir", tmp, "--output", str(Path(tmp) / "x.json")])
        self.assertEqual(code, 1)


@unittest.skipUnless(HAS_BUILD, "no PyInstaller build found (run build.ps1)")
class GeneratedSbomTests(unittest.TestCase):
    """Generate an SBOM from the real build and check its content."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name) / "sbom.cdx.json"
        code = gs.main(["--build-dir", str(BUILD_DIR), "--output", str(out)])
        assert code == 0, code
        cls.raw = out.read_text(encoding="utf-8")
        cls.sbom = json.loads(cls.raw)
        cls.names = {c["name"].lower(): c for c in cls.sbom["components"]}

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    @unittest.skipUnless(HAS_VALIDATOR, "cyclonedx-python-lib not installed")
    def test_valid_cyclonedx_schema(self) -> None:
        errors = JsonStrictValidator(SchemaVersion.V1_5).validate_str(self.raw)
        self.assertIsNone(errors, errors)

    def test_every_bundled_file_is_attributed(self) -> None:
        props = {p["name"]: p["value"] for p in self.sbom["metadata"]["properties"]}
        self.assertEqual(props["ssm:unmapped-files"], "0")

    def test_runtime_dependencies_present(self) -> None:
        for name in ("boto3", "botocore", "urllib3", "flask", "werkzeug", "jinja2",
                     "cryptography", "psutil", "pywebview", "pythonnet", "clr_loader",
                     "cpython", "bootstrap", "bootstrap-icons", "pyinstaller bootloader"):
            with self.subTest(name=name):
                self.assertIn(name, self.names)

    def test_dev_tools_not_listed(self) -> None:
        """Tools in the venv but not in the exe must not appear."""
        for name in ("pillow", "pymupdf", "cairosvg", "svglib", "reportlab", "pip",
                     "pyinstaller", "cyclonedx-python-lib", "jsonschema"):
            with self.subTest(name=name):
                self.assertNotIn(name, self.names)

    def test_versions_match_requirements_pins(self) -> None:
        """Pinned security fixes must be what is actually bundled."""
        self.assertEqual(self.names["cryptography"]["version"], "51.0.1")
        self.assertEqual(self.names["urllib3"]["version"], "2.8.1")
        self.assertEqual(self.names["werkzeug"]["version"], "3.1.9")

    def test_vendored_libraries_carry_npm_hash(self) -> None:
        for name in ("bootstrap", "bootstrap-icons"):
            hashes = self.names[name]["hashes"]
            self.assertEqual(hashes[0]["alg"], "SHA-512")
            self.assertEqual(len(hashes[0]["content"]), 128)

    def test_openssl_versions_reported(self) -> None:
        """Both OpenSSL copies (CPython's and cryptography's) are listed."""
        openssl = [c for c in self.sbom["components"] if c["name"] == "OpenSSL"]
        self.assertEqual(len(openssl), 2)

    def test_root_component(self) -> None:
        root = self.sbom["metadata"]["component"]
        self.assertEqual(root["name"], "SSM Manager")
        self.assertEqual(root["version"], gs.read_app_version(ROOT))
        refs = {c["bom-ref"] for c in self.sbom["components"]} | {root["bom-ref"]}
        for dep in self.sbom["dependencies"]:
            self.assertIn(dep["ref"], refs)
            for target in dep["dependsOn"]:
                self.assertIn(target, refs)


if __name__ == "__main__":
    unittest.main()
