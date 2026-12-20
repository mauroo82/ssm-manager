"""Tests for dependencies.py and the missing-tool guard on session routes.

Run from the project root with:
    python -m unittest discover -s tests -t .
"""

import shutil
import subprocess
import unittest
from unittest import mock

import app as app_module
import dependencies as deps
import routes
from security import API_TOKEN, TOKEN_HEADER

GOOD_BASE_URL = f"http://{app_module.SERVER_HOST}:{app_module.SERVER_PORT}"
AUTH = {TOKEN_HEADER: API_TOKEN}
GOOD_ID = "i-0123456789abcdef0"
FAKE_PATHS = {
    "aws": r"C:\Program Files\Amazon\AWSCLIV2\aws.exe",
    "session-manager-plugin":
        r"C:\Program Files\Amazon\SessionManagerPlugin\bin\session-manager-plugin.exe",
}


def which_with(*present: str):
    """Build a shutil.which replacement that only 'finds' the given tools."""
    return lambda name: FAKE_PATHS[name] if name in present else None


def run_ok(args, **_kwargs):
    """subprocess.run replacement: every '--version' call succeeds."""
    return subprocess.CompletedProcess(args, 0, stdout="tool/1.0\n", stderr="")


class CheckDependenciesTests(unittest.TestCase):
    """Detection logic, with PATH lookup and process execution mocked."""

    def test_both_present(self) -> None:
        with mock.patch.object(deps.shutil, "which", which_with("aws", "session-manager-plugin")), \
             mock.patch.object(deps.subprocess, "run", side_effect=run_ok):
            report = deps.check_dependencies()
        self.assertTrue(report["all_ok"])
        self.assertTrue(all(t["found"] for t in report["tools"]))
        self.assertEqual(report["tools"][0]["version"], "tool/1.0")

    def test_both_missing_point_to_official_aws_guides(self) -> None:
        with mock.patch.object(deps.shutil, "which", which_with()):
            report = deps.check_dependencies()
        self.assertFalse(report["all_ok"])
        urls = {t["key"]: t["install_url"] for t in report["tools"]}
        self.assertEqual(
            urls["aws_cli"],
            "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html",
        )
        self.assertEqual(
            urls["session_manager_plugin"],
            "https://docs.aws.amazon.com/systems-manager/latest/userguide/"
            "install-plugin-windows.html",
        )
        for url in urls.values():
            self.assertTrue(url.startswith("https://docs.aws.amazon.com/"))

    def test_only_plugin_missing(self) -> None:
        """The exact case seen on a fresh PC with only the AWS CLI installed."""
        with mock.patch.object(deps.shutil, "which", which_with("aws")), \
             mock.patch.object(deps.subprocess, "run", side_effect=run_ok):
            report = deps.check_dependencies()
        found = {t["key"]: t["found"] for t in report["tools"]}
        self.assertEqual(found, {"aws_cli": True, "session_manager_plugin": False})
        self.assertFalse(report["all_ok"])

    def test_broken_install_counts_as_missing(self) -> None:
        """On PATH but '--version' fails or hangs: not usable."""
        failures = [
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "boom")),
            mock.Mock(side_effect=subprocess.TimeoutExpired("aws", 15)),
            mock.Mock(side_effect=OSError("bad exe")),
        ]
        for runner in failures:
            with self.subTest(runner=runner), \
                 mock.patch.object(deps.shutil, "which", which_with("aws", "session-manager-plugin")), \
                 mock.patch.object(deps.subprocess, "run", runner):
                self.assertFalse(deps.check_dependencies()["all_ok"])

    def test_fast_mode_does_not_run_processes(self) -> None:
        with mock.patch.object(deps.shutil, "which", which_with("aws", "session-manager-plugin")), \
             mock.patch.object(deps.subprocess, "run") as run:
            self.assertTrue(deps.check_dependencies(include_versions=False)["all_ok"])
            run.assert_not_called()

    def test_require_session_tools_message_names_missing_tool(self) -> None:
        with mock.patch.object(deps.shutil, "which", which_with("aws")):
            with self.assertRaises(deps.MissingDependencyError) as ctx:
                deps.require_session_tools()
        self.assertIn("AWS Session Manager Plugin", str(ctx.exception))
        self.assertNotIn("AWS CLI and", str(ctx.exception))
        self.assertIn("restart", str(ctx.exception))

    @unittest.skipUnless(
        shutil.which("aws") and shutil.which("session-manager-plugin"),
        "AWS CLI and Session Manager Plugin not installed on this machine",
    )
    def test_real_tools_on_this_machine(self) -> None:
        """Smoke test against the real tools (no mocks)."""
        report = deps.check_dependencies()
        self.assertTrue(report["all_ok"], report)
        for tool in report["tools"]:
            self.assertTrue(tool["version"])


class SessionRouteGuardTests(unittest.TestCase):
    """Session routes must refuse with 424 and start nothing if tools are missing."""

    def setUp(self) -> None:
        self.client = app_module.app.test_client()
        patches = [
            mock.patch.object(app_module.aws_manager, "get_profiles", return_value=["dev"]),
            mock.patch.object(routes.subprocess, "Popen"),
            mock.patch.object(routes.threading, "Thread"),
            mock.patch.object(deps.shutil, "which", which_with()),  # nothing installed
        ]
        self.mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)

    def post(self, path: str, body: dict):
        return self.client.post(path, base_url=GOOD_BASE_URL, headers=AUTH, json=body)

    def test_all_session_routes_return_424(self) -> None:
        good = {"profile": "dev", "region": "eu-west-1"}
        with mock.patch.object(routes, "validate_local_dir", return_value="C:\\tmp"):
            cases = [
                (f"/api/ssh/{GOOD_ID}", good),
                (f"/api/rdp/{GOOD_ID}", good),
                (f"/api/custom-port/{GOOD_ID}", {**good, "mode": "local", "remote_port": "80"}),
                (f"/api/transfer/{GOOD_ID}", {**good, "direction": "download",
                                              "remote_user": "ec2-user",
                                              "remote_path": "/tmp/f",
                                              "local_path": "C:\\tmp"}),
            ]
            for path, body in cases:
                with self.subTest(path=path):
                    resp = self.post(path, body)
                    self.assertEqual(resp.status_code, 424, resp.get_data(as_text=True))
                    self.assertIn("not installed", resp.get_json()["error"])
        self.mocks[1].assert_not_called()   # Popen
        self.mocks[2].assert_not_called()   # Thread (transfer worker)

    def test_validation_errors_still_take_precedence(self) -> None:
        resp = self.post(f"/api/ssh/{GOOD_ID}", {"profile": "dev", "region": "x;calc"})
        self.assertEqual(resp.status_code, 400)

    def test_dependencies_endpoint(self) -> None:
        resp = self.client.get("/api/dependencies", base_url=GOOD_BASE_URL, headers=AUTH)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertFalse(data["all_ok"])
        self.assertEqual(len(data["tools"]), 2)

    def test_dependencies_endpoint_requires_token(self) -> None:
        resp = self.client.get("/api/dependencies", base_url=GOOD_BASE_URL)
        self.assertEqual(resp.status_code, 403)


if __name__ == "__main__":
    unittest.main()
