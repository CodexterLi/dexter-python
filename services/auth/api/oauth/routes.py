"""
OAuth endpoints

They sit at the root, like /mcp, and answer in the formats OAuth clients parse
rather than in the API's error body: HTML pages and redirects at the
authorization endpoint, RFC 6749 JSON at the token endpoint.
"""

from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import Depends, Form, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.http.routing import api_router
from services.auth.api.dependencies import AuthServiceDep, OAuthConfigDep, OAuthServiceDep, limit_auth_requests
from services.auth.api.oauth.pages import (
    DECISION_APPROVE,
    DECISION_DENY,
    FIELD_DECISION,
    FIELD_REQUEST_ID,
    ConsentPage,
    consent_page,
    error_page,
)
from services.auth.models.user import User
from services.auth.schemas.oauth import (
    AuthorizationServerMetadata,
    AuthorizeQuery,
    OAuthErrorResponse,
    OAuthTokenResponse,
    ProtectedResourceMetadata,
)
from services.auth.security import ACCESS_TOKEN_COOKIE_NAME
from services.auth.services import AuthService, InvalidTokenException
from services.auth.services.exceptions import ClientUnavailableException, OAuthException, OAuthRedirectException
from services.auth.services.oauth import (
    AUTHORIZE_PATH,
    CODE_CHALLENGE_METHOD,
    GRANT_REFRESH_TOKEN,
    LOGIN_RETURN_PARAMETER,
    RESOURCE_METADATA_PATH,
    RESOURCE_PATH,
    SCOPE_MCP,
    SERVER_METADATA_PATH,
    TOKEN_PATH,
    AuthorizationParams,
    OAuthConfig,
    TokenParams,
)
from services.auth.services.oauth_clients import (
    AUTH_METHOD_NONE,
    GRANT_AUTHORIZATION_CODE,
    RESPONSE_TYPE_CODE,
    OAuthClient,
)

router = api_router()

# Lets clients reuse the metadata documents briefly.
METADATA_CACHE_CONTROL = "public, max-age=300"
# Token responses carry credentials: nothing on the way may keep them.
TOKEN_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}
FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"

_HTML_PAGE = {"content": {"text/html": {"schema": {"type": "string"}}}}
_TOKEN_ERROR = {"model": OAuthErrorResponse}


# ============ Metadata documents ============


@router.get(
    RESOURCE_METADATA_PATH,
    summary="Protected resource metadata of the MCP endpoint",
    description="Tells an MCP client which authorization server grants access to the MCP endpoint (RFC 9728).",
)
@router.get(
    RESOURCE_METADATA_PATH + RESOURCE_PATH,
    summary="Protected resource metadata of the MCP endpoint (path-specific form)",
    description="The same document, at the well-known path derived from the MCP endpoint's own path (RFC 9728).",
)
async def resource_metadata(config: OAuthConfigDep, response: Response) -> ProtectedResourceMetadata:
    response.headers["Cache-Control"] = METADATA_CACHE_CONTROL
    return ProtectedResourceMetadata(
        resource=config.resource,
        authorization_servers=[config.issuer],
        scopes_supported=[SCOPE_MCP],
        bearer_methods_supported=["header"],
    )


@router.get(
    SERVER_METADATA_PATH,
    summary="Authorization server metadata",
    description=(
        "Describes the OAuth 2.1 authorization server (RFC 8414): public clients, authorization code with PKCE "
        "(S256). There is no registration endpoint: a client is pre-registered, or identifies itself with a "
        "Client ID Metadata Document."
    ),
)
async def server_metadata(config: OAuthConfigDep, response: Response) -> AuthorizationServerMetadata:
    response.headers["Cache-Control"] = METADATA_CACHE_CONTROL
    return AuthorizationServerMetadata(
        issuer=config.issuer,
        authorization_endpoint=config.issuer + AUTHORIZE_PATH,
        token_endpoint=config.issuer + TOKEN_PATH,
        response_types_supported=[RESPONSE_TYPE_CODE],
        grant_types_supported=[GRANT_AUTHORIZATION_CODE, GRANT_REFRESH_TOKEN],
        code_challenge_methods_supported=[CODE_CHALLENGE_METHOD],
        token_endpoint_auth_methods_supported=[AUTH_METHOD_NONE],
        scopes_supported=[SCOPE_MCP],
        authorization_response_iss_parameter_supported=True,
        client_id_metadata_document_supported=config.client_metadata_documents,
    )


# ============ Authorization endpoint ============


