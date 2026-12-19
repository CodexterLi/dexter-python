"""
OAuth clients of the MCP endpoint

A client is an application a user may let act for them. There is no
registration endpoint: a client is either listed in the configuration
(MCP_OAUTH_CLIENTS) or identifies itself with a Client ID Metadata Document, a
JSON document it publishes at the https URL it uses as its client ID
(draft-ietf-oauth-client-id-metadata-document).

The rules here are shared with the Go backends: which redirect URIs are
acceptable, what a metadata document must say, how long it is cached.
"""

import hashlib
import json
import unicodedata
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import SplitResult, urlsplit

from redis.asyncio import Redis

from app.core.logging import logger
from app.core.security.public_fetch import (
    AddressRefusedError,
    FetchedDocument,
    FetchRejectedError,
    FetchUnavailableError,
    fetch_public_document,
)
from services.auth.config import OAuthClientSettings
from services.auth.redis_keys import AuthKeys
from services.auth.services.exceptions import ClientUnavailableException, OAuthException

# Limits of fetching a metadata document. The size is the maximum the draft
# recommends: a document is a handful of short fields.
FETCH_TIMEOUT_SECONDS = 5.0
MAX_DOCUMENT_BYTES = 5 * 1024

# How long a fetched document is reused. Its own Cache-Control max-age decides
# within these bounds, so a client can neither make this server fetch on every
# request nor pin an old document for good.
CACHE_TTL_MIN = timedelta(minutes=5)
CACHE_TTL_DEFAULT = timedelta(hours=1)
CACHE_TTL_MAX = timedelta(hours=24)

# Bounds the name a client gives itself, which ends up on the consent page.
MAX_NAME_LENGTH = 80

# The hosts a redirect over plain http may name.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# What a public client using the authorization code flow declares, when it declares anything.
AUTH_METHOD_NONE = "none"
GRANT_AUTHORIZATION_CODE = "authorization_code"
RESPONSE_TYPE_CODE = "code"

# Downloads the metadata document at a client ID.
DocumentFetcher = Callable[[str], Awaitable[FetchedDocument]]


@dataclass(frozen=True)
class OAuthClient:
    """A public OAuth client."""

    client_id: str
    # Shown to the user on the consent page. It is whatever the client says
    # about itself, so it identifies nothing.
    name: str
    # The only places an authorization may be sent back to.
    redirect_uris: tuple[str, ...]
    # Whether the client comes from this service's configuration rather than
    # from a document fetched from the client's site.
    registered: bool = False

    def allows_redirect(self, uri: str) -> bool:
        """Report whether an authorization for the client may be sent to `uri`.

        The URI must be one the client registered, compared as a plain string:
        no normalization, no prefix or pattern matching. The one exception is
        the port of a loopback redirect: a native application listens on
        whatever port the system hands it, so only scheme, host, path and query
        have to match (RFC 8252, section 7.3).
        """
        if uri in self.redirect_uris:
            return True
        try:
            requested = _parse_redirect_uri(uri)
        except ValueError:
            return False
        return _is_loopback(requested) and any(
            _same_except_port(requested, urlsplit(registered))
            for registered in self.redirect_uris
            if _is_loopback(urlsplit(registered))
        )


def _host(parts: SplitResult) -> str:
    """Return the host of a URL as it was written (urlsplit's own accessor lower-cases it)."""
    host = parts.netloc.rpartition("@")[2]
    if host.startswith("["):
        return host[1:].partition("]")[0]
    return host.partition(":")[0]


def _is_loopback(parts: SplitResult) -> bool:
    return parts.scheme == "http" and _host(parts) in LOOPBACK_HOSTS


def _same_except_port(a: SplitResult, b: SplitResult) -> bool:
    return (a.scheme, _host(a), a.path, a.query) == (b.scheme, _host(b), b.path, b.query)


def _parse_redirect_uri(uri: str) -> SplitResult:
    """Accept the redirect URIs the MCP authorization rules allow: https anywhere, or http on this machine.

    Anything else could hand an authorization code to whoever sits on the
    network path, or to a script.

    Raises:
        ValueError: says why the URI is not acceptable.
    """
    try:
        parts = urlsplit(uri)
    except ValueError:
        raise ValueError("not a URL") from None
    if not _host(parts):
        raise ValueError("must be an absolute URL")
    if "#" in uri:
        raise ValueError("must not have a fragment")
    if "@" in parts.netloc:
        raise ValueError("must not carry credentials")
    if parts.scheme == "https" or _is_loopback(parts):
        return parts
    raise ValueError("must be https, or http on localhost")


def validate_redirect_uri(uri: str) -> None:
    """Check a URI that is to be registered as a redirect URI.

    Raises:
        ValueError: says why it cannot be one.
    """
    _parse_redirect_uri(uri)


def is_metadata_document_id(client_id: str) -> bool:
    """Report whether a client ID has the form of a metadata document URL, as opposed to a plain name."""
    return client_id.startswith("https://")


