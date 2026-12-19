"""
Cross-origin request protection (CSRF)

Rejects non-safe cross-origin browser requests, protecting the cookie-based
session. The rules are the ones the Go backends apply through
net/http.CrossOriginProtection, so every backend behaves the same and the
frontends never send a CSRF token:

- GET, HEAD and OPTIONS are always allowed.
- A request is classified with Sec-Fetch-Site, falling back to comparing
  Origin with Host when the header is absent.
- Requests carrying neither header (servers, CLIs, API-key clients) pass.
- Cross-origin writes pass only when Origin is a trusted origin.
"""

from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import ErrorReason
from app.core.responses import error

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SAME_ORIGIN_FETCH_SITES = frozenset({"same-origin", "none"})
CORS_WILDCARD_ORIGIN = "*"


def _normalize_origin(origin: str) -> str:
    """Validate a trusted origin: it must be exactly scheme://host[:port]."""
    parts = urlsplit(origin)
    if not parts.scheme or not parts.netloc or parts.path or parts.query or parts.fragment:
        raise ValueError(f"Invalid trusted origin {origin!r}: expected scheme://host[:port]")
    return f"{parts.scheme}://{parts.netloc}".lower()


class CrossOriginProtectionMiddleware:
    """ASGI middleware that answers 403 to state-changing requests from untrusted origins.

    Pass the CORS allow-list as `trusted_origins`. The CORS wildcard "*" is
    skipped: letting every origin send credentialed writes would defeat the
    protection. A malformed origin raises ValueError when the app is built.
    """

    def __init__(self, app: ASGIApp, trusted_origins: Iterable[str] = ()) -> None:
        self.app = app
        self.trusted_origins = frozenset(
            _normalize_origin(origin) for origin in trusted_origins if origin != CORS_WILDCARD_ORIGIN
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._is_allowed(scope["method"], Headers(scope=scope)):
            await self.app(scope, receive, send)
            return

        response = error("Cross-origin request rejected", reason=ErrorReason.PERMISSION_DENIED)
        await response(scope, receive, send)

    def _is_allowed(self, method: str, headers: Headers) -> bool:
        if method in SAFE_METHODS:
            return True

        origin = headers.get("origin", "")
        fetch_site = headers.get("sec-fetch-site", "")
        if fetch_site:
            return fetch_site in SAME_ORIGIN_FETCH_SITES or self._is_trusted(origin)

        # No fetch metadata (older browsers, non-browser clients): fall back to Origin.
        if not origin:
            return True
        return urlsplit(origin).netloc == headers.get("host", "") or self._is_trusted(origin)

    def _is_trusted(self, origin: str) -> bool:
        return origin.lower() in self.trusted_origins
