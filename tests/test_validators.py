"""Tests for validators.py and for input validation on the session routes.

Run from the project root with:
    python -m unittest discover -s tests -t .

No AWS call, no real subprocess: subprocess.Popen is replaced by a mock and
the test asserts it is NEVER called when the input is malicious.
"""

import os
import tempfile
import unittest
from unittest import mock

import app as app_module
import routes
import validators as v
from security import API_TOKEN, TOKEN_HEADER

GOOD_BASE_URL = f"http://{app_module.SERVER_HOST}:{app_module.SERVER_PORT}"
AUTH = {TOKEN_HEADER: API_TOKEN}

# Profiles the tests pretend are configured in ~/.aws.
KNOWN_PROFILES = ["dev", "prod-admin", "sso@123456789012"]
GOOD_ID = "i-0123456789abcdef0"

# Shell / option injection payloads for cmd.exe, PowerShell and scp.
INJECTIONS = [
    "x&calc", "x|calc", "x;calc", "x`calc", "$(calc)", "x$(calc)", "x'calc",
    'x"calc', "x calc", "x\ncalc", "x^calc", "x%PATH%", "x>out", "x<in",
    "-oProxyCommand=calc", "@splat", "x,y",
]


class InstanceIdTests(unittest.TestCase):
    def test_valid(self) -> None:
        for value in ("i-0123456789abcdef0", "i-12345678", "mi-0123456789abcdef0"):
            self.assertEqual(v.validate_instance_id(value), value)

    def test_invalid(self) -> None:
        for value in ["", None, 123, "i-XYZ", "i-0123456789ABCDEF0", "i-123",
                      GOOD_ID + "&calc", "i-0123456789abcdef0 "] + INJECTIONS:
            with self.subTest(value=value), self.assertRaises(v.ValidationError):
                v.validate_instance_id(value)


class RegionTests(unittest.TestCase):
    def test_valid(self) -> None:
        for value in ("eu-west-1", "us-east-1", "us-gov-west-1", "ap-southeast-4",
                      "il-central-1", "us-isob-east-1", "cn-north-1"):
            self.assertEqual(v.validate_region(value), value)

    def test_invalid(self) -> None:
        for value in ["", None, "EU-WEST-1", "eu-west", "eu-west-1a",
                      "eu-west-1&calc"] + INJECTIONS:
            with self.subTest(value=value), self.assertRaises(v.ValidationError):
                v.validate_region(value)


class ProfileTests(unittest.TestCase):
    def test_valid_and_known(self) -> None:
        for value in KNOWN_PROFILES:
            self.assertEqual(v.validate_profile(value, KNOWN_PROFILES), value)

    def test_unknown_profile_rejected(self) -> None:
        with self.assertRaises(v.ValidationError):
            v.validate_profile("other", KNOWN_PROFILES)

    def test_dangerous_name_rejected_even_if_configured(self) -> None:
        """A malicious name in ~/.aws/config must not reach the shell."""
        for value in INJECTIONS:
            with self.subTest(value=value), self.assertRaises(v.ValidationError):
                v.validate_profile(value, KNOWN_PROFILES + [value])


class PortTests(unittest.TestCase):
    def test_valid(self) -> None:
        self.assertEqual(v.validate_port("22"), 22)
        self.assertEqual(v.validate_port(3389), 3389)
        self.assertEqual(v.validate_port(" 443 "), 443)
        self.assertEqual(v.validate_port(65535), 65535)

    def test_invalid(self) -> None:
        for value in [None, "", "0", 0, 65536, "-1", "80;calc", "80 81", "1e3",
                      "0x50", 80.0, True, "８０"]:
            with self.subTest(value=value), self.assertRaises(v.ValidationError):
                v.validate_port(value)

    def test_local_range(self) -> None:
        with self.assertRaises(v.ValidationError):
            v.validate_port(80, minimum=v.LOCAL_PORT_MIN, maximum=v.LOCAL_PORT_MAX)


class RemoteHostTests(unittest.TestCase):
    def test_valid(self) -> None:
        for value in ("10.0.1.25", "db.internal", "localhost",
                      "mydb.abc123.eu-west-1.rds.amazonaws.com",
                      "vpce-0abc.ec2.eu-west-1.vpce.amazonaws.com", "srv_01.corp"):
            self.assertEqual(v.validate_remote_host(value), value)

    def test_invalid(self) -> None:
        for value in ["", None, "::1", "fe80::1", "-host", "host-", "a..b",
                      "x" * 254] + INJECTIONS:
            with self.subTest(value=value), self.assertRaises(v.ValidationError):
                v.validate_remote_host(value)


