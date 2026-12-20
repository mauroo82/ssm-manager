"""Verify that the build venv contains ONLY what requirements.txt needs.

Why
---
PyInstaller bundles optional modules it can import from the build environment.
If development tools (or anything else) are installed in the build venv, they
may silently end up inside the exe: on 2026-12-20 installing a dev-only SBOM
validator made ``idna`` appear in the bundle. Official builds therefore use a
dedicated clean venv (``.venv-build``) and build.ps1 runs this check first.

Checks (run with the build venv's Python):

1. every package pinned with ``==`` in requirements.txt is installed at exactly
   that version;
2. every installed distribution is either required (directly or transitively,
   with environment markers evaluated) or packaging tooling (pip);
3. the interpreter is Python 3.14 or newer.

Exit code 0 = clean, 1 = problems found (listed on stdout).
"""

import importlib.metadata as md
import sys
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

# Minimum Python for official builds (3.12 shipped an end-of-life OpenSSL 3.0).
MIN_PYTHON = (3, 14)

# Installed in every venv by "python -m venv"; never imported by the app.
ALWAYS_ALLOWED = {"pip"}


def read_requirements(path: Path) -> list:
    """Parse requirements.txt into packaging Requirement objects."""
    reqs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            reqs.append(Requirement(line))
        except InvalidRequirement:
            print(f"WARNING: cannot parse requirement line: {line}")
    return reqs


def installed_distributions() -> dict:
    """Map canonical name -> Distribution for everything in this venv."""
    return {canonicalize_name(d.metadata["Name"]): d for d in md.distributions()}


def required_closure(roots: list, installed: dict) -> set:
    """Canonical names of the roots and all their transitive dependencies.

    Environment markers are evaluated for this interpreter/platform and extras
    are ignored, mirroring what "pip install -r requirements.txt" pulls in.
    """
    needed, stack = set(), [canonicalize_name(r.name) for r in roots]
    while stack:
        name = stack.pop()
        if name in needed:
            continue
        needed.add(name)
        dist = installed.get(name)
        for raw in (dist.requires or []) if dist else []:
            try:
                req = Requirement(raw)
            except InvalidRequirement:
                continue
            if req.marker and not req.marker.evaluate({"extra": ""}):
                continue
            stack.append(canonicalize_name(req.name))
    return needed


def main() -> int:
    """Run all checks and print a report. See module docstring."""
    problems = []
    if sys.version_info[:2] < MIN_PYTHON:
        problems.append(
            f"Python {sys.version.split()[0]} is too old: official builds need "
            f"{'.'.join(map(str, MIN_PYTHON))}+"
        )

    root = Path(__file__).resolve().parent
    reqs = read_requirements(root / "requirements.txt")
    installed = installed_distributions()

    # 1. Pinned versions installed exactly.
    for req in reqs:
        name = canonicalize_name(req.name)
        dist = installed.get(name)
        if dist is None:
            problems.append(f"missing: {req.name} (pip install -r requirements.txt)")
            continue
        pins = [s.version for s in req.specifier if s.operator == "=="]
        if pins and dist.version != pins[0]:
            problems.append(f"version mismatch: {req.name} {dist.version} installed, "
                            f"{pins[0]} required")

    # 2. Nothing extra.
    extras = sorted(set(installed) - required_closure(reqs, installed) - ALWAYS_ALLOWED)
    for name in extras:
        problems.append(f"not required by requirements.txt (would risk being "
                        f"bundled): {name} {installed[name].version}")

    print(f"Build venv: {sys.prefix} (Python {sys.version.split()[0]}, "
          f"{len(installed)} packages)")
    if problems:
        print("Build environment is NOT clean:")
        for problem in problems:
            print(f"   - {problem}")
        print("Fix: delete .venv-build and recreate it with only requirements.txt "
              "(see README, Building from Source).")
        return 1
    print("Build environment is clean.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
