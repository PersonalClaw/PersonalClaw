"""Egress security layer (net/) — the decision plane's authoritative classifier +
URL evaluator, and the policy profiles.

Pure unit tests with a fake resolver (no real DNS). Ports the webhook guard's cases
and adds the gaps the plan calls out: IPv4-mapped-IPv6, ULA, IMDS link-local,
operator allow/deny, loopback-inversion, and the redirect-hop re-evaluation contract.
"""

from __future__ import annotations

import logging
import socket

import pytest

from personalclaw.net.guard import classify_host, evaluate, reaches_this_machine
from personalclaw.net.policy import (
    CONNECTOR,
    LOOPBACK_INTERNAL,
    STRICT,
    WEBHOOK,
    get_policy,
)

pytestmark = pytest.mark.quick


def _resolver(mapping):
    """Build a fake resolver: host → [ips], or raise gaierror for unknown hosts."""

    def _r(host):
        if host not in mapping:
            raise socket.gaierror(f"no such host {host}")
        return mapping[host]

    return _r


# ── classify_host: the authoritative range table ──────────────────────────────


@pytest.mark.parametrize(
    "ip,public,category",
    [
        ("8.8.8.8", True, "public"),
        ("1.1.1.1", True, "public"),
        ("127.0.0.1", False, "loopback"),
        ("::1", False, "loopback"),
        ("10.0.0.5", False, "private"),
        ("192.168.1.1", False, "private"),
        ("172.16.0.1", False, "private"),
        ("169.254.169.254", False, "link_local"),  # AWS IMDS
        ("fe80::1", False, "link_local"),
        ("fc00::1", False, "private"),  # ULA
        ("fd12:3456::1", False, "private"),  # ULA
        ("224.0.0.1", False, "multicast"),
        ("0.0.0.0", False, "unspecified"),
    ],
)
def test_classify_host_ranges(ip, public, category):
    v = classify_host(ip)
    assert v.public is public
    assert v.category == category


def test_classify_ipv4_mapped_ipv6_unwraps_to_private():
    # ::ffff:10.0.0.1 — a private v4 hidden in a v6 literal (the SSRF bypass the
    # older v4-only guards missed). Must be judged on the embedded v4 → private.
    v = classify_host("::ffff:10.0.0.1")
    assert v.public is False
    assert v.category == "private"


def test_classify_ipv4_mapped_public_stays_public():
    v = classify_host("::ffff:8.8.8.8")
    assert v.public is True


def test_classify_invalid_ip_fails_closed():
    assert classify_host("not-an-ip").public is False


# ── reaches_this_machine: is this model server local ──────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434",
        "http://LOCALHOST.:11434/api",
        "http://127.0.0.1:1234/v1",
        "http://127.8.9.10:8000",
        "http://[::1]:8000/v1",
        "http://[::ffff:127.0.0.1]:8000",
        # A connection to the unspecified address reaches this machine.
        "http://0.0.0.0:8000/v1",
        "http://[::]:8000/v1",
    ],
)
def test_a_url_on_this_machine_reaches_it(url):
    assert reaches_this_machine(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "http://gpu.example.test:11434",
        "http://localhost.example.test:8000/v1",
        "https://api.example.com/v1?via=127.0.0.1",
        "http://192.0.2.10:11434",
        "http://10.0.0.5:11434",
        "http://[2001:db8::1]:8000/v1",
        "http://[::ffff:10.0.0.1]:8000",
        # No scheme: the host cannot be read, so it is not known to be this machine.
        "localhost:11434",
        "http://[::1",
        "",
    ],
)
def test_a_url_anywhere_else_or_unreadable_does_not(url):
    assert reaches_this_machine(url) is False


# ── evaluate: URL → decision (STRICT) ──────────────────────────────────────────


def test_evaluate_allows_public_and_pins_ip():
    d = evaluate(
        "https://example.com/path", STRICT, resolver=_resolver({"example.com": ["93.184.216.34"]})
    )
    assert d.allow is True
    assert d.pinned_ips == ["93.184.216.34"]