class ScpArgumentTests(unittest.TestCase):
    def test_remote_user(self) -> None:
        for value in ("ec2-user", "ubuntu", "admin.01", "_svc"):
            self.assertEqual(v.validate_remote_user(value), value)
        for value in ["-oProxyCommand=calc", "user@host", "a b", "a;b", ""]:
            with self.subTest(value=value), self.assertRaises(v.ValidationError):
                v.validate_remote_user(value)

    def test_path_argument(self) -> None:
        for value in ("/home/ec2-user/", "/tmp/my file.txt", "C:\\Users\\me\\f.txt"):
            self.assertEqual(v.validate_path_argument(value, "Path"), value)
        for value in ["", "-oProxyCommand=calc", "-r", "/tmp/a\nb", "/tmp/\x00",
                      "/" + "a" * 5000]:
            with self.subTest(value=value), self.assertRaises(v.ValidationError):
                v.validate_path_argument(value, "Path")

    def test_local_file_and_dir_must_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "f.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x")
            self.assertEqual(v.validate_local_file(path, "File"), path)
            self.assertEqual(v.validate_local_dir(tmp, "Dir"), tmp)
            with self.assertRaises(v.ValidationError):
                v.validate_local_file(tmp, "File")          # a dir, not a file
            with self.assertRaises(v.ValidationError):
                v.validate_local_dir(path, "Dir")           # a file, not a dir
            with self.assertRaises(v.ValidationError):
                v.validate_local_file(path + "x", "File")   # missing


