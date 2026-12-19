"""
OAuth clients: the redirect URI rule, Client ID Metadata Documents (validation,
caching, failures), and the fetch that must never reach a non-public address.

There is no network: the name resolver and the HTTP transport are stand-ins.
"""

import json
from datetime import timedelta
from typing import Any

import fakeredis
import httpx2
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from app.core.security.public_fetch import (
    AddressRefusedError,
    FetchedDocument,
    FetchRejectedError,
    FetchUnavailableError,
    fetch_public_document,
    is_public_address,
)
from services.auth.services.exceptions import ClientUnavailableException, OAuthException
from services.auth.services.oauth_clients import (
    MAX_DOCUMENT_BYTES,
    ClientResolver,
    OAuthClient,
    cache_ttl,
    parse_document,
    validate_metadata_document_id,
    validate_redirect_uri,
)

ISSUER = "https://api.example.com"
CLIENT_ID = "https://agent.example.org/oauth/client.json"
PUBLIC_ADDRESS = "93.184.216.34"

DOCUMENT: dict[str, Any] = {
    "client_id": CLIENT_ID,
    "client_name": "Agent",
    "redirect_uris": ["https://agent.example.org/done", "http://localhost/callback"],
}


def _document(**overrides: Any) -> bytes:
    """A valid metadata document with some properties changed; an override of None drops the property."""
    document = DOCUMENT | overrides
    return json.dumps({name: value for name, value in document.items() if value is not None}).encode()


# ============ Redirect URIs ============


@pytest.mark.parametrize(
    ("uri", "acceptable"),
    [
        ("https://app.example.com/callback", True),
        ("https://app.example.com:8443/cb?x=1", True),
        ("http://localhost/callback", True),
        ("http://localhost:8080/callback", True),
        ("http://127.0.0.1:9000/", True),
        ("http://[::1]:9000/cb", True),
        # Plain http anywhere else could hand the code to whoever sits on the network path.
        ("http://app.example.com/callback", False),
        ("http://localhost.example.com/callback", False),
        ("http://127.0.0.2/callback", False),
        ("http://LOCALHOST/callback", False),
        # A custom scheme can be claimed by any application on the device; scripts are worse.
        ("myapp://callback", False),
        ("javascript:alert(1)", False),
        ("https://app.example.com/cb#fragment", False),
        ("https://app.example.com/cb#", False),
        ("https://user:pass@app.example.com/cb", False),
        ("/callback", False),
        ("https://", False),
        ("", False),
    ],
)
def test_redirect_uri_must_be_https_or_http_on_this_machine(uri: str, acceptable: bool) -> None:
    if acceptable:
        validate_redirect_uri(uri)
    else:
        with pytest.raises(ValueError):
            validate_redirect_uri(uri)


@pytest.mark.parametrize(
    ("requested", "allowed"),
    [
        ("https://app.example.com/cb", True),
        # Compared as plain strings: no normalization, no prefix or pattern matching.
        ("https://app.example.com/cb/", False),
        ("https://app.example.com/cb?x=1", False),
        ("https://APP.example.com/cb", False),
        ("https://app.example.com:443/cb", False),
        ("https://app.example.com.evil.net/cb", False),
        ("https://evil.net/https://app.example.com/cb", False),
        # The port of a loopback redirect is the one thing that may differ (RFC 8252).
        ("http://127.0.0.1/callback", True),
        ("http://127.0.0.1:51004/callback", True),
        ("http://127.0.0.1:51004/other", False),
        ("http://127.0.0.1:51004/callback?x=1", False),
        ("http://localhost:51004/callback", False),
        ("https://127.0.0.1:51004/callback", False),
        ("", False),
    ],
)
def test_redirect_uri_must_be_a_registered_one(requested: str, allowed: bool) -> None:
    client = OAuthClient("cli", "CLI", ("https://app.example.com/cb", "http://127.0.0.1/callback"))

    assert client.allows_redirect(requested) is allowed


# ============ Client ID Metadata Documents ============