def test_evaluate_blocks_loopback():
    d = evaluate("http://localhost:8080", STRICT, resolver=_resolver({"localhost": ["127.0.0.1"]}))
    assert d.allow is False
    assert "non-public" in d.reason


def test_evaluate_blocks_imds():
    d = evaluate(
        "http://metadata/latest", STRICT, resolver=_resolver({"metadata": ["169.254.169.254"]})
    )
    assert d.allow is False


def test_evaluate_blocks_if_ANY_record_is_private():
    # A host resolving to both a public and a private IP is blocked (DNS-rebind /
    # split-horizon defense — all A/AAAA must be public).
    d = evaluate("https://x.com", STRICT, resolver=_resolver({"x.com": ["8.8.8.8", "10.0.0.1"]}))
    assert d.allow is False


def test_evaluate_rejects_non_http_scheme():
    d = evaluate("ftp://example.com", STRICT, resolver=_resolver({"example.com": ["8.8.8.8"]}))
    assert d.allow is False
    assert "scheme" in d.reason


def test_evaluate_fails_closed_on_unresolvable():
    d = evaluate("https://nope.invalid", STRICT, resolver=_resolver({}))
    assert d.allow is False
    assert "resolvable" in d.reason


def test_evaluate_missing_host():
    assert evaluate("https://", STRICT, resolver=_resolver({})).allow is False


# ── operator allow / deny ──────────────────────────────────────────────────────


def test_deny_host_wins_even_if_public():
    pol = STRICT.with_overrides(deny_hosts=("evil.com",))
    d = evaluate("https://api.evil.com", pol, resolver=_resolver({"api.evil.com": ["8.8.8.8"]}))
    assert d.allow is False
    assert "deny list" in d.reason


def test_allow_host_permits_private_lan():
    # The homelab opt-in: an allow-listed internal host may resolve private.
    pol = WEBHOOK.with_overrides(allow_hosts=("nas.local",))
    d = evaluate(
        "http://nas.local:9000/hook", pol, resolver=_resolver({"nas.local": ["192.168.1.50"]})
    )
    assert d.allow is True
    assert d.pinned_ips == ["192.168.1.50"]


def test_allow_host_rebinding_to_imds_is_refused():
    # The limit of the homelab waiver: an allow-listed NAME that resolves (or
    # DNS-rebinds) to the link-local credential endpoint is refused. `deny_hosts`
    # cannot catch this — it matches the URL's hostname before resolution.
    pol = WEBHOOK.with_overrides(allow_hosts=("metadata.example",))
    d = evaluate(
        "http://metadata.example/latest",
        pol,
        resolver=_resolver({"metadata.example": ["169.254.169.254"]}),
    )
    assert d.allow is False
    assert "metadata" in d.reason


def test_allow_host_rebinding_to_alibaba_metadata_is_refused():
    # 100.100.100.200 (CGNAT 100.64/10) is NOT link-local, and its is_private/is_global
    # classification varies across Python versions — so the link-local rule alone can
    # never be relied on to catch it for an allow-listed host. The literal
    # metadata-IP set is what pins this refusal.
    pol = WEBHOOK.with_overrides(allow_hosts=("metadata.example",))
    d = evaluate(
        "http://metadata.example/meta",
        pol,
        resolver=_resolver({"metadata.example": ["100.100.100.200"]}),
    )
    assert d.allow is False
    assert "metadata" in d.reason


def test_allow_host_subdomain_match():
    pol = STRICT.with_overrides(allow_hosts=("example.com",))
    # bare-domain pattern covers subdomains
    d = evaluate(
        "http://internal.example.com",
        pol,
        resolver=_resolver({"internal.example.com": ["10.1.2.3"]}),
    )
    assert d.allow is True


def test_deny_does_not_match_suffix_lookalike():
    pol = STRICT.with_overrides(deny_hosts=("example.com",))
    d = evaluate("https://notexample.com", pol, resolver=_resolver({"notexample.com": ["8.8.8.8"]}))
    assert d.allow is True  # notexample.com is NOT a subdomain of example.com