def validate_metadata_document_id(client_id: str) -> None:
    """Check a client ID that is the URL of a metadata document (section 3 of the draft).

    The URL is never normalized: it is compared and fetched exactly as the client gave it.

    Raises:
        ValueError: says what is wrong with it.
    """
    try:
        parts = urlsplit(client_id)
    except ValueError:
        raise ValueError("not a URL") from None
    if parts.scheme != "https":
        raise ValueError("must use https")
    if not _host(parts):
        raise ValueError("must name a host")
    if "@" in parts.netloc:
        raise ValueError("must not carry credentials")
    if "#" in client_id:
        raise ValueError("must not have a fragment")
    if parts.path in ("", "/"):
        raise ValueError("must have a path")
    if any(segment in (".", "..") for segment in parts.path.split("/")):
        raise ValueError("must not have dot segments")


def display_name(name: str) -> str:
    """Make a client-supplied name fit for one line of the consent page."""
    name = "".join(" " if unicodedata.category(char) == "Cc" else char for char in name).strip()
    return name[:MAX_NAME_LENGTH] + "…" if len(name) > MAX_NAME_LENGTH else name


def registered_clients(entries: Iterable[OAuthClientSettings]) -> dict[str, OAuthClient]:
    """Build the clients of the configuration, keyed by client ID.

    A registered client always wins over fetching. Its ID may itself be the URL
    of a metadata document: that pins a known client to the redirect URIs
    written in the settings, and lets it in where its document cannot be fetched.

    Raises:
        ValueError: an entry is unusable; a configuration mistake must stop the startup.
    """
    clients: dict[str, OAuthClient] = {}
    for entry in entries:
        try:
            if not entry.client_id:
                raise ValueError("client_id is required")
            if not entry.name.strip():
                raise ValueError("name is required")
            if not entry.redirect_uris:
                raise ValueError("redirect_uris needs at least one URI")
            for uri in entry.redirect_uris:
                _check_redirect_uri(uri)
            if entry.client_id in clients:
                raise ValueError("is listed twice")
        except ValueError as e:
            raise ValueError(f"MCP_OAUTH_CLIENTS: client {entry.client_id!r}: {e}") from None
        clients[entry.client_id] = OAuthClient(
            client_id=entry.client_id, name=entry.name, redirect_uris=tuple(entry.redirect_uris), registered=True
        )
    return clients


def _check_redirect_uri(uri: str) -> None:
    try:
        validate_redirect_uri(uri)
    except ValueError as e:
        raise ValueError(f"redirect URI {uri}: {e}") from None


def parse_document(client_id: str, body: bytes) -> OAuthClient:
    """Check a metadata document fetched from `client_id` and return the client it describes.

    The property names are those of dynamic client registration (RFC 7591);
    properties this server does not know are ignored.

    Raises:
        ValueError: says why the document is not acceptable.
    """
    try:
        document = json.loads(body)
        if not isinstance(document, dict):
            raise ValueError
        name = _text(document, "client_name")
        redirect_uris = _texts(document, "redirect_uris")
        auth_methods = _texts(document, "token_endpoint_auth_methods_supported") or (
            [_text(document, "token_endpoint_auth_method")] if _text(document, "token_endpoint_auth_method") else []
        )
        grant_types, response_types = _texts(document, "grant_types"), _texts(document, "response_types")
        declared_id = _text(document, "client_id")
    except ValueError:
        raise ValueError("is not a JSON object with the expected properties") from None

    # The document must say it is the document of this very URL, compared as
    # plain strings: otherwise one site could present another site's document.
    if declared_id != client_id:
        raise ValueError("client_id does not match the URL it was fetched from")
    if document.get("client_secret") is not None or document.get("client_secret_expires_at") is not None:
        raise ValueError("must not carry a client secret")
    if not _allows(auth_methods, AUTH_METHOD_NONE):
        raise ValueError("only public clients are supported (token_endpoint_auth_method none)")
    if not _allows(grant_types, GRANT_AUTHORIZATION_CODE):
        raise ValueError("grant_types must include authorization_code")
    if not _allows(response_types, RESPONSE_TYPE_CODE):
        raise ValueError("response_types must include code")

    name = display_name(name)
    if not name:
        raise ValueError("client_name is required")
    # A redirect URI this server would never send anyone to is dropped rather
    # than failing the document: it simply never matches.
    usable = tuple(uri for uri in redirect_uris if _is_redirect_uri(uri))
    if not usable:
        raise ValueError("redirect_uris needs at least one URI")
    return OAuthClient(client_id=client_id, name=name, redirect_uris=usable)


def _text(document: dict[str, Any], name: str) -> str:
    """Return a string property, "" when it is absent or null; any other type is a malformed document."""
    value = document.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError
    return value


def _texts(document: dict[str, Any], name: str) -> list[str]:
    """Return a list-of-strings property, [] when it is absent or null."""
    value = document.get(name)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError
    return value