class PreferencesTests(unittest.TestCase):
    FMT = "%(message)s"

    def test_valid_update(self) -> None:
        clean = v.sanitize_preferences_update(
            {"port_range": {"start": 60000, "end": 60100},
             "logging": {"level": "debug", "format": "%(evil)s"},
             "dark_mode": True, "last_profile": "dev", "last_region": "eu-west-1"},
            self.FMT,
        )
        self.assertEqual(clean["port_range"], {"start": 60000, "end": 60100})
        # Level normalised, format forced to the default.
        self.assertEqual(clean["logging"], {"level": "DEBUG", "format": self.FMT})
        self.assertTrue(clean["dark_mode"])

    def test_invalid_updates(self) -> None:
        bad = [
            {"unknown": 1},
            {"port_range": {"start": 80, "end": 90}},          # privileged
            {"port_range": {"start": 60100, "end": 60000}},    # start >= end
            {"port_range": {"start": "x", "end": 60100}},
            {"logging": {"level": "basicConfig"}},             # getattr abuse
            {"dark_mode": "yes"},
            {"last_profile": "x" * 500},
            [],
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(v.ValidationError):
                v.sanitize_preferences_update(data, self.FMT)


class RouteValidationTests(unittest.TestCase):
    """Malicious input must yield HTTP 400 and never start a process."""

    def setUp(self) -> None:
        self.client = app_module.app.test_client()
        patches = [
            mock.patch.object(app_module.aws_manager, "get_profiles",
                              return_value=KNOWN_PROFILES),
            mock.patch.object(routes.subprocess, "Popen"),
            mock.patch.object(routes.psutil, "process_iter", return_value=[]),
            mock.patch.object(routes.time, "sleep"),
            mock.patch.object(routes, "find_free_port", return_value=60042),
            # Independent of what is installed on the test machine
            # (the missing-tool guard is covered by test_dependencies.py).
            mock.patch.object(routes, "require_session_tools"),
        ]
        self.mocks = [p.start() for p in patches]
        self.popen = self.mocks[1]
        for p in patches:
            self.addCleanup(p.stop)

    def post(self, path: str, body: dict):
        return self.client.post(path, base_url=GOOD_BASE_URL, headers=AUTH, json=body)

    def assert_rejected(self, resp) -> None:
        self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True))
        self.assertIn("error", resp.get_json())
        self.popen.assert_not_called()

    # --- SSH / RDP -------------------------------------------------------

    def test_ssh_rejects_injection_everywhere(self) -> None:
        good = {"profile": "dev", "region": "eu-west-1"}
        cases = [
            ("/api/ssh/i-0123456789abcdef0%26calc", good),
            ("/api/ssh/" + GOOD_ID, {**good, "region": "eu-west-1&calc"}),
            ("/api/ssh/" + GOOD_ID, {**good, "profile": "dev&calc"}),
            ("/api/ssh/" + GOOD_ID, {**good, "profile": "unknown"}),
            ("/api/ssh/" + GOOD_ID, {}),
        ]
        for path, body in cases:
            with self.subTest(path=path, body=body):
                self.assert_rejected(self.post(path, body))

    def test_ssh_valid_request_builds_same_command(self) -> None:
        resp = self.post(f"/api/ssh/{GOOD_ID}", {"profile": "dev", "region": "eu-west-1"})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        cmd = self.popen.call_args.args[0]
        self.assertEqual(
            cmd,
            f'start cmd /c "aws ssm start-session --target {GOOD_ID} '
            f'--region eu-west-1 --profile dev"',
        )

    def test_rdp_rejects_injection(self) -> None:
        self.assert_rejected(
            self.post(f"/api/rdp/{GOOD_ID}", {"profile": "dev", "region": "x;calc"})
        )

    # --- Custom port -----------------------------------------------------

    def test_custom_port_rejects_injection(self) -> None:
        good = {"profile": "dev", "region": "eu-west-1"}
        bodies = [
            {**good, "mode": "local", "remote_port": "80;calc"},
            {**good, "mode": "local", "remote_port": "70000"},
            {**good, "mode": "evil", "remote_port": "80"},
            {**good, "mode": "other", "remote_port": "5432", "remote_host": "db;calc"},
            {**good, "mode": "other", "remote_port": "5432", "remote_host": "$(calc)"},
            {**good, "mode": "other", "remote_port": "5432"},
        ]
        for body in bodies:
            with self.subTest(body=body):
                self.assert_rejected(self.post(f"/api/custom-port/{GOOD_ID}", body))

    def test_custom_port_valid_remote_host(self) -> None:
        body = {"profile": "dev", "region": "eu-west-1", "mode": "other",
                "remote_port": "5432", "remote_host": "db.internal"}
        resp = self.post(f"/api/custom-port/{GOOD_ID}", body)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        ps_command = self.popen.call_args.args[0][2]
        self.assertIn("host=db.internal,portNumber=5432,localPortNumber=60042",
                      ps_command)

    # --- Transfer ----------------------------------------------------------

    def test_transfer_rejects_scp_option_injection(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as fh:
            local_file = fh.name
        self.addCleanup(os.remove, local_file)
        good = {"profile": "dev", "region": "eu-west-1", "direction": "upload",
                "remote_user": "ec2-user", "local_path": local_file,
                "remote_path": "/tmp/"}
        bodies = [
            {**good, "remote_user": "-oProxyCommand=calc"},
            {**good, "remote_path": "-oProxyCommand=calc"},
            {**good, "local_path": "-oProxyCommand=calc"},
            {**good, "local_path": local_file + ".missing"},
            {**good, "key_path": "-oProxyCommand=calc"},
            {**good, "direction": "sideways"},
        ]
        with mock.patch.object(routes.threading, "Thread") as thread:
            for body in bodies:
                with self.subTest(body=body):
                    self.assert_rejected(self.post(f"/api/transfer/{GOOD_ID}", body))
            thread.assert_not_called()

    # --- Other routes --------------------------------------------------------

    def test_instance_details_rejects_bad_id(self) -> None:
        resp = self.client.get("/api/instance-details/not-an-id",
                               base_url=GOOD_BASE_URL, headers=AUTH)
        self.assertEqual(resp.status_code, 400)

    def test_set_log_level_rejects_arbitrary_attribute(self) -> None:
        resp = self.post("/api/set-log-level", {"logLevel": "basicConfig"})
        self.assertEqual(resp.status_code, 400)

    def test_preferences_rejects_unknown_keys(self) -> None:
        with mock.patch.object(routes.preferences_handler, "update_preferences") as upd:
            resp = self.post("/api/preferences", {"evil": True})
            self.assertEqual(resp.status_code, 400)
            upd.assert_not_called()

    def test_connect_rejects_unknown_profile(self) -> None:
        resp = self.post("/api/connect", {"profile": "nope", "region": "eu-west-1"})
        self.assertEqual(resp.status_code, 400)

    def test_non_json_body_rejected(self) -> None:
        resp = self.client.post(f"/api/ssh/{GOOD_ID}", base_url=GOOD_BASE_URL,
                                headers=AUTH, data="profile=dev")
        self.assert_rejected(resp)


if __name__ == "__main__":
    unittest.main()