# ── An unmatchable pattern is announced, not silently skipped (issue 2956) ─────


@pytest.mark.parametrize("inert", ["*", "*.example.com", "", "."])
def test_an_unmatchable_deny_pattern_is_logged_not_silently_ignored(inert, caplog):
    """The config write boundary refuses these now, but a hand-edited `config.json` bypasses it
    and reaches the guard as-is. There is one matching rule and no glob, so the entry blocks
    NOTHING — and before this it did so in total silence, which is the whole defect: a deny list
    that reads as armed and is not. It still does not match (inventing a glob here would mint a
    second spelling for a policy that already has one), but it now says so.
    """
    from personalclaw.net import guard as guard_mod

    guard_mod._UNMATCHABLE_SEEN.clear()
    pol = STRICT.with_overrides(deny_hosts=(inert,))
    with caplog.at_level(logging.WARNING, logger="personalclaw.net.guard"):
        d = evaluate(
            "https://api.example.com", pol, resolver=_resolver({"api.example.com": ["8.8.8.8"]})
        )
    assert d.allow is True, "no glob support — the entry genuinely matches nothing"
    said = [r.getMessage() for r in caplog.records]
    assert any(
        "can never match" in m for m in said
    ), f"the inert entry {inert!r} was skipped silently: {said}"
    assert any(repr(inert) in m for m in said), f"the warning must NAME the entry: {said}"


def test_the_unmatchable_warning_is_once_per_pattern_not_once_per_fetch(caplog):
    """`host_matches` runs on every egress. A per-request warning would be a log flood, which is
    its own way of being unreadable."""
    from personalclaw.net import guard as guard_mod

    guard_mod._UNMATCHABLE_SEEN.clear()
    pol = STRICT.with_overrides(deny_hosts=("*.example.com",))
    resolver = _resolver({"api.example.com": ["8.8.8.8"]})
    with caplog.at_level(logging.WARNING, logger="personalclaw.net.guard"):
        for _ in range(5):
            evaluate("https://api.example.com", pol, resolver=resolver)
    hits = [r for r in caplog.records if "can never match" in r.getMessage()]
    assert len(hits) == 1, f"expected one warning for five fetches, got {len(hits)}"


def test_a_real_pattern_is_not_warned_about(caplog):
    """Guards the two tests above from passing for the wrong reason — a warning on every pattern
    would satisfy them while telling the user nothing."""
    from personalclaw.net import guard as guard_mod

    guard_mod._UNMATCHABLE_SEEN.clear()
    pol = STRICT.with_overrides(deny_hosts=("example.com",))
    with caplog.at_level(logging.WARNING, logger="personalclaw.net.guard"):
        d = evaluate(
            "https://api.example.com", pol, resolver=_resolver({"api.example.com": ["8.8.8.8"]})
        )
    assert d.allow is False
    assert not [r for r in caplog.records if "can never match" in r.getMessage()]


# ── LOOPBACK_INTERNAL inversion ────────────────────────────────────────────────


def test_loopback_internal_allows_loopback():
    d = evaluate(
        "http://127.0.0.1:7777/mcp",
        LOOPBACK_INTERNAL,
        resolver=_resolver({"127.0.0.1": ["127.0.0.1"]}),
    )
    assert d.allow is True


def test_loopback_internal_denies_public():
    d = evaluate(
        "https://example.com", LOOPBACK_INTERNAL, resolver=_resolver({"example.com": ["8.8.8.8"]})
    )
    assert d.allow is False
    assert "LOOPBACK_INTERNAL" in d.reason


# ── policy profiles ────────────────────────────────────────────────────────────


def test_profiles_have_expected_postures():
    assert STRICT.allow_private is False and STRICT.pin_resolved_ip is True
    assert LOOPBACK_INTERNAL.loopback_only is True and LOOPBACK_INTERNAL.allow_private is True
    assert CONNECTOR.max_bytes >= STRICT.max_bytes  # connector allows larger docs
    assert get_policy("strict") is STRICT
    assert get_policy("unknown-name") is STRICT  # unknown → safe default
