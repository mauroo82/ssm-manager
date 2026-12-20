"""Real-browser XSS regression test for static/js/app.js.

Loads tests/browser/xss_harness.html in headless Microsoft Edge (the same
Chromium engine as the WebView2 window used by the app). The harness feeds
app.js instances, connections, detail rows, toasts and a decrypted password
containing XSS payloads, clicks every inline-handler button, and reports how
many payloads executed. The expected count is zero.

Run from the project root with:
    python -m unittest discover -s tests -t .

The test is skipped when Edge is not installed.
"""

import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "tests" / "browser" / "xss_harness.html"

# Usual Edge install locations on Windows.
EDGE_CANDIDATES = [
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    / "Microsoft" / "Edge" / "Application" / "msedge.exe",
]
EDGE = next((p for p in EDGE_CANDIDATES if p.is_file()), None)

# Line written by the harness through console.log (captured in Edge's log file).
RESULT_RE = re.compile(r"RESULT XSS=(\d+) CALLS=(\d+) ?([^\"]*)")


@unittest.skipIf(EDGE is None, "Microsoft Edge not installed")
class XssBrowserTest(unittest.TestCase):
    """Render attacker-controlled data with the real app.js in a real browser."""

    def test_no_payload_executes(self) -> None:
        # Edge may keep its profile files locked for a moment after the run;
        # a leftover temp folder is harmless, so cleanup errors are ignored.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            # Harness + the exact files the app ships with.
            shutil.copy(HARNESS, tmp_path / "harness.html")
            shutil.copy(ROOT / "static" / "js" / "app.js", tmp_path / "app_under_test.js")
            shutil.copy(
                ROOT / "static" / "vendor" / "bootstrap" / "js" / "bootstrap.bundle.min.js",
                tmp_path / "bootstrap.bundle.min.js",
            )
            log_file = tmp_path / "edge.log"

            # Edge is a GUI-subsystem app on Windows (no usable stdout), so the
            # result is read from its log file, where console.log lines land.
            subprocess.run(
                [
                    str(EDGE), "--headless=new", "--disable-gpu", "--no-first-run",
                    f"--user-data-dir={tmp_path / 'profile'}",
                    "--allow-file-access-from-files",
                    "--virtual-time-budget=5000",
                    "--enable-logging", "--v=0", f"--log-file={log_file}",
                    (tmp_path / "harness.html").as_uri(),
                ],
                timeout=90,
                capture_output=True,
                check=False,
            )
            # msedge.exe can hand off to a background browser process and
            # return immediately: poll the log until the harness reports.
            match = None
            deadline = time.monotonic() + 60
            while match is None and time.monotonic() < deadline:
                if log_file.is_file():
                    match = RESULT_RE.search(
                        log_file.read_text(encoding="utf-8", errors="replace")
                    )
                if match is None:
                    time.sleep(0.5)

        self.assertIsNotNone(match, "harness did not report a result")
        executed, calls, errors = int(match.group(1)), int(match.group(2)), match.group(3)
        self.assertEqual(errors.strip(), "", f"harness errors: {errors}")
        self.assertEqual(executed, 0, f"{executed} XSS payload(s) executed")
        # Buttons must still work: each inline handler reached its app method.
        self.assertGreaterEqual(calls, 13)


if __name__ == "__main__":
    unittest.main()
