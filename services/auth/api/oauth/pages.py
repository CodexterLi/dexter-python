"""
HTML pages of the OAuth authorization endpoint: the consent page and the error page

Plain server-rendered HTML. The pages load nothing from anywhere, run no
script, and are never cached or framed: a consent page inside someone else's
frame can be clicked through blind. Every value a client supplied is escaped,
so whatever a client calls itself is shown as text and never becomes markup.
"""

import base64
import hashlib
from dataclasses import dataclass
from html import escape
from http import HTTPStatus

from fastapi.responses import HTMLResponse

# The whole stylesheet of the pages; their Content-Security-Policy allows exactly this text.
PAGE_STYLE = (
    "body{font:16px/1.5 system-ui,sans-serif;margin:0;padding:24px;background:#f5f5f4;color:#1c1917}"
    "main{max-width:420px;margin:8vh auto;padding:28px;background:#fff;border:1px solid #e7e5e4;border-radius:12px}"
    "h1{font-size:20px;margin:0 0 16px}p{margin:0 0 12px}"
    "dl{margin:16px 0;padding:12px 16px;background:#fafaf9;border-radius:8px}"
    "dt{font-size:13px;color:#57534e}dd{margin:0 0 10px;word-break:break-all}dd:last-child{margin:0}"
    "form{display:flex;gap:12px;margin-top:20px}"
    "button{flex:1;padding:10px;font:inherit;border-radius:8px;border:1px solid #d6d3d1;background:#fff;cursor:pointer}"
    "button[value=approve]{background:#1c1917;border-color:#1c1917;color:#fff}.note{font-size:13px;color:#57534e}"
)

# Names no form-action: browsers apply that to the redirect following the form
# post, which leads to the client's redirect URI.
PAGE_SECURITY_POLICY = (
    "default-src 'none'; "
    f"style-src 'sha256-{base64.b64encode(hashlib.sha256(PAGE_STYLE.encode()).digest()).decode()}'; "
    "frame-ancestors 'none'; base-uri 'none'"
)

PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": PAGE_SECURITY_POLICY,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

# Names of the consent form's fields, and the two answers. Shared with the Go backends.
FIELD_REQUEST_ID = "request_id"
FIELD_DECISION = "decision"
DECISION_APPROVE = "approve"
DECISION_DENY = "deny"


@dataclass(frozen=True)
class ConsentPage:
    """What the consent page shows."""

    action: str  # where the form posts to
    request_id: str
    client_name: str
    client_origin: str  # where the client's identity comes from
    redirect_host: str  # where the browser is sent after the decision
    account: str  # who is signed in


def _page(title: str, body: str, status: int) -> HTMLResponse:
    html = (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f"<title>{escape(title)}</title><style>{PAGE_STYLE}</style></head><body><main>\n"
        f"{body}\n</main></body></html>"
    )
    return HTMLResponse(html, status_code=status, headers=PAGE_HEADERS)


def consent_page(page: ConsentPage) -> HTMLResponse:
    """Render the page that asks the user whether a client may act for them."""
    name = escape(page.client_name)
    body = (
        f"<h1>Allow {name} to access your account?</h1>\n"
        "<p>It will be able to call this service's tools on your behalf until you sign out everywhere.</p>\n"
        "<dl>\n"
        f"<dt>Application</dt><dd>{name}</dd>\n"
        f"<dt>Identified by</dt><dd>{escape(page.client_origin)}</dd>\n"
        f"<dt>Sends you back to</dt><dd>{escape(page.redirect_host)}</dd>\n"
        f"<dt>Signed in as</dt><dd>{escape(page.account)}</dd>\n"
        "</dl>\n"
        '<p class="note">The application\'s name is what it says about itself. '
        "Approve only if you started this from an application you trust.</p>\n"
        f'<form method="post" action="{escape(page.action)}">\n'
        f'<input type="hidden" name="{FIELD_REQUEST_ID}" value="{escape(page.request_id)}">\n'
        f'<button type="submit" name="{FIELD_DECISION}" value="{DECISION_DENY}">Deny</button>\n'
        f'<button type="submit" name="{FIELD_DECISION}" value="{DECISION_APPROVE}">Approve</button>\n'
        "</form>"
    )
    return _page(f"Authorize {page.client_name}", body, HTTPStatus.OK)


def error_page(status: int, message: str) -> HTMLResponse:
    """Tell the person at the browser that an authorization cannot go on.

    Used whenever the browser must not, or cannot, be sent back to the client.
    """
    title = HTTPStatus(status).phrase
    body = (
        f"<h1>{escape(title)}</h1>\n<p>{escape(message)}</p>\n"
        '<p class="note">You can close this page and try again from the application.</p>'
    )
    return _page(title, body, status)
