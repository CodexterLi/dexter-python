"""
OAuth 2.1 authorization of the MCP endpoint (MCP authorization, revision 2026-07-28)

Lets a signed-in user grant an MCP client access to the MCP endpoint: the
authorization code flow with PKCE, for public clients only. This service is its
own authorization server; there is no client registration endpoint (see
services.auth.services.oauth_clients for who a client is).

The flow takes three requests. The client sends the user's browser to
`authorize`, which checks the request and remembers it; the user answers the
consent page and `decide` sends the browser back with a code; the client trades
the code for tokens at `token`. Everything remembered in between is kept in the
challenge store and works once.

A grant is a session of the user, like a login: its tokens name it, refreshing
follows the same single-use rule, and ending the user's sessions ends it. Only
the token types differ, so a grant's tokens open the MCP endpoint and nothing
else, and a browser session's tokens never open it.

The names and rules here are shared with the Go backends (docs/api/contract.yaml,
x-contract.mcp-oauth).
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

import jwt

from app.core.logging import logger
from services.auth.config import Settings
from services.auth.models.user import User
from services.auth.security import TOKEN_TYPE_MCP_ACCESS, TOKEN_TYPE_MCP_REFRESH, verify_token
from services.auth.services.challenges import CHALLENGE_OAUTH_CODE, CHALLENGE_OAUTH_REQUEST
from services.auth.services.exceptions import InvalidTokenException, OAuthException, OAuthRedirectException
from services.auth.services.oauth_clients import (
    GRANT_AUTHORIZATION_CODE,
    RESPONSE_TYPE_CODE,
    ClientResolver,
    OAuthClient,
    registered_clients,
)
from services.auth.services.service import AuthService, TokenProfile

# The one scope there is: calling the tools of the MCP endpoint on behalf of the user who granted it.
SCOPE_MCP = "mcp"
# The resource tokens are issued for is the issuer followed by this path (RFC 8707).
RESOURCE_PATH = "/mcp"
# Where the endpoints are served, relative to the issuer. The well-known paths are
# fixed by RFC 8414 and RFC 9728; the metadata documents tell clients where the other two are.
AUTHORIZE_PATH = "/oauth/authorize"
TOKEN_PATH = "/oauth/token"
SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"
RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
# Query parameter that tells the sign-in page where to send the browser once the user is
# signed in. Frontends read it, so the name is part of the shared contract.
LOGIN_RETURN_PARAMETER = "return_to"
GRANT_REFRESH_TOKEN = "refresh_token"
CODE_CHALLENGE_METHOD = "S256"

# How long the user has to answer the consent page, and a client to exchange an authorization code.
REQUEST_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(seconds=60)

# Bounds of a PKCE code verifier (RFC 7636, section 4.1); an S256 challenge is 32 bytes in unpadded base64url.
_VERIFIER_MIN_LENGTH = 43
_VERIFIER_MAX_LENGTH = 128
_S256_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class OAuthConfig:
    """Where this service stands on the network as an OAuth authorization server."""

    # Public base URL of this API. It identifies the authorization server and is
    # the base of every URL it publishes.
    issuer: str
    # The page that signs a user in; a browser without a session is sent there.
    login_url: str
    # Whether a client may identify itself with a Client ID Metadata Document.
    client_metadata_documents: bool
    # The clients of the configuration, by client ID.
    clients: dict[str, OAuthClient]

    @property
    def resource(self) -> str:
        """What tokens are issued for: the URL of the MCP endpoint. A token names it in "aud"."""
        return self.issuer + RESOURCE_PATH

    @property
    def resource_metadata_url(self) -> str:
        """Where a client without a token learns how to get one (RFC 9728)."""
        return self.issuer + RESOURCE_METADATA_PATH + RESOURCE_PATH


def load_oauth_config(config: Settings, *, environment: str) -> OAuthConfig:
    """Build the OAuth configuration from the settings; `environment` is the kernel's ENVIRONMENT.

    Raises:
        ValueError: a setting the flow could not work with; it must stop the startup.
    """
    issuer = config.MCP_OAUTH_ISSUER
    try:
        url = urlsplit(issuer)
        absolute = url.scheme in ("http", "https") and bool(url.hostname)
    except ValueError:
        absolute = False
    if not absolute:
        raise ValueError("MCP_OAUTH_ISSUER must be an absolute http(s) URL")
    if url.path or url.query or url.fragment or "@" in url.netloc or issuer.endswith(("?", "#")):
        raise ValueError(
            "MCP_OAUTH_ISSUER is a bare origin: no path, query, fragment or credentials, and no trailing slash"
        )
    # Authorization codes and tokens travel over it.
    if url.scheme != "https" and environment == "production":
        raise ValueError("MCP_OAUTH_ISSUER must use https in production")

    try:
        login = urlsplit(config.MCP_OAUTH_LOGIN_URL)
        login_ok = login.scheme in ("http", "https") and bool(login.hostname) and not login.fragment
    except ValueError:
        login_ok = False
    if not login_ok:
        raise ValueError("MCP_OAUTH_LOGIN_URL must be an absolute http(s) URL without a fragment")

    return OAuthConfig(
        issuer=issuer,
        login_url=config.MCP_OAUTH_LOGIN_URL,
        client_metadata_documents=config.MCP_OAUTH_CLIENT_METADATA_DOCUMENTS,
        clients=registered_clients(config.MCP_OAUTH_CLIENTS),
    )


def valid_challenge(challenge: str) -> bool:
    """Report whether a code challenge has the shape of an S256 challenge."""
    return _S256_CHALLENGE.fullmatch(challenge) is not None


def verify_challenge(verifier: str, challenge: str) -> bool:
    """Report whether `verifier` is the secret behind an S256 code challenge.

    Only the client that started an authorization knows it, so a stolen
    authorization code is useless without it.
    """
    if not _VERIFIER_MIN_LENGTH <= len(verifier) <= _VERIFIER_MAX_LENGTH:
        return False
    digest = hashlib.sha256(verifier.encode()).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=")
    return hmac.compare_digest(computed, challenge.encode())


@dataclass(frozen=True)
class AuthorizationParams:
    """The parameters of an authorization request, exactly as the client sent them."""

    response_type: str = ""
    client_id: str = ""
    redirect_uri: str = ""
    code_challenge: str = ""
    code_challenge_method: str = ""
    state: str = ""
    scope: str = ""
    resource: str = ""


@dataclass(frozen=True)
class TokenParams:
    """The parameters of a token request, exactly as the client sent them."""

    grant_type: str = ""
    client_id: str = ""
    code: str = ""
    code_verifier: str = ""
    redirect_uri: str = ""
    resource: str = ""
    refresh_token: str = ""


@dataclass(frozen=True)
class AuthorizationRequest:
    """An authorization request that passed every check, bound to the user asked to grant it.

    It is what the consent page decides on and, once approved, what the
    authorization code stands for.
    """

    client_id: str
    client_name: str
    redirect_uri: str
    code_challenge: str
    scope: str
    resource: str
    state: str
    user_id: str


@dataclass(frozen=True)
class Consent:
    """What the user is asked to decide."""

    request_id: str  # names the stored request; the decision must quote it
    client: OAuthClient
    redirect_uri: str  # where the browser goes after the decision
    scope: str


class OAuthService:
    """The authorization server MCP clients get their tokens from."""

    def __init__(self, auth_service: AuthService, config: OAuthConfig, clients: ClientResolver) -> None:
        # Users, sessions and the challenge store are those of every other sign-in:
        # a grant is a session of the user, so revoking sessions revokes grants.
        self.auth_service = auth_service
        self.config = config
        self.clients = clients

    async def authorize(self, params: AuthorizationParams, user: User) -> Consent:
        """Check an authorization request a signed-in user's browser brought and store it until the user decides.

        Raises:
            OAuthException: the request cannot even be answered to the client (no
                such client, or a redirect URI that is not the client's: the
                browser must not be sent there).
            ClientUnavailableException: the client's metadata could not be fetched right now.
            OAuthRedirectException: any other refusal; the client is told.
        """
        # 1. Who is asking, and may the answer go where it asks? Until both are
        # settled nothing is sent to the redirect URI: it could be an attacker's.
        if not params.client_id:
            raise OAuthException(OAuthException.INVALID_REQUEST, "client_id is required")
        client = await self.clients.resolve(params.client_id)
        if not client.allows_redirect(params.redirect_uri):
            raise OAuthException(OAuthException.INVALID_REQUEST, "redirect_uri is not registered for this client")

        # 2. The rest of the request. From here on the client learns why it is refused.
        request = AuthorizationRequest(
            client_id=client.client_id,
            client_name=client.name,
            redirect_uri=params.redirect_uri,
            code_challenge=params.code_challenge,
            scope=SCOPE_MCP,
            resource=self.config.resource,
            state=params.state,
            user_id=str(user.id),
        )
        refusal = self._check_request(params)
        if refusal is not None:
            raise self._redirect_error(request, refusal)

        # 3. Remember the request until the user answers the consent page. What
        # the user approves is what was checked here, not what a later request claims.
        request_id = secrets.token_urlsafe(32)
        await self._put(CHALLENGE_OAUTH_REQUEST, request_id, request, REQUEST_TTL)
        return Consent(request_id=request_id, client=client, redirect_uri=params.redirect_uri, scope=request.scope)

    def _check_request(self, params: AuthorizationParams) -> OAuthException | None:
        """Validate what an authorization request asks for."""
        if params.response_type != RESPONSE_TYPE_CODE:
            return OAuthException(OAuthException.UNSUPPORTED_RESPONSE_TYPE, "response_type must be code")
        if params.code_challenge_method != CODE_CHALLENGE_METHOD:
            return OAuthException(OAuthException.INVALID_REQUEST, "code_challenge_method must be S256")
        if not valid_challenge(params.code_challenge):
            return OAuthException(OAuthException.INVALID_REQUEST, "code_challenge must be an S256 challenge")
        # Asking for no scope means asking for the one there is.
        if any(scope != SCOPE_MCP for scope in params.scope.split()):
            return OAuthException(OAuthException.INVALID_SCOPE, f"the only scope is {SCOPE_MCP}")
        if params.resource and params.resource != self.config.resource:
            return OAuthException(OAuthException.INVALID_TARGET, f"resource must be {self.config.resource}")
        return None

    async def decide(self, request_id: str, user: User, approve: bool) -> str:
        """Record the user's answer to the consent page and return where to send the browser.

        That is back to the client, with an authorization code or with the refusal.

        Raises:
            OAuthException: there is nothing to decide: the request expired, was
                already answered, or was put to another user.
        """
        expired = OAuthException(
            OAuthException.INVALID_REQUEST,
            "this authorization request expired or was already answered; start again from the application",
        )

        # 1. Take the request: a consent page can be answered once.
        request = await self._take(CHALLENGE_OAUTH_REQUEST, request_id)
        # 2. Only the user it was put to may answer it.
        if request is None or request.user_id != str(user.id):
            raise expired

        if not approve:
            denied = OAuthException(OAuthException.ACCESS_DENIED, "the user denied the request")
            return self._redirect_error(request, denied).url

        # 3. Hand out the code the client trades for tokens. It stands for the
        # request as it was approved.
        code = secrets.token_urlsafe(32)
        await self._put(CHALLENGE_OAUTH_CODE, code, request, CODE_TTL)
        logger.info(f"OAuth client authorized, user_id={request.user_id}, client_id={request.client_id}")
        return self._redirect_url(request, {"code": code})

    async def token(self, params: TokenParams) -> dict[str, Any]:
        """Answer a token request: an authorization code or a refresh token is traded for a new token pair.

        Raises:
            OAuthException: the refusal, in the protocol's terms.
            ClientUnavailableException: the client's metadata could not be fetched right now.
        """
        if not params.client_id:
            raise OAuthException(OAuthException.INVALID_REQUEST, "client_id is required")
        if params.grant_type == GRANT_AUTHORIZATION_CODE:
            return await self._exchange_code(params)
        if params.grant_type == GRANT_REFRESH_TOKEN:
            return await self._refresh(params)
        raise OAuthException(
            OAuthException.UNSUPPORTED_GRANT_TYPE, "grant_type must be authorization_code or refresh_token"
        )

    async def _exchange_code(self, params: TokenParams) -> dict[str, Any]:
        """Trade an authorization code for the first tokens of a grant."""
        if not params.code or not params.code_verifier or not params.redirect_uri:
            raise OAuthException(OAuthException.INVALID_REQUEST, "code, code_verifier and redirect_uri are required")
        refused = OAuthException(
            OAuthException.INVALID_GRANT, "the authorization code is invalid, expired or already used"
        )

        # 1. The client must still be one this server accepts.
        await self.clients.resolve(params.client_id)

        # 2. Take the code. It is good for one attempt, right or wrong, so a code
        # that leaked cannot be tried against several verifiers.
        request = await self._take(CHALLENGE_OAUTH_CODE, params.code)
        if request is None:
            raise refused

        # 3. It must come back from the client it was issued to, for the same
        # redirect URI and resource, with the secret only that client holds.
        if request.client_id != params.client_id or request.redirect_uri != params.redirect_uri:
            raise refused
        if params.resource and params.resource != request.resource:
            raise OAuthException(OAuthException.INVALID_TARGET, f"resource must be {request.resource}")
        if not verify_challenge(params.code_verifier, request.code_challenge):
            raise refused

        # 4. The user who approved must still be allowed in.
        user = await self.auth_service.user_repository.get_by_id(UUID(request.user_id))
        if not user or not user.is_active:
            raise refused

        # 5. Open the grant: a session of the user whose tokens open the MCP
        # endpoint and nothing else.
        tokens = await self.auth_service.start_session(user, self._profile(request.client_id, request.scope))
        return _token_response(tokens, request.scope)

    async def _refresh(self, params: TokenParams) -> dict[str, Any]:
        """Trade a refresh token for the next token pair of its grant.

        Refresh tokens are single use, under the same rules as a browser session's.
        """
        if not params.refresh_token:
            raise OAuthException(OAuthException.INVALID_REQUEST, "refresh_token is required")
        refused = OAuthException(OAuthException.INVALID_GRANT, "the refresh token is invalid, expired or already used")

        # 1. It must be a refresh token of a grant, issued for this resource to
        # the client presenting it. The client is not resolved again: the token
        # names the one it was issued to.
        try:
            claims = verify_token(
                params.refresh_token, expected_type=TOKEN_TYPE_MCP_REFRESH, audience=self.config.resource
            )
        except jwt.InvalidTokenError:
            raise refused from None
        if not claims.local or claims.client_id != params.client_id:
            raise refused

        # 2. Exchange it: only the refresh token the grant currently accepts passes.
        scope = claims.scope or SCOPE_MCP
        try:
            _user, tokens = await self.auth_service.continue_session(claims, self._profile(params.client_id, scope))
        except InvalidTokenException:
            raise refused from None
        return _token_response(tokens, scope)

    async def authenticate(self, access_token: str) -> User:
        """Return the user an MCP client's access token acts for.

        The token must have been issued for the MCP endpoint, and its grant must
        still be alive, which is how ending a user's sessions cuts clients off
        before their tokens expire. A browser session token is not accepted
        here: it was never granted to a client.

        Raises:
            InvalidTokenException: the token is refused, its grant has ended, or its
                user is missing or disabled. A failure to reach the session store
                propagates instead: an outage is never answered as bad credentials.
        """
        user = await self.auth_service.authenticate(
            access_token, token_type=TOKEN_TYPE_MCP_ACCESS, audience=self.config.resource
        )
        if not user.is_active:
            raise InvalidTokenException()
        return user

    def _profile(self, client_id: str, scope: str) -> TokenProfile:
        """Describe the tokens of a grant to one client."""
        return TokenProfile(
            access_type=TOKEN_TYPE_MCP_ACCESS,
            refresh_type=TOKEN_TYPE_MCP_REFRESH,
            audience=self.config.resource,
            client_id=client_id,
            scope=scope,
        )

    def _redirect_error(self, request: AuthorizationRequest, refusal: OAuthException) -> OAuthRedirectException:
        """Build the redirect that tells a client why it was refused."""
        url = self._redirect_url(request, {"error": refusal.code, "error_description": refusal.description})
        return OAuthRedirectException(url, refusal)

    def _redirect_url(self, request: AuthorizationRequest, params: dict[str, str]) -> str:
        """Add the answer to the client's redirect URI, with the state it sent and this server's issuer.

        The issuer lets a client that talks to several authorization servers
        notice an answer from the wrong one (RFC 9207).
        """
        target = urlsplit(request.redirect_uri)
        query = dict(parse_qsl(target.query, keep_blank_values=True)) | params
        if request.state:
            query["state"] = request.state
        query["iss"] = self.config.issuer
        return target._replace(query=urlencode(query)).geturl()

    async def _put(self, kind: str, entry_id: str, request: AuthorizationRequest, ttl: timedelta) -> None:
        await self.auth_service.challenges.put(kind, entry_id, json.dumps(asdict(request)), ttl)

    async def _take(self, kind: str, entry_id: str) -> AuthorizationRequest | None:
        """Return a stored request and remove it, or None when there is none."""
        if not entry_id:
            return None
        payload = await self.auth_service.challenges.take(kind, entry_id)
        return AuthorizationRequest(**json.loads(payload)) if payload is not None else None


def _token_response(tokens: dict[str, Any], scope: str) -> dict[str, Any]:
    """Shape a token pair as a token response (RFC 6749, section 5.1)."""
    return {
        "access_token": tokens["access_token"],
        "token_type": "Bearer",
        "expires_in": tokens["expires_in"],
        "refresh_token": tokens["refresh_token"],
        "scope": scope,
    }