@pytest.mark.parametrize(
    ("client_id", "problem"),
    [
        ("https://agent.example.org/client.json", None),
        ("https://agent.example.org:8443/a/b?version=2", None),
        ("http://agent.example.org/client.json", "must use https"),
        ("https://agent.example.org", "must have a path"),
        ("https://agent.example.org/", "must have a path"),
        ("https://agent.example.org/a/../client.json", "must not have dot segments"),
        ("https://agent.example.org/./client.json", "must not have dot segments"),
        ("https://agent.example.org/client.json#frag", "must not have a fragment"),
        ("https://user:pass@agent.example.org/client.json", "must not carry credentials"),
        ("https:///client.json", "must name a host"),
    ],
)
def test_metadata_document_id_must_be_a_plain_https_url_with_a_path(client_id: str, problem: str | None) -> None:
    if problem is None:
        validate_metadata_document_id(client_id)
    else:
        with pytest.raises(ValueError, match=problem):
            validate_metadata_document_id(client_id)


def test_valid_document_describes_the_client() -> None:
    body = _document(
        client_name="  Agent\tOne\n",
        redirect_uris=["https://agent.example.org/done", "myapp://cb", "http://agent.example.org/cb"],
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        logo_uri="https://agent.example.org/logo.png",
        something_new={"ignored": True},
    )

    client = parse_document(CLIENT_ID, body)

    assert client.client_id == CLIENT_ID
    # Control characters become spaces; the name fits on one line.
    assert client.name == "Agent One"
    # Redirect URIs this server would never send anyone to are dropped, not fatal.
    assert client.redirect_uris == ("https://agent.example.org/done",)
    assert client.registered is False


