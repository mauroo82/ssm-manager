"""Regression tests for the page template and the vendored front-end assets.

Run from the project root with:
    python -m unittest discover -s tests -t .
"""

import re
import unittest

import app as app_module
from security import API_TOKEN, TOKEN_HEADER

# Host header the real pywebview window sends.
GOOD_BASE_URL = f"http://{app_module.SERVER_HOST}:{app_module.SERVER_PORT}"

# Every vendored file the page needs, relative to the site root.
VENDOR_ASSETS = (
    "/static/vendor/bootstrap/css/bootstrap.min.css",
    "/static/vendor/bootstrap/js/bootstrap.bundle.min.js",
    "/static/vendor/bootstrap-icons/bootstrap-icons.min.css",
    "/static/vendor/bootstrap-icons/fonts/bootstrap-icons.woff2",
    "/static/vendor/bootstrap-icons/fonts/bootstrap-icons.woff",
)


class PageTemplateTests(unittest.TestCase):
    """Checks on the rendered index.html."""

    @classmethod
    def setUpClass(cls) -> None:
        """Render the page once with a valid token and keep the HTML."""
        client = app_module.app.test_client()
        resp = client.get(f"/?t={API_TOKEN}", base_url=GOOD_BASE_URL)
        assert resp.status_code == 200, resp.status_code
        cls.html = resp.get_data(as_text=True)

    def test_no_external_scripts_or_stylesheets(self) -> None:
        """No <script src> / <link href> may point to a remote host (CDN)."""
        remote = re.findall(
            r'<(?:script[^>]+src|link[^>]+href)="(https?://[^"]+)"', self.html
        )
        self.assertEqual(remote, [], f"remote assets still referenced: {remote}")

    def test_vendor_assets_referenced(self) -> None:
        for path in (
            "/static/vendor/bootstrap/css/bootstrap.min.css",
            "/static/vendor/bootstrap/js/bootstrap.bundle.min.js",
            "/static/vendor/bootstrap-icons/bootstrap-icons.min.css",
        ):
            self.assertIn(path, self.html)

    def test_element_ids_are_unique(self) -> None:
        """Duplicate ids make getElementById pick an arbitrary element."""
        ids = re.findall(r'\sid="([^"{}$]+)"', self.html)
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        self.assertEqual(duplicates, [], f"duplicate ids: {duplicates}")

    def test_no_bare_global_showtoast_calls(self) -> None:
        """showToast only exists as app.showToast; a bare call throws."""
        bare = re.findall(r"(?<![\w.])showToast\(", self.html)
        self.assertEqual(bare, [])


class VendorAssetTests(unittest.TestCase):
    """The vendored files must be served (they are bundled in the exe)."""

    def test_vendor_assets_are_served(self) -> None:
        client = app_module.app.test_client()
        for path in VENDOR_ASSETS:
            with self.subTest(path=path):
                resp = client.get(path, base_url=GOOD_BASE_URL)
                self.assertEqual(resp.status_code, 200)
                self.assertGreater(len(resp.data), 1000)
                resp.close()

    def test_icon_css_font_urls_resolve(self) -> None:
        """Font URLs inside the icons CSS are relative and must exist."""
        client = app_module.app.test_client()
        resp = client.get(VENDOR_ASSETS[2], base_url=GOOD_BASE_URL)
        css = resp.get_data(as_text=True)
        resp.close()
        fonts = re.findall(r'url\("(fonts/[^"?]+)', css)
        self.assertTrue(fonts)
        for font in fonts:
            with self.subTest(font=font):
                r = client.get(
                    f"/static/vendor/bootstrap-icons/{font}", base_url=GOOD_BASE_URL
                )
                self.assertEqual(r.status_code, 200)
                r.close()


class RemovedRouteTests(unittest.TestCase):
    """The broken /api/remote-host-port route was removed on purpose."""

    def test_remote_host_port_route_is_gone(self) -> None:
        client = app_module.app.test_client()
        resp = client.post(
            "/api/remote-host-port/i-0123456789abcdef0",
            base_url=GOOD_BASE_URL,
            headers={TOKEN_HEADER: API_TOKEN},
            json={},
        )
        self.assertEqual(resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