async def _session_user(request: Request, auth_service: AuthService) -> User | None:
    """Return the user signed in at the browser, or None when nobody is.

    Only the session cookie counts: these are pages a browser navigates to. A
    failure to tell (the session store is down) propagates, never "nobody".
    """
    access_token = request.cookies.get(ACCESS_TOKEN_COOKIE_NAME)
    if not access_token:
        return None
    try:
        user = await auth_service.authenticate(access_token)
    except InvalidTokenException:
        return None
    return user if user.is_active else None


def _login_url(request: Request, config: OAuthConfig) -> str:
    """Return the sign-in page's URL, telling it to come back to this very authorization request afterwards."""
    here = config.issuer + request.url.path + (f"?{request.url.query}" if request.url.query else "")
    login = urlsplit(config.login_url)
    query = [*parse_qsl(login.query, keep_blank_values=True), (LOGIN_RETURN_PARAMETER, here)]
    return login._replace(query=urlencode(query)).geturl()


def _client_origin(client: OAuthClient) -> str:
    """Say where a client's identity comes from: this service's configuration, or the site that publishes its document."""
    if client.registered:
        return f"this service's configuration ({client.client_id})"
    return _host_of(client.client_id)


def _host_of(url: str) -> str:
    """Return the host of a URL, for showing the user where something leads."""
    return urlsplit(url).netloc or url


def _refuse(error: Exception) -> Response:
    """Answer a failed step of the authorization endpoint; anything unexpected is raised again."""
    # The client can be told: its redirect URI is known to be its own.
    if isinstance(error, OAuthRedirectException):
        return RedirectResponse(error.url, status_code=status.HTTP_302_FOUND, headers={"Cache-Control": "no-store"})
    # It cannot: the browser stays here and the person is told instead.
    if isinstance(error, OAuthException):
        return error_page(
            status.HTTP_400_BAD_REQUEST, f"This authorization request cannot be completed: {error.description}."
        )
    if isinstance(error, ClientUnavailableException):
        return error_page(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The application's details could not be loaded right now. Try again in a moment.",
        )
    raise error


@router.get(
    AUTHORIZE_PATH,
    summary="OAuth authorization endpoint",
    description=(
        "Where an MCP client sends the user's browser to ask for access. A signed-in user gets a consent page; "
        "a browser without a session is redirected to the sign-in page with `return_to` set to this request. "
        "An unknown client or a redirect URI that is not the client's is answered with an error page and never "
        "redirected; any other refusal is sent to the redirect URI as `error`, `error_description`, `state` and `iss`."
    ),
    response_class=HTMLResponse,
    responses={
        status.HTTP_200_OK: {"description": "The consent page", **_HTML_PAGE},
        status.HTTP_302_FOUND: {"description": "To the sign-in page, or back to the client with an error"},
        status.HTTP_400_BAD_REQUEST: {"description": "Error page: the request cannot be answered to the client"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "Error page: the client's metadata is unavailable"},
    },
    dependencies=[Depends(limit_auth_requests)],
)
async def authorize(
    request: Request,
    query: Annotated[AuthorizeQuery, Query()],
    auth_service: AuthServiceDep,
    oauth_service: OAuthServiceDep,
) -> Response:
    # 1. Who is at the browser? The request is only looked at for a signed-in
    # user, so a stranger cannot make this server fetch client metadata.
    user = await _session_user(request, auth_service)
    if user is None:
        return RedirectResponse(
            _login_url(request, oauth_service.config),
            status_code=status.HTTP_302_FOUND,
            headers={"Cache-Control": "no-store"},
        )

    # 2. Check the request and remember it for the decision.
    try:
        consent = await oauth_service.authorize(AuthorizationParams(**query.model_dump()), user)
    except (OAuthRedirectException, OAuthException, ClientUnavailableException) as e:
        return _refuse(e)

    # 3. Ask the user.
    return consent_page(
        ConsentPage(
            action=AUTHORIZE_PATH,
            request_id=consent.request_id,
            client_name=consent.client.name,
            client_origin=_client_origin(consent.client),
            redirect_host=_host_of(consent.redirect_uri),
            # A wallet user's username is a shortened address, which two wallets can share:
            # the address itself tells the user which account they are granting access to.
            account=user.wallet_address or user.username,
        )
    )