def test_client_name_is_cut_to_a_length_that_fits_the_consent_page() -> None:
    client = parse_document(CLIENT_ID, _document(client_name="A" * 200))

    assert client.name == "A" * 80 + "…"


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        pytest.param(b"not json", "is not a JSON object", id="not-json"),
        pytest.param(b"[]", "is not a JSON object", id="not-an-object"),
        pytest.param(
            _document(redirect_uris="https://agent.example.org/done"), "is not a JSON object", id="wrong-type"
        ),
        # One site must not be able to present another site's document.
        pytest.param(_document(client_id="https://other.example.org/client.json"), "does not match", id="another-id"),
        pytest.param(_document(client_id=CLIENT_ID + "/"), "does not match", id="id-not-exactly-the-url"),
        pytest.param(_document(client_id=None), "does not match", id="no-id"),
        pytest.param(_document(client_name=None), "client_name is required", id="no-name"),
        pytest.param(_document(client_name=" \n "), "client_name is required", id="blank-name"),
        pytest.param(_document(redirect_uris=None), "redirect_uris needs at least one", id="no-redirect-uris"),
        pytest.param(_document(redirect_uris=["myapp://cb"]), "redirect_uris needs at least one", id="none-usable"),
        pytest.param(_document(client_secret="s3cret"), "must not carry a client secret", id="client-secret"),
        pytest.param(_document(client_secret_expires_at=0), "must not carry a client secret", id="secret-expiry"),
        pytest.param(
            _document(token_endpoint_auth_method="client_secret_basic"), "only public clients", id="confidential"
        ),
        pytest.param(
            _document(token_endpoint_auth_methods_supported=["private_key_jwt"]), "only public clients", id="jwt-auth"
        ),
        pytest.param(_document(grant_types=["client_credentials"]), "grant_types must include", id="another-grant"),
        pytest.param(_document(response_types=["token"]), "response_types must include", id="implicit"),
    ],
)
def test_unacceptable_document_is_refused(body: bytes, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        parse_document(CLIENT_ID, body)


@pytest.mark.parametrize(
    ("cache_control", "expected"),
    [
        ("", timedelta(hours=1)),
        ("public", timedelta(hours=1)),
        ("max-age=3600", timedelta(hours=1)),
        ("public, max-age=600", timedelta(minutes=10)),
        ('max-age="900"', timedelta(minutes=15)),
        # Bounded both ways, whatever the client's server asks for.
        ("max-age=1", timedelta(minutes=5)),
        ("max-age=31536000", timedelta(hours=24)),
        ("no-store", timedelta(minutes=5)),
        ("no-cache, max-age=86400", timedelta(minutes=5)),
        ("max-age=0", timedelta(hours=1)),
        ("max-age=soon", timedelta(hours=1)),
    ],
)
def test_document_is_cached_for_what_its_server_allows_within_bounds(cache_control: str, expected: timedelta) -> None:
    assert cache_ttl(cache_control) == expected


# ============ Resolving a client ============


class Site:
    """Stands in for the client's site: what the fetch of its document returns, and how often it was asked."""

    def __init__(self, result: FetchedDocument | Exception) -> None:
        self.result = result
        self.fetched: list[str] = []

    async def fetch(self, client_id: str) -> FetchedDocument:
        self.fetched.append(client_id)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


REGISTERED = {
    "cli": OAuthClient("cli", "CLI", ("http://127.0.0.1/callback",), registered=True),
    CLIENT_ID + "-pinned": OAuthClient(CLIENT_ID + "-pinned", "Pinned", ("https://a.example/cb",), registered=True),
}


def _resolver(redis: fakeredis.FakeAsyncRedis, site: Site | None) -> ClientResolver:
    return ClientResolver(REGISTERED, redis, ISSUER, fetch=site.fetch if site else None)


@pytest.mark.asyncio
async def test_registered_client_wins_and_is_never_fetched(redis: fakeredis.FakeAsyncRedis) -> None:
    site = Site(FetchedDocument(_document(), ""))
    resolver = _resolver(redis, site)

    assert await resolver.resolve("cli") is REGISTERED["cli"]
    # Also when its ID has the form of a metadata document URL.
    assert (await resolver.resolve(CLIENT_ID + "-pinned")).registered is True
    assert site.fetched == []


@pytest.mark.asyncio
async def test_document_is_fetched_once_and_then_served_from_the_cache(
    redis: fakeredis.FakeAsyncRedis, clock: Any
) -> None:
    site = Site(FetchedDocument(_document(), "max-age=600"))
    resolver = _resolver(redis, site)

    first, second = await resolver.resolve(CLIENT_ID), await resolver.resolve(CLIENT_ID)

    assert first == second == OAuthClient(CLIENT_ID, "Agent", tuple(DOCUMENT["redirect_uris"]))
    assert site.fetched == [CLIENT_ID]

    # Once the time its server allowed has passed, the document is fetched again.
    clock.shift(timedelta(minutes=10, seconds=1))
    await resolver.resolve(CLIENT_ID)
    assert site.fetched == [CLIENT_ID, CLIENT_ID]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("client_id", "description"),
    [
        ("nobody", "unknown client"),
        ("http://agent.example.org/client.json", "unknown client"),
        ("https://agent.example.org/", "client_id must have a path"),
        ("https://agent.example.org/a/../b", "client_id must not have dot segments"),
        (ISSUER + "/client.json", "client_id must not point at this server"),
    ],
)
async def test_client_id_that_cannot_be_a_client_is_refused_without_fetching(
    redis: fakeredis.FakeAsyncRedis, client_id: str, description: str
) -> None:
    site = Site(FetchedDocument(_document(client_id=client_id), ""))

    with pytest.raises(OAuthException) as refusal:
        await _resolver(redis, site).resolve(client_id)

    assert (refusal.value.code, refusal.value.description) == ("invalid_client", description)
    assert site.fetched == []


@pytest.mark.asyncio
async def test_documents_are_not_fetched_when_they_are_switched_off(redis: fakeredis.FakeAsyncRedis) -> None:
    resolver = _resolver(redis, None)

    with pytest.raises(OAuthException, match="invalid_client: unknown client"):
        await resolver.resolve(CLIENT_ID)
    assert (await resolver.resolve("cli")).name == "CLI"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "description"),
    [
        (AddressRefusedError("10.0.0.5"), "client_id must resolve to a public address"),
        (FetchRejectedError("status 404"), "the client metadata document could not be read"),
        (FetchedDocument(b"{}", ""), "client metadata document: client_id does not match the URL it was fetched from"),
    ],
    ids=["non-public-address", "not-served", "invalid-document"],
)
async def test_unacceptable_document_is_invalid_client_and_is_not_cached(
    redis: fakeredis.FakeAsyncRedis, result: FetchedDocument | Exception, description: str
) -> None:
    site = Site(result)
    resolver = _resolver(redis, site)

    for _ in range(2):
        with pytest.raises(OAuthException) as refusal:
            await resolver.resolve(CLIENT_ID)
        assert (refusal.value.code, refusal.value.description) == ("invalid_client", description)

    # A failure is never remembered: the client may fix its document.
    assert site.fetched == [CLIENT_ID, CLIENT_ID]
    site.result = FetchedDocument(_document(), "")
    assert (await resolver.resolve(CLIENT_ID)).name == "Agent"


