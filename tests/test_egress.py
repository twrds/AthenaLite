"""The network guard: host classification and the three policies."""

from __future__ import annotations

import pytest

from core import egress
from core.egress import Guard, HostScope, NetworkPolicy, assert_allowed, assert_service_allowed, build_url, classify_host
from core.exceptions import EgressDenied, InvalidURL

ALLOWED = Guard(NetworkPolicy.ALLOWED, allowed_hosts=frozenset({"example.com"}))


@pytest.mark.parametrize(
    ("host", "scope"),
    [
        ("127.0.0.1", HostScope.LOOPBACK),
        ("localhost", HostScope.LOOPBACK),
        ("LOCALHOST.", HostScope.LOOPBACK),
        ("::1", HostScope.LOOPBACK),
        ("[::1]", HostScope.LOOPBACK),
        ("0.0.0.0", HostScope.LOOPBACK),
        ("host.docker.internal", HostScope.LOOPBACK),
        ("ollama.localhost", HostScope.LOOPBACK),
        ("192.168.1.42", HostScope.PRIVATE),
        ("10.0.0.5", HostScope.PRIVATE),
        ("172.16.9.9", HostScope.PRIVATE),
        ("100.101.102.103", HostScope.PRIVATE),
        ("fd00::1", HostScope.PRIVATE),
        ("nas.local", HostScope.PRIVATE),
        ("nas", HostScope.PRIVATE),
        ("api.example.com", HostScope.PUBLIC),
        ("100.20.30.40", HostScope.PUBLIC),
        ("8.8.8.8", HostScope.PUBLIC),
        ("192.168.1.1.evil.example", HostScope.PUBLIC),
        ("127.0.0.1.evil.example", HostScope.PUBLIC),
        ("localhost.evil.example", HostScope.PUBLIC),
        ("169.254.169.254", HostScope.BLOCKED),
        ("::ffff:169.254.169.254", HostScope.BLOCKED),
        ("google-analytics.com", HostScope.BLOCKED),
        ("www.google-analytics.com", HostScope.BLOCKED),
        ("notgoogle-analytics.com", HostScope.PUBLIC),
        ("", HostScope.PUBLIC),
    ],
)
def test_classify(host: str, scope: HostScope) -> None:
    assert classify_host(host) is scope


def test_open_policy_allows_everything_but_metadata_and_trackers() -> None:
    for url in ("http://127.0.0.1:11434/", "http://192.168.1.42/", "https://api.example.com/v1", "http://8.8.8.8/"):
        assert_allowed(url)
    for url in ("http://169.254.169.254/latest/", "http://[::ffff:169.254.169.254]/", "https://www.googletagmanager.com/gtm.js"):
        with pytest.raises(EgressDenied):
            assert_allowed(url)


def test_allowed_policy() -> None:
    assert_allowed("https://example.com/", ALLOWED)
    assert_allowed("https://api.example.com/v1", ALLOWED)
    assert_allowed("http://192.168.1.42:11434/", ALLOWED)
    assert_allowed("http://127.0.0.1:1234/", ALLOWED)
    with pytest.raises(EgressDenied):
        assert_allowed("https://example.org/", ALLOWED)
    with pytest.raises(EgressDenied):
        assert_allowed("https://badexample.com/", ALLOWED)
    turned_on = Guard(NetworkPolicy.ALLOWED, endpoint_enabled=True)
    assert_allowed("https://example.org/", turned_on)


def test_loopback_only() -> None:
    guard = Guard(NetworkPolicy.LOOPBACK_ONLY, endpoint_enabled=True, allowed_hosts=frozenset({"example.com"}))
    assert_allowed("http://localhost:7300/", guard)
    for url in ("http://192.168.1.42/", "https://example.com/"):
        with pytest.raises(EgressDenied):
            assert_allowed(url, guard)


def test_schemes_and_hosts_refused() -> None:
    for url in ("file:///etc/passwd", "gopher://x/", "ftp://x/", "javascript:alert(1)"):
        with pytest.raises(InvalidURL):
            assert_allowed(url)
    with pytest.raises(InvalidURL):
        assert_allowed("http:///nohost")


def test_denied_hook_is_told() -> None:
    seen: list[tuple[str, str]] = []
    egress.DENIED_HOOKS.append(lambda host, reason: seen.append((host, reason)))
    try:
        with pytest.raises(EgressDenied):
            assert_allowed("https://doubleclick.net/x")
    finally:
        egress.DENIED_HOOKS.pop()
    assert seen and seen[0][0] == "doubleclick.net" and "tracker" in seen[0][1]


def test_a_failing_hook_never_changes_the_decision() -> None:
    def broken(host: str, reason: str) -> None:
        raise RuntimeError("log is down")

    egress.DENIED_HOOKS.append(broken)
    try:
        with pytest.raises(EgressDenied):
            assert_allowed("http://169.254.169.254/")
    finally:
        egress.DENIED_HOOKS.pop()


def test_services() -> None:
    assert_service_allowed("imap.example.com", 993, service="imap", tls=True)
    assert_service_allowed("192.168.1.5", 143, service="imap", tls=False)
    assert_service_allowed("caldav.example.com", 443, service="caldav", tls=True)
    with pytest.raises(InvalidURL):
        assert_service_allowed("imap.example.com", 143, service="imap", tls=False)
    with pytest.raises(InvalidURL):
        assert_service_allowed("imap.example.com", 993, service="gopher", tls=True)
    with pytest.raises(InvalidURL):
        assert_service_allowed("imap.example.com", 70000, service="imap", tls=True)
    with pytest.raises(EgressDenied):
        assert_service_allowed("169.254.169.254", 993, service="imap", tls=True)


def test_build_url() -> None:
    assert build_url("192.168.1.42:11434", "api/tags") == "http://192.168.1.42:11434/api/tags"
    assert build_url("http://127.0.0.1:11434/", "/api/chat") == "http://127.0.0.1:11434/api/chat"
    assert build_url("http://127.0.0.1:1234/v1", "models") == "http://127.0.0.1:1234/v1/models"
    with pytest.raises(InvalidURL):
        build_url("", "x")
    with pytest.raises(EgressDenied):
        build_url("http://169.254.169.254", "x")


def test_policy_from() -> None:
    assert egress.policy_from("allowed") is NetworkPolicy.ALLOWED
    assert egress.policy_from("loopback") is NetworkPolicy.LOOPBACK_ONLY
    assert egress.policy_from("nonsense") is NetworkPolicy.OPEN


def test_self_test_runs() -> None:
    egress._self_test()
