"""
Fetching a small document from a URL a stranger chose

The URL is untrusted, so the fetch must never reach this machine, its private
network, a cloud metadata service or anything else that is only reachable from
the inside (server-side request forgery). The rules are the ones the Go backends
apply when they fetch OAuth client metadata:

- The host name is resolved here, and every address it resolves to must be an
  ordinary public one. The connection is then made to one of exactly those
  addresses, so a second, different answer from the name server changes nothing.
- No proxy from the environment: it would connect on this server's behalf,
  past the address check.
- No redirects, no cookies, a bounded time and a bounded size.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2
from opentelemetry.trace import SpanKind

from app.core.tracing import start_span

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
# Turns a host name and port into the addresses it resolves to.
Resolver = Callable[[str, int], Awaitable[list[str]]]

# Special-purpose address blocks (RFC 6890 and the IANA registries it started)
# that the standard library still counts as global. None of them is a place a
# public document can legitimately live. The list is the Go backends'.
_SPECIAL_USE = tuple(
    ipaddress.ip_network(block)
    for block in (
        "0.0.0.0/8",  # "this network"
        "100.64.0.0/10",  # carrier-grade NAT
        "192.0.0.0/24",  # IETF protocol assignments
        "192.0.2.0/24",  # documentation
        "192.88.99.0/24",  # 6to4 relay anycast
        "198.18.0.0/15",  # benchmarking
        "198.51.100.0/24",  # documentation
        "203.0.113.0/24",  # documentation
        "240.0.0.0/4",  # reserved, and broadcast
        "64:ff9b::/96",  # NAT64: an IPv4 address in disguise
        "64:ff9b:1::/48",  # local-use NAT64
        "100::/64",  # discard-only
        "2001::/23",  # IETF protocol assignments, Teredo included
        "2001:db8::/32",  # documentation
        "2002::/16",  # 6to4: an IPv4 address in disguise
        "3fff::/20",  # documentation
        "5f00::/16",  # segment routing
    )
)


class FetchError(Exception):
    """The document could not be fetched; the subclass says whether asking again can help."""


class AddressRefusedError(FetchError):
    """The URL leads to an address that is not a public one."""


class FetchRejectedError(FetchError):
    """The URL answered, but not with a document that is accepted. Asking again will not help."""


class FetchUnavailableError(FetchError):
    """The URL could not be reached right now (network failure, timeout, 5xx, 429)."""


@dataclass(frozen=True)
class FetchedDocument:
    """What a URL served."""

    body: bytes
    cache_control: str  # the Cache-Control response header, "" when absent


def is_public_address(address: str | IPAddress) -> bool:
    """Report whether an address is an ordinary one on the public Internet."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    # An IPv4 address written as IPv6 (::ffff:10.0.0.1) is still that IPv4 address.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast:
        return False
    return not any(ip.version == block.version and ip in block for block in _SPECIAL_USE)


async def resolve_host(host: str, port: int) -> list[str]:
    """Resolve a host name with the system resolver; an IP literal resolves to itself."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def fetch_public_document(
    url: str,
    *,
    max_bytes: int,
    timeout: float,
    resolve: Resolver = resolve_host,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> FetchedDocument:
    """GET the JSON document at an https `url` that a stranger chose.

    `resolve` and `transport` exist for tests, which have no network.

    Raises:
        AddressRefusedError: the host resolves to an address that is not public.
        FetchRejectedError: a status other than 200 (a redirect included), or more than `max_bytes`.
        FetchUnavailableError: a network failure, a timeout, a 5xx or a 429.
    """
    with start_span("GET", kind=SpanKind.CLIENT, attributes={"http.request.method": "GET"}) as span:
        target = urlsplit(url)
        host, port = target.hostname or "", target.port or 443
        span.set_attributes({"server.address": host, "server.port": port})
        try:
            async with asyncio.timeout(timeout):
                address = await _public_address(host, port, resolve)
                document, status = await _get(url, address, max_bytes, timeout, transport)
        except (TimeoutError, httpx2.HTTPError, OSError) as e:
            span.set_attribute("error.type", type(e).__qualname__)
            raise FetchUnavailableError(f"{type(e).__name__} while fetching the document") from None
        span.set_attribute("http.response.status_code", status)

    if status >= 500 or status == 429:
        raise FetchUnavailableError(f"status {status}")
    if document is None:
        raise FetchRejectedError(f"status {status}")
    return document


async def _public_address(host: str, port: int, resolve: Resolver) -> str:
    """Resolve `host` and return an address to connect to, refusing a host with any non-public address."""
    addresses = await resolve(host, port)
    if not addresses or not all(is_public_address(address) for address in addresses):
        raise AddressRefusedError("address is not a public one")
    return addresses[0]


async def _get(
    url: str, address: str, max_bytes: int, timeout: float, transport: httpx2.AsyncBaseTransport | None
) -> tuple[FetchedDocument | None, int]:
    """GET `url` from `address`; returns (document, status), the document only for a 200."""
    target = urlsplit(url)
    host = target.hostname or ""
    # Connect to the address that was checked, and keep talking to the host that was
    # asked for: its name goes into the Host header and the TLS handshake.
    literal = f"[{address}]" if ":" in address else address
    pinned = target._replace(netloc=f"{literal}:{target.port}" if target.port else literal).geturl()
    authority = f"{host}:{target.port}" if target.port else host

    async with (
        # A client of its own per fetch: no cookies, no proxy, a fresh and checked connection.
        httpx2.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout) as client,
        client.stream(
            "GET",
            pinned,
            headers={"Host": authority, "Accept": "application/json"},
            extensions={"sni_hostname": host},
        ) as response,
    ):
        if response.status_code != 200:
            return None, response.status_code

        body = bytearray()
        # Counted after decompression, so a small compressed body cannot unfold into a large one.
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise FetchRejectedError(f"larger than {max_bytes} bytes")
        return FetchedDocument(bytes(body), response.headers.get("Cache-Control", "")), 200