@pytest.mark.asyncio
async def test_document_that_cannot_be_reached_right_now_is_unavailable_not_invalid(
    redis: fakeredis.FakeAsyncRedis,
) -> None:
    site = Site(FetchUnavailableError("status 503"))
    resolver = _resolver(redis, site)

    with pytest.raises(ClientUnavailableException):
        await resolver.resolve(CLIENT_ID)

    site.result = FetchedDocument(_document(), "")
    assert (await resolver.resolve(CLIENT_ID)).name == "Agent"


@pytest.mark.asyncio
async def test_cache_outage_only_costs_a_fetch(
    redis: fakeredis.FakeAsyncRedis, redis_server: fakeredis.FakeServer
) -> None:
    site = Site(FetchedDocument(_document(), ""))
    redis_server.connected = False

    assert (await _resolver(redis, site).resolve(CLIENT_ID)).name == "Agent"
    assert site.fetched == [CLIENT_ID]


# ============ Public addresses only ============


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("93.184.216.34", True),
        ("8.8.8.8", True),
        ("2606:4700:4700::1111", True),
        ("127.0.0.1", False),
        ("::1", False),
        ("10.0.0.5", False),
        ("172.16.0.1", False),
        ("192.168.1.1", False),
        ("169.254.169.254", False),  # link-local: the cloud metadata service
        ("fe80::1", False),
        ("fc00::1", False),
        ("100.64.0.1", False),  # carrier-grade NAT
        ("198.18.0.1", False),  # benchmarking; what a fake-IP DNS proxy answers with
        ("224.0.0.1", False),  # multicast
        ("ff02::1", False),
        ("0.0.0.0", False),
        ("::", False),
        ("192.0.2.1", False),  # documentation
        ("203.0.113.9", False),
        ("2001:db8::1", False),
        ("192.0.0.9", False),
        ("192.88.99.1", False),
        ("240.0.0.1", False),
        ("255.255.255.255", False),
        ("::ffff:10.0.0.1", False),  # an IPv4 address written as IPv6 is still that address
        ("::ffff:127.0.0.1", False),
        ("::ffff:8.8.8.8", True),
        ("64:ff9b::a00:1", False),  # NAT64
        ("2002:a00:1::1", False),  # 6to4
        ("2001::1", False),  # Teredo
        ("not-an-address", False),
    ],
)
def test_only_ordinary_public_addresses_count_as_public(address: str, public: bool) -> None:
    assert is_public_address(address) is public


class Network:
    """Stands in for the name server and the remote site of a fetch."""

    def __init__(self, addresses: list[str], response: httpx2.Response | Exception | None = None) -> None:
        self.addresses = addresses
        self.response = response if response is not None else httpx2.Response(200, content=_document())
        self.requests: list[httpx2.Request] = []
        self.transport = httpx2.MockTransport(self._handle)

    async def resolve(self, host: str, port: int) -> list[str]:
        self.resolved = (host, port)
        return self.addresses

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    async def fetch(self, url: str = CLIENT_ID) -> FetchedDocument:
        return await fetch_public_document(
            url, max_bytes=MAX_DOCUMENT_BYTES, timeout=5.0, resolve=self.resolve, transport=self.transport
        )