@router.post(
    AUTHORIZE_PATH,
    summary="Answer the consent page",
    description=(
        "Receives the consent form (`request_id`, `decision` = `approve` or `deny`) and sends the browser back "
        "to the client with an authorization code, or with `error=access_denied`. A consent page can be answered "
        "once, by the user it was shown to."
    ),
    response_class=HTMLResponse,
    status_code=status.HTTP_303_SEE_OTHER,
    responses={
        status.HTTP_303_SEE_OTHER: {"description": "Back to the client, with `code` or `error`, `state` and `iss`"},
        status.HTTP_400_BAD_REQUEST: {"description": "Error page: malformed, expired or already answered"},
        status.HTTP_401_UNAUTHORIZED: {"description": "Error page: no longer signed in"},
    },
    dependencies=[Depends(limit_auth_requests)],
)
async def decide(
    request: Request,
    auth_service: AuthServiceDep,
    oauth_service: OAuthServiceDep,
    request_id: Annotated[str, Form(alias=FIELD_REQUEST_ID)] = "",
    decision: Annotated[str, Form(alias=FIELD_DECISION)] = "",
) -> Response:
    user = await _session_user(request, auth_service)
    if user is None:
        return error_page(
            status.HTTP_401_UNAUTHORIZED,
            "You are no longer signed in. Sign in and start again from the application.",
        )
    if decision not in (DECISION_APPROVE, DECISION_DENY):
        return error_page(status.HTTP_400_BAD_REQUEST, "The answer to the authorization request is malformed.")

    try:
        target = await oauth_service.decide(request_id, user, approve=decision == DECISION_APPROVE)
    except OAuthException as e:
        return _refuse(e)

    # 303: the browser must fetch the client's redirect URI with GET, not repeat this POST there.
    return RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER, headers={"Cache-Control": "no-store"})


# ============ Token endpoint ============


def _token_error(status_code: int, code: str, description: str) -> JSONResponse:
    return JSONResponse(
        {"error": code, "error_description": description}, status_code=status_code, headers=TOKEN_HEADERS
    )


_TOKEN_FORM: dict[str, Any] = {
    "type": "object",
    "required": ["grant_type", "client_id"],
    "properties": {
        "grant_type": {"type": "string", "enum": [GRANT_AUTHORIZATION_CODE, GRANT_REFRESH_TOKEN]},
        "client_id": {"type": "string", "description": "The client's ID; clients are public and send no secret"},
        "code": {"type": "string", "description": "authorization_code: the code from the authorization response"},
        "code_verifier": {"type": "string", "description": "authorization_code: the PKCE verifier of the challenge"},
        "redirect_uri": {"type": "string", "description": "authorization_code: the redirect URI of the request"},
        "resource": {"type": "string", "description": "Optional; the MCP endpoint's URL"},
        "refresh_token": {"type": "string", "description": "refresh_token: the refresh token to exchange"},
    },
}


@router.post(
    TOKEN_PATH,
    response_model=OAuthTokenResponse,
    summary="OAuth token endpoint",
    description=(
        "Trades an authorization code (with its PKCE verifier) or a refresh token for an access token and a new "
        "refresh token. An authorization code works once; a refresh token works once, and presenting one that "
        "was already exchanged ends the grant. Errors are RFC 6749 JSON, not the API's error body."
    ),
    responses={
        status.HTTP_400_BAD_REQUEST: {**_TOKEN_ERROR, "description": "invalid_request, invalid_grant, ..."},
        status.HTTP_401_UNAUTHORIZED: {**_TOKEN_ERROR, "description": "invalid_client"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {**_TOKEN_ERROR, "description": "temporarily_unavailable"},
    },
    openapi_extra={"requestBody": {"required": True, "content": {FORM_CONTENT_TYPE: {"schema": _TOKEN_FORM}}}},
)
async def token(request: Request, oauth_service: OAuthServiceDep) -> JSONResponse:
    # Only public clients exist here. One that tries to authenticate expects a
    # kind of client this server does not have.
    public_only = "client authentication is not supported: clients are public"
    if request.headers.get("Authorization"):
        return _token_error(status.HTTP_401_UNAUTHORIZED, OAuthException.INVALID_CLIENT, public_only)
    if request.headers.get("Content-Type", "").partition(";")[0].strip().lower() != FORM_CONTENT_TYPE:
        return _token_error(
            status.HTTP_400_BAD_REQUEST, OAuthException.INVALID_REQUEST, "the request body must be form-encoded"
        )
    form = {name: value for name, value in (await request.form()).items() if isinstance(value, str)}
    if form.get("client_secret") or form.get("client_assertion"):
        return _token_error(status.HTTP_401_UNAUTHORIZED, OAuthException.INVALID_CLIENT, public_only)

    try:
        tokens = await oauth_service.token(
            TokenParams(**{name: form.get(name, "") for name in TokenParams.__dataclass_fields__})
        )
    except OAuthException as e:
        status_code = (
            status.HTTP_401_UNAUTHORIZED if e.code == OAuthException.INVALID_CLIENT else status.HTTP_400_BAD_REQUEST
        )
        return _token_error(status_code, e.code, e.description)
    except ClientUnavailableException:
        return _token_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            OAuthException.TEMPORARILY_UNAVAILABLE,
            "the client metadata could not be loaded right now",
        )
    return JSONResponse(tokens, headers=TOKEN_HEADERS)