def _allows(declared: list[str], want: str) -> bool:
    """Report whether a list the client declared includes `want`; an absent list leaves the default in place."""
    return not declared or want in declared


def _is_redirect_uri(uri: str) -> bool:
    try:
        validate_redirect_uri(uri)
    except ValueError:
        return False
    return True


def cache_ttl(cache_control: str) -> timedelta:
    """Return how long a document served with this Cache-Control header is reused.

    A server that forbids caching gets the shortest time there is, not none:
    otherwise a client could make this server fetch its document on every request.
    """
    for directive in cache_control.split(","):
        name, _, value = directive.strip().partition("=")
        name = name.lower()
        if name in ("no-store", "no-cache"):
            return CACHE_TTL_MIN
        if name == "max-age":
            try:
                seconds = int(value.strip('"'))
            except ValueError:
                return CACHE_TTL_DEFAULT
            if seconds <= 0:
                return CACHE_TTL_DEFAULT
            return min(max(timedelta(seconds=seconds), CACHE_TTL_MIN), CACHE_TTL_MAX)
    return CACHE_TTL_DEFAULT


async def fetch_client_document(client_id: str) -> FetchedDocument:
    """Download the metadata document at a client ID: public addresses only, no redirects, bounded."""
    return await fetch_public_document(client_id, max_bytes=MAX_DOCUMENT_BYTES, timeout=FETCH_TIMEOUT_SECONDS)


class ClientResolver:
    """Finds the client behind a client ID."""

    def __init__(
        self,
        registered: dict[str, OAuthClient],
        redis: Redis,
        issuer: str,
        fetch: DocumentFetcher | None = None,
    ) -> None:
        """
        Args:
            registered: The clients of the configuration.
            redis: Where fetched documents are cached.
            issuer: This authorization server's own URL, which no client may claim as its ID.
            fetch: Downloads metadata documents; None when they are switched off,
                in which case only the registered clients exist.
        """
        self._registered = registered
        self._redis = redis
        self._issuer = issuer
        self._fetch = fetch

    async def resolve(self, client_id: str) -> OAuthClient:
        """Return the client.

        Raises:
            OAuthException: `invalid_client`: there is no such client, or its metadata is not acceptable.
            ClientUnavailableException: its metadata could not be fetched right now.
        """
        client = self._registered.get(client_id)
        if client is not None:
            return client
        if self._fetch is None or not is_metadata_document_id(client_id):
            raise OAuthException.invalid_client("unknown client")

        try:
            validate_metadata_document_id(client_id)
        except ValueError as e:
            raise OAuthException.invalid_client(f"client_id {e}") from None
        if client_id.startswith(self._issuer + "/"):
            raise OAuthException.invalid_client("client_id must not point at this server")

        return await self._cached(client_id) or await self._fetch_client(client_id, self._fetch)

    async def _fetch_client(self, client_id: str, fetch: DocumentFetcher) -> OAuthClient:
        """Download, check and cache the metadata document of a client."""
        try:
            fetched = await fetch(client_id)
        except FetchUnavailableError as e:
            logger.warning(f"Client metadata document unavailable, client_id={client_id}: {e}")
            raise ClientUnavailableException() from None
        except AddressRefusedError:
            raise OAuthException.invalid_client("client_id must resolve to a public address") from None
        except FetchRejectedError as e:
            logger.warning(f"Client metadata document rejected, client_id={client_id}: {e}")
            raise OAuthException.invalid_client("the client metadata document could not be read") from None

        try:
            client = parse_document(client_id, fetched.body)
        except ValueError as e:
            raise OAuthException.invalid_client(f"client metadata document: {e}") from None

        await self._store(client, cache_ttl(fetched.cache_control))
        return client

    async def _cached(self, client_id: str) -> OAuthClient | None:
        """Return the client from the cache, or None. A cache that cannot be read only costs a fetch."""
        try:
            payload = await self._redis.get(_cache_key(client_id))
        except Exception as e:
            logger.warning(f"Client metadata cache unavailable: {e}")
            return None
        if payload is None:
            return None
        try:
            cached = json.loads(payload)
            client = OAuthClient(
                client_id=cached["client_id"], name=cached["client_name"], redirect_uris=tuple(cached["redirect_uris"])
            )
        except (ValueError, KeyError, TypeError):
            return None
        return client if client.client_id == client_id else None

    async def _store(self, client: OAuthClient, ttl: timedelta) -> None:
        """Cache a checked client. Only valid documents get here, so a failure is never remembered."""
        payload = json.dumps(
            {"client_id": client.client_id, "client_name": client.name, "redirect_uris": list(client.redirect_uris)}
        )
        try:
            await self._redis.set(_cache_key(client.client_id), payload, px=int(ttl.total_seconds() * 1000))
        except Exception as e:
            logger.warning(f"Client metadata cache unavailable: {e}")


def _cache_key(client_id: str) -> str:
    return AuthKeys.oauth_client(hashlib.sha256(client_id.encode()).hexdigest())