@pytest.mark.asyncio
async def test_fetch_connects_to_the_checked_address_and_sends_nothing_that_identifies_a_user(
    spans: InMemorySpanExporter,
) -> None:
    network = Network(
        [PUBLIC_ADDRESS], httpx2.Response(200, content=_document(), headers={"Cache-Control": "max-age=60"})
    )

    fetched = await network.fetch()

    assert fetched == FetchedDocument(_document(), "max-age=60")
    assert network.resolved == ("agent.example.org", 443)
    (request,) = network.requests
    # The connection goes to the address that was checked, so a second answer of the
    # name server cannot redirect it; the host still gets its name and its certificate check.
    assert request.url == f"https://{PUBLIC_ADDRESS}/oauth/client.json"
    assert request.headers["Host"] == "agent.example.org"
    assert request.extensions["sni_hostname"] == "agent.example.org"
    assert (request.method, request.headers["Accept"]) == ("GET", "application/json")
    for header in ("Cookie", "Authorization", "traceparent"):
        assert header not in request.headers
    # The outbound call is a client span of whatever request caused it.
    (span,) = spans.get_finished_spans()
    assert (span.name, span.kind) == ("GET", SpanKind.CLIENT)
    assert span.attributes == {
        "http.request.method": "GET",
        "server.address": "agent.example.org",
        "server.port": 443,
        "http.response.status_code": 200,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.0.0.5"],
        ["169.254.169.254"],
        ["198.18.0.7"],
        ["::ffff:192.168.1.10"],
        # Every address the name resolves to must be public: one internal answer is enough to refuse.
        [PUBLIC_ADDRESS, "10.0.0.5"],
        [],
    ],
    ids=["loopback", "private", "link-local", "benchmarking", "mapped-private", "mixed", "no-answer"],
)
async def test_fetch_refuses_a_host_that_resolves_to_a_non_public_address(addresses: list[str]) -> None:
    network = Network(addresses)

    with pytest.raises(AddressRefusedError):
        await network.fetch()

    assert network.requests == [], "nothing may be sent to an address that was refused"


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://127.0.0.1/client.json", "https://[::1]/client.json", "https://10.1.2.3/c"])
async def test_fetch_refuses_an_ip_literal_that_is_not_public(url: str) -> None:
    with pytest.raises(AddressRefusedError):
        await fetch_public_document(
            url, max_bytes=MAX_DOCUMENT_BYTES, timeout=5.0, transport=httpx2.MockTransport(None)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "error"),
    [
        # A redirect would move the fetch to a URL nobody validated: it is not followed.
        (httpx2.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data"}), FetchRejectedError),
        (httpx2.Response(404), FetchRejectedError),
        (httpx2.Response(204), FetchRejectedError),
        (httpx2.Response(200, content=b"x" * (MAX_DOCUMENT_BYTES + 1)), FetchRejectedError),
        (httpx2.Response(500), FetchUnavailableError),
        (httpx2.Response(503), FetchUnavailableError),
        (httpx2.Response(429), FetchUnavailableError),
        (httpx2.ConnectError("connection refused"), FetchUnavailableError),
        (httpx2.ReadTimeout("timed out"), FetchUnavailableError),
    ],
    ids=["redirect", "404", "204", "oversized", "500", "503", "429", "connect-error", "timeout"],
)
async def test_fetch_tells_a_document_that_is_wrong_from_one_that_is_unreachable(
    response: httpx2.Response | Exception, error: type[Exception]
) -> None:
    network = Network([PUBLIC_ADDRESS], response)

    with pytest.raises(error):
        await network.fetch()

    assert len(network.requests) == 1, "one request: nothing is followed or retried"


@pytest.mark.asyncio
async def test_fetch_accepts_a_document_of_exactly_the_maximum_size() -> None:
    network = Network([PUBLIC_ADDRESS], httpx2.Response(200, content=b"x" * MAX_DOCUMENT_BYTES))

    assert len((await network.fetch()).body) == MAX_DOCUMENT_BYTES


@pytest.mark.asyncio
async def test_fetch_gives_up_on_a_name_that_does_not_resolve_in_time() -> None:
    async def never(host: str, port: int) -> list[str]:
        raise TimeoutError

    with pytest.raises(FetchUnavailableError):
        await fetch_public_document(CLIENT_ID, max_bytes=MAX_DOCUMENT_BYTES, timeout=5.0, resolve=never)
