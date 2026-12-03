"""The network guard.

Every outbound request is checked here before it is sent. A refused
destination raises before httpx is handed anything, so there is no DNS lookup
and no connection.

Policies (Settings, Privacy):

    OPEN           the default. Anything may be contacted, and every request
                   that leaves this computer is logged (core/netlog.py).
    ALLOWED        "Only allow places I turned on". This computer and your own
                   network are allowed; the internet only for hosts you turned
                   on (a model provider, a mail server, a connection).
    LOOPBACK_ONLY  this computer only.

Under every policy the guard parses the host properly, refuses schemes other
than http and https, keeps 169.254.0.0/16 unreachable (the cloud metadata
range that hands out instance credentials) and blocks a short list of known
tracking hosts.

Scopes, used by the guard and shown in the log:

    LOOPBACK   127.0.0.0/8, ::1, localhost, *.localhost, host.docker.internal
    PRIVATE    10/8, 172.16/12, 192.168/16, 100.64/10 (Tailscale), fc00::/7,
               fe80::/10, *.local and single-label host names
    PUBLIC     everything else
    BLOCKED    169.254.0.0/16 and the tracker list

Hosts are classified by exact name or IP literal, never by substring:
`192.168.1.1.evil.example` is public. A DNS name that happens to resolve to a
LAN address is treated as public, which errs on the safe side.

`python -m core.egress` runs the self-test.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlsplit, urlunsplit

from core.exceptions import EgressDenied, InvalidURL

LOOPBACK_NAMES = frozenset({"localhost", "ip6-localhost", "ip6-loopback", "host.docker.internal"})

PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    # Tailscale uses the CGNAT block, not all of 100.0.0.0/8.
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

#: Never reachable. Holds the cloud metadata service.
BLOCKED_NETWORKS = (ipaddress.ip_network("169.254.0.0/16"),)

#: Hosts that exist to track people. Blocked under every policy, including
#: their subdomains. Kept short and specific: a host here must have no other use.
TRACKER_HOSTS = frozenset(
    {
        "google-analytics.com",
        "googletagmanager.com",
        "doubleclick.net",
        "connect.facebook.net",
        "hotjar.com",
        "api.segment.io",
        "cdn.segment.com",
        "api.mixpanel.com",
        "api2.amplitude.com",
        "bat.bing.com",
        "pixel.wp.com",
        "scorecardresearch.com",
    }
)


class HostScope(StrEnum):
    LOOPBACK = "loopback"
    PRIVATE = "private"
    PUBLIC = "public"
    BLOCKED = "blocked"


class NetworkPolicy(StrEnum):
    OPEN = "open"
    ALLOWED = "allowed"
    LOOPBACK_ONLY = "loopback"


@dataclass(frozen=True)
class Destination:
    url: str
    host: str
    scheme: str
    scope: HostScope


@dataclass(frozen=True)
class Guard:
    """What decides whether a request may go: the policy, and for the ALLOWED
    policy, whether this destination was turned on."""

    policy: NetworkPolicy = NetworkPolicy.OPEN
    #: This one destination was turned on by the person (an endpoint they added).
    endpoint_enabled: bool = False
    #: Hosts turned on in Settings, Privacy. A host also allows its subdomains.
    allowed_hosts: frozenset[str] = field(default_factory=frozenset)


#: Called with (host, reason) whenever a destination is refused, so the log
#: can show blocked requests. Set by core/netlog.py; kept as a hook so this
#: module imports nothing from the log.
DENIED_HOOKS: list[Callable[[str, str], None]] = []


def _normalise(host: str) -> str:
    return host.strip().lower().rstrip(".").removeprefix("[").removesuffix("]")


def _matches(host: str, names: frozenset[str]) -> bool:
    return any(host == name or host.endswith("." + name) for name in names)


def is_tracker(host: str) -> bool:
    return _matches(_normalise(host), TRACKER_HOSTS)


def classify_host(host: str) -> HostScope:
    """Classify a host by exact name or IP literal. Never by substring."""
    if not host:
        return HostScope.PUBLIC
    cleaned = _normalise(host)
    if cleaned in LOOPBACK_NAMES or cleaned.endswith(".localhost"):
        return HostScope.LOOPBACK
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        if _matches(cleaned, TRACKER_HOSTS):
            return HostScope.BLOCKED
        if cleaned.endswith(".local") or "." not in cleaned:
            return HostScope.PRIVATE
        return HostScope.PUBLIC
    # ::ffff:169.254.169.254 must classify as its IPv4 self.
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if any(ip in network for network in BLOCKED_NETWORKS):
        return HostScope.BLOCKED
    if ip.is_loopback or ip.is_unspecified:
        return HostScope.LOOPBACK
    if any(ip in network for network in PRIVATE_NETWORKS):
        return HostScope.PRIVATE
    return HostScope.PUBLIC


def _deny(host: str, reason: str) -> EgressDenied:
    for hook in list(DENIED_HOOKS):
        try:
            hook(host, reason)
        except Exception:  # noqa: BLE001  the log never decides anything
            pass
    return EgressDenied(reason)


def _enforce(host: str, scope: HostScope, guard: Guard) -> None:
    if scope is HostScope.BLOCKED:
        if is_tracker(host):
            raise _deny(host, f"Blocked '{host}'. It is a known tracker.")
        raise _deny(host, f"Blocked '{host}'. 169.254.0.0/16 holds cloud metadata services.")
    if guard.policy is NetworkPolicy.OPEN or scope is HostScope.LOOPBACK:
        return
    if guard.policy is NetworkPolicy.LOOPBACK_ONLY:
        raise _deny(host, f"Blocked '{host}'. Project Athena is set to this computer only.")
    # ALLOWED: your own network, and the internet hosts you turned on.
    if scope is HostScope.PRIVATE:
        return
    if guard.endpoint_enabled or _matches(_normalise(host), guard.allowed_hosts):
        return
    raise _deny(host, f"Blocked '{host}'. It is not on your list of allowed places.")


def assert_allowed(url: str, guard: Guard | None = None) -> Destination:
    """Raise unless `url` may be contacted."""
    guard = guard or Guard()
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError as exc:
        raise InvalidURL(f"Could not read the address: {exc}") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise InvalidURL(f"Refusing '{scheme or 'none'}'. Only http and https are allowed.")
    if not host:
        raise InvalidURL("The address has no host.")
    scope = classify_host(host)
    _enforce(host, scope, guard)
    return Destination(url=url, host=host, scheme=scheme, scope=scope)


#: Protocols other than HTTP that Project Athena speaks. Listed, so this cannot
#: become a general socket opener.
SERVICE_PORTS: dict[str, tuple[int, ...]] = {
    "imap": (143, 993),
    "smtp": (25, 465, 587),
    "caldav": (80, 443),
}


def assert_service_allowed(
    host: str, port: int, *, service: str, tls: bool, guard: Guard | None = None
) -> Destination:
    """Raise unless a non-HTTP connection (mail) may be opened.

    A public host must be reached over TLS under every policy: a mail password
    opens a whole identity and must never cross the internet in the clear.
    """
    guard = guard or Guard()
    cleaned = _normalise(host or "")
    if not cleaned:
        raise InvalidURL("No server address was given.")
    known = SERVICE_PORTS.get(service)
    if known is None:
        raise InvalidURL(f"Refusing a '{service}' connection. Unknown protocol.")
    if not 1 <= int(port) <= 65535:
        raise InvalidURL(f"'{port}' is not a port number.")
    scope = classify_host(cleaned)
    _enforce(cleaned, scope, guard)
    if scope is HostScope.PUBLIC and not tls:
        raise InvalidURL(
            f"Refusing to send your password to '{cleaned}' unencrypted. Turn on TLS."
        )
    return Destination(url=f"{service}://{cleaned}:{int(port)}", host=cleaned, scheme=service, scope=scope)


def build_url(base: str, path: str, guard: Guard | None = None, query: str = "") -> str:
    """Join `path` onto a typed `base` (`192.168.1.42:11434` works), then check it."""
    base = (base or "").strip()
    if not base:
        raise InvalidURL("The address is empty.")
    if "://" not in base:
        base = f"http://{base}"
    parts = urlsplit(base)
    root = parts.path.rstrip("/")
    suffix = path.strip("/")
    joined = f"{root}/{suffix}" if suffix else (root or "/")
    url = urlunsplit((parts.scheme, parts.netloc, joined, query, ""))
    assert_allowed(url, guard)
    return url


def scope_of(url: str) -> HostScope:
    """Classify an address without checking it."""
    candidate = url if "://" in (url or "") else f"http://{url}"
    try:
        return classify_host(urlsplit(candidate).hostname or "")
    except ValueError:
        return HostScope.PUBLIC


def policy_from(value: object) -> NetworkPolicy:
    for policy in NetworkPolicy:
        if value == policy.value:
            return policy
    return NetworkPolicy.OPEN


def _self_test() -> None:
    cases = {
        "127.0.0.1": HostScope.LOOPBACK,
        "localhost": HostScope.LOOPBACK,
        "::1": HostScope.LOOPBACK,
        "0.0.0.0": HostScope.LOOPBACK,
        "ollama.localhost": HostScope.LOOPBACK,
        "192.168.1.42": HostScope.PRIVATE,
        "10.0.0.5": HostScope.PRIVATE,
        "100.101.102.103": HostScope.PRIVATE,
        "nas.local": HostScope.PRIVATE,
        "nas": HostScope.PRIVATE,
        "api.example.com": HostScope.PUBLIC,
        "100.20.30.40": HostScope.PUBLIC,
        "192.168.1.1.evil.example": HostScope.PUBLIC,
        "localhost.evil.example": HostScope.PUBLIC,
        "169.254.169.254": HostScope.BLOCKED,
        "::ffff:169.254.169.254": HostScope.BLOCKED,
        "www.google-analytics.com": HostScope.BLOCKED,
    }
    for host, expected in cases.items():
        actual = classify_host(host)
        assert actual is expected, f"{host}: expected {expected}, got {actual}"
    assert_allowed("https://api.example.com/v1")
    allowed = Guard(NetworkPolicy.ALLOWED, allowed_hosts=frozenset({"example.com"}))
    assert_allowed("https://api.example.com/v1", allowed)
    for url, guard in (
        ("https://other.example.org/", allowed),
        ("http://192.168.1.42/", Guard(NetworkPolicy.LOOPBACK_ONLY)),
        ("http://169.254.169.254/", Guard()),
        ("https://www.google-analytics.com/collect", Guard()),
    ):
        try:
            assert_allowed(url, guard)
        except EgressDenied:
            continue
        raise AssertionError(f"not blocked: {url} under {guard.policy}")
    print("egress guard: all checks passed")


if __name__ == "__main__":
    _self_test()
