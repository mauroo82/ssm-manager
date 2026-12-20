"""Hardening for the local Flask API that backs the SSM Manager UI.

The Flask server listens on 127.0.0.1 only, but that alone does not make it
private: any web page open in the user's normal browser can still send requests
to http://127.0.0.1:<port> (CSRF), and a malicious site can use DNS rebinding to
make the browser treat 127.0.0.1 as its own origin and read the responses.
Other local processes (including other Windows users on a shared host) can also
reach the port.

This module mitigates those vectors with three controls:

1. **Host header allow-list** — requests whose ``Host`` header is not the exact
   local address the app serves on are rejected. This defeats DNS rebinding,
   because a rebound request still carries the attacker's domain in ``Host``.
2. **Per-session secret token** — a random token is generated at process start
   and handed to the pywebview window through the start URL. The page must
   present it to load (``/?t=<token>``) and on every ``/api/*`` call (header
   ``X-SSM-Token``). Custom headers also force a CORS preflight, which Flask does
   not answer, so cross-site pages cannot even send API requests.
3. **Defensive response headers** — no MIME sniffing, no framing, no referrer
   (the page URL carries the token, so it must never leak via ``Referer``).

The token is never logged: a filter redacts it from Werkzeug's access log.
"""

import hmac
import logging
import re
import secrets
from typing import Iterable

from flask import Flask, Response, abort, request

# HTTP header the frontend uses to send the token on every /api/* request.
TOKEN_HEADER = "X-SSM-Token"

# Query-string parameter used only on the initial page load ("/?t=<token>").
TOKEN_QUERY_PARAM = "t"

# Per-process secret. Generated once, at first import of this module.
# IMPORTANT: it must live here and not in app.py, because app.py is executed
# twice at startup (once as __main__, once as module "app" when routes.py does
# "from app import app"). A module-level token in app.py would therefore exist
# in two different values; this module is imported only once and is shared.
# 32 bytes of entropy -> ~43 URL-safe characters, infeasible to guess.
API_TOKEN: str = secrets.token_urlsafe(32)

# Matches the token query parameter in a logged request line, e.g.
# 'GET /?t=abc123 HTTP/1.1' -> 'GET /?t=[REDACTED] HTTP/1.1'.
_TOKEN_IN_URL_RE = re.compile(rf"([?&]{TOKEN_QUERY_PARAM}=)[^&\s\"]+")


def _tokens_match(supplied: str, expected: str) -> bool:
    """Compare two tokens in constant time.

    Both values are encoded to bytes first: ``hmac.compare_digest`` raises
    ``TypeError`` on ``str`` input containing non-ASCII characters, and a
    hostile client could send exactly that to trigger a 500 error.

    Args:
        supplied: The token received from the client (may be empty).
        expected: The server-side secret token.

    Returns:
        True only if both tokens are identical.
    """
    return hmac.compare_digest(
        supplied.encode("utf-8", errors="replace"),
        expected.encode("utf-8"),
    )


class TokenRedactingFilter(logging.Filter):
    """Logging filter that removes the session token from log messages.

    Werkzeug logs every request line, including the query string, so the
    initial page load ``GET /?t=<token>`` would otherwise write the secret into
    ``app.log``. The filter rewrites the fully formatted message and clears the
    arguments so handlers print the redacted text as-is.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact the token in place; never drops the record.

        Args:
            record: The log record about to be emitted.

        Returns:
            Always True, so the (redacted) record is still logged.
        """
        message = record.getMessage()
        redacted = _TOKEN_IN_URL_RE.sub(r"\1[REDACTED]", message)
        if redacted != message:
            # Freeze the redacted text: msg becomes the final string and args
            # are cleared so the formatter does not try to re-interpolate.
            record.msg = redacted
            record.args = ()
        return True


def init_security(app: Flask, allowed_hosts: Iterable[str]) -> None:
    """Register request checks, response headers and log redaction on ``app``.

    Must be called before the routes are imported so the ``before_request``
    hook runs ahead of every view function.

    Args:
        app: The Flask application serving the UI and the API.
        allowed_hosts: Exact ``Host`` header values accepted, e.g.
            ``{"127.0.0.1:5000", "localhost:5000"}``.
    """
    # Freeze into a set for O(1) lookups and to avoid later mutation.
    hosts = frozenset(allowed_hosts)

    @app.before_request
    def _enforce_local_access() -> None:
        """Reject requests that fail the Host or token checks with HTTP 403."""
        # 1. Host allow-list (anti DNS rebinding). Applies to every path,
        #    static files included, so no content is served to a foreign origin.
        if request.host not in hosts:
            logging.warning("Blocked request with unexpected Host header")
            abort(403)

        # 2a. API calls must carry the token in the custom header.
        if request.path.startswith("/api/"):
            supplied = request.headers.get(TOKEN_HEADER, "")
            if not _tokens_match(supplied, API_TOKEN):
                logging.warning(f"Blocked API request without valid token: {request.path}")
                abort(403)

        # 2b. The main page embeds the token, so it must only be served to a
        #     client that already knows it (the pywebview window).
        elif request.path == "/":
            supplied = request.args.get(TOKEN_QUERY_PARAM, "")
            if not _tokens_match(supplied, API_TOKEN):
                logging.warning("Blocked page load without valid token")
                abort(403)

        # Anything else (/static/...) is public content: Host check is enough.

    @app.after_request
    def _add_security_headers(response: Response) -> Response:
        """Attach defensive HTTP headers to every response.

        Args:
            response: The response produced by the view.

        Returns:
            The same response with the extra headers set.
        """
        # Stop browsers from guessing content types (e.g. JSON run as script).
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # The UI must never be embedded in a frame of another page (clickjacking).
        response.headers.setdefault("X-Frame-Options", "DENY")
        # The page URL contains the token: never send it in a Referer header.
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.context_processor
    def _inject_token() -> dict:
        """Expose the token to Jinja templates as ``ssm_api_token``.

        Returns:
            A dict merged into every template's context.
        """
        return {"ssm_api_token": API_TOKEN}

    # Attach the redaction filter to the Werkzeug access logger only once,
    # even though init_security() runs twice (see the API_TOKEN comment).
    werkzeug_logger = logging.getLogger("werkzeug")
    if not any(isinstance(f, TokenRedactingFilter) for f in werkzeug_logger.filters):
        werkzeug_logger.addFilter(TokenRedactingFilter())
