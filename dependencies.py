"""Detection of the external command-line tools SSM sessions depend on.

Why this module exists
----------------------
Listing profiles, connecting and listing instances use boto3, which is bundled
in the exe, so the app looks fully functional on a machine without the AWS
CLI. Every *session* (SSH, RDP, port forwarding, file transfer), however, runs
``aws ssm start-session``, which in turn launches ``session-manager-plugin``.
If either tool is missing, the session fails in a hidden console and the user
gets no useful feedback.

This module detects both tools exactly the way the session commands will find
them (through the PATH of the running app) so that:

* the UI can show a banner at startup with links to the official AWS
  installation guides;
* the session routes can refuse to start with a clear error message instead of
  reporting a "started" session that silently dies.

Note: installers update the system PATH, but a process only sees the PATH it
was started with. After installing a tool, the app must be restarted.
"""

import logging
import shutil
import subprocess
from typing import Optional

# Official AWS installation guides (Windows), shown in the UI banner.
AWS_CLI_INSTALL_URL = (
    "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
)
SSM_PLUGIN_INSTALL_URL = (
    "https://docs.aws.amazon.com/systems-manager/latest/userguide/"
    "install-plugin-windows.html"
)

# Seconds allowed for "<tool> --version". The AWS CLI v2 can take a couple of
# seconds on a cold start; a hung tool must never block the UI indefinitely.
VERSION_TIMEOUT_SECONDS = 15

# Tools required by every SSM session, in the order they are reported.
# key -> (executable name looked up in PATH, display name, install guide URL)
SESSION_TOOLS = {
    "aws_cli": ("aws", "AWS CLI", AWS_CLI_INSTALL_URL),
    "session_manager_plugin": (
        "session-manager-plugin",
        "AWS Session Manager Plugin",
        SSM_PLUGIN_INSTALL_URL,
    ),
}


class MissingDependencyError(RuntimeError):
    """Raised when a tool required to start an SSM session is not installed."""


def _read_version(executable: str) -> Optional[str]:
    """Run ``<executable> --version`` and return the first output line.

    Args:
        executable: Full path of the tool, as resolved by ``shutil.which``.

    Returns:
        The first non-empty output line (e.g. ``'aws-cli/2.15.17 ...'`` or
        ``'1.2.694.0'``), or None if the tool could not be run.
    """
    try:
        result = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_SECONDS,
            # No console window flash; stdin closed because the frozen
            # --noconsole exe has no valid stdin handle to inherit.
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.warning(f"Could not run {executable} --version: {exc}")
        return None
    if result.returncode != 0:
        logging.warning(f"{executable} --version exited with code {result.returncode}")
        return None
    output = (result.stdout or result.stderr or "").strip()
    return output.splitlines()[0] if output else ""


def check_dependencies(include_versions: bool = True) -> dict:
    """Report whether each tool required by SSM sessions is available.

    Args:
        include_versions: When True, also run ``--version`` on each tool found
            (slower, used for the startup banner). When False, only the PATH
            lookup is done (fast, used before every session start).

    Returns:
        A dict with:
            ``all_ok`` (bool): True when every tool was found (and, if checked,
            its version could be read);
            ``tools`` (list[dict]): one entry per tool with ``key``, ``name``,
            ``found`` (bool), ``path`` (str or None), ``version`` (str or
            None) and ``install_url`` (str).
    """
    tools = []
    for key, (exe_name, display_name, install_url) in SESSION_TOOLS.items():
        # shutil.which honours PATH and PATHEXT (finds aws.exe or aws.cmd),
        # i.e. exactly what cmd.exe / PowerShell will run for the session.
        path = shutil.which(exe_name)
        version = None
        found = path is not None
        if found and include_versions:
            version = _read_version(path)
            # Present on PATH but not runnable (broken install): treat as missing.
            found = version is not None
        tools.append({
            "key": key,
            "name": display_name,
            "found": found,
            "path": path,
            "version": version,
            "install_url": install_url,
        })
    all_ok = all(tool["found"] for tool in tools)
    if not all_ok:
        missing = ", ".join(t["name"] for t in tools if not t["found"])
        logging.warning(f"Missing session dependencies: {missing}")
    return {"all_ok": all_ok, "tools": tools}


def require_session_tools() -> None:
    """Ensure the AWS CLI and the Session Manager Plugin are on PATH.

    Called by every route that starts an SSM session, before any process is
    launched. Only the fast PATH lookup is performed.

    Raises:
        MissingDependencyError: With a user-facing message naming each missing
            tool and where to install it from.
    """
    report = check_dependencies(include_versions=False)
    missing = [tool for tool in report["tools"] if not tool["found"]]
    if missing:
        names = " and ".join(tool["name"] for tool in missing)
        raise MissingDependencyError(
            f"{names} not installed (or not on PATH). Install from the official "
            f"AWS guide shown in the banner, then restart SSM Manager."
        )
