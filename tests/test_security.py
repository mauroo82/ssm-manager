"""Unit tests for the local API hardening in security.py.

Run from the project root with:
    python -m unittest discover -s tests -t .

The tests use Flask's test client, so no server is started, no window is
opened and no AWS call is made.
"""

import logging
import unittest

import app as app_module
from security import API_TOKEN, TOKEN_HEADER, TokenRedactingFilter

# Host header the real pywebview window sends.
GOOD_BASE_URL = f"http://{app_module.SERVER_HOST}:{app_module.SERVER_PORT}"


class LocalApiHardeningTests(unittest.TestCase):
    """End-to-end checks of the before_request / after_request hooks."""

    def setUp(self) -> None:
        """Create a fresh test client bound to the real Flask app."""
        self.client = app_module.app.test_client()

    # --- Page load -------------------------------------------------------

    def test_index_without_token_is_forbidden(self) -> None:
        """The page embeds the token, so it must not load without it."""
        resp = self.client.get("/", base_url=GOOD_BASE_URL)
        self.assertEqual(resp.status_code, 403)

    def test_index_with_wrong_token_is_forbidden(self) -> None:
        resp = self.client.get("/?t=wrong", base_url=GOOD_BASE_URL)
        self.assertEqual(resp.status_code, 403)

    def test_index_with_token_renders_meta_tag(self) -> None:
        """Valid load returns the page with the token in the meta tag."""
        resp = self.client.get(f"/?t={API_TOKEN}", base_url=GOOD_BASE_URL)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(
            f'<meta name="ssm-api-token" content="{API_TOKEN}">',
            resp.get_data(as_text=True),
        )

    # --- API token -------------------------------------------------------

    def test_api_without_token_is_forbidden(self) -> None:
        resp = self.client.get("/api/version", base_url=GOOD_BASE_URL)
        self.assertEqual(resp.status_code, 403)

    def test_api_with_wrong_token_is_forbidden(self) -> None:
        resp = self.client.get(
            "/api/version", base_url=GOOD_BASE_URL, headers={TOKEN_HEADER: "nope"}
        )
        self.assertEqual(resp.status_code, 403)

    def test_api_with_non_ascii_token_is_forbidden_not_500(self) -> None:
        """A hostile non-ASCII header must yield 403, never a crash."""
        resp = self.client.get(
            "/api/version",
            base_url=GOOD_BASE_URL,
            headers={TOKEN_HEADER: "tok\u00e9n"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_api_with_token_succeeds(self) -> None:
        resp = self.client.get(
            "/api/version", base_url=GOOD_BASE_URL, headers={TOKEN_HEADER: API_TOKEN}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("version", resp.get_json())

    def test_state_changing_post_without_token_is_forbidden(self) -> None:
        """A cross-site 'simple' POST (no custom header) must be rejected."""
        resp = self.client.post(
            "/api/terminate-connection/anything", base_url=GOOD_BASE_URL
        )
        self.assertEqual(resp.status_code, 403)

    def test_query_token_is_not_accepted_for_api(self) -> None:
        """The ?t= parameter only unlocks the page, never the API."""
        resp = self.client.get(f"/api/version?t={API_TOKEN}", base_url=GOOD_BASE_URL)
        self.assertEqual(resp.status_code, 403)

    # --- Host allow-list (DNS rebinding) ---------------------------------

    def test_foreign_host_is_forbidden_even_with_token(self) -> None:
        """A rebound request carries the attacker's domain in Host."""
        resp = self.client.get(
            "/api/version",
            base_url="http://attacker.example:5000",
            headers={TOKEN_HEADER: API_TOKEN},
        )
        self.assertEqual(resp.status_code, 403)

    def test_localhost_alias_is_allowed(self) -> None:
        resp = self.client.get(
            "/api/version",
            base_url=f"http://localhost:{app_module.SERVER_PORT}",
            headers={TOKEN_HEADER: API_TOKEN},
        )
        self.assertEqual(resp.status_code, 200)

    def test_static_files_need_host_but_not_token(self) -> None:
        resp = self.client.get("/static/js/app.js", base_url=GOOD_BASE_URL)
        self.assertEqual(resp.status_code, 200)
        resp.close()
        resp = self.client.get("/static/js/app.js", base_url="http://evil.example:5000")
        self.assertEqual(resp.status_code, 403)

    # --- Response headers ------------------------------------------------

    def test_security_headers_present(self) -> None:
        resp = self.client.get(
            "/api/version", base_url=GOOD_BASE_URL, headers={TOKEN_HEADER: API_TOKEN}
        )
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")

    def test_debug_mode_disabled(self) -> None:
        """The Werkzeug debugger allows code execution; it must stay off."""
        self.assertFalse(app_module.app.debug)


class TokenRedactingFilterTests(unittest.TestCase):
    """The token must never reach app.log via the Werkzeug access log."""

    def _record(self, msg: str, *args: object) -> logging.LogRecord:
        """Build a log record shaped like Werkzeug's request log entries."""
        return logging.LogRecord("werkzeug", logging.INFO, __file__, 0, msg, args, None)

    def test_token_in_request_line_is_redacted(self) -> None:
        record = self._record(
            '%s - - [%s] "%s" %s %s',
            "127.0.0.1", "date", f"GET /?t={API_TOKEN} HTTP/1.1", "200", "-",
        )
        TokenRedactingFilter().filter(record)
        message = record.getMessage()
        self.assertNotIn(API_TOKEN, message)
        self.assertIn("/?t=[REDACTED] HTTP/1.1", message)

    def test_unrelated_messages_are_untouched(self) -> None:
        record = self._record("GET /api/version HTTP/1.1 %s", "200")
        TokenRedactingFilter().filter(record)
        self.assertEqual(record.getMessage(), "GET /api/version HTTP/1.1 200")

    def test_filter_installed_once_on_werkzeug_logger(self) -> None:
        filters = [
            f for f in logging.getLogger("werkzeug").filters
            if isinstance(f, TokenRedactingFilter)
        ]
        self.assertEqual(len(filters), 1)


if __name__ == "__main__":
    unittest.main()
