"""A host is matched, resolved and pinned in the form a client dials.

A name written in Unicode (``bücher.example``) and its ASCII form (``xn--bcher-kva.example``)
are one host: aiohttp dials the ASCII form whichever way a URL spells it. The egress check now
reads every host, and every entry of the Allowed and Denied hosts, in that form, so an entry in
one spelling holds a URL in the other. Every client is handed that one form, so the name the
check resolves is the name dialled, and the connector dials only an address the check pinned
under the exact name it asks for: a name it holds none for is refused, never looked up again. A
name IDNA 2003 spells otherwise (``ß``) is held to the rules under both spellings. A name in
another script stays its own host.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from personalclaw.config.edit_spec import ConfigValueError, coerce_edit_value
from personalclaw.config.editable import _EDITABLE_CONFIG
from personalclaw.net import client as net_client
from personalclaw.net.guard import evaluate, host_matches
from personalclaw.net.policy import EgressPolicy

pytestmark = [pytest.mark.security, pytest.mark.quick]

UNICODE = "bücher.example"
ASCII = "xn--bcher-kva.example"
#: ``example.com`` with a Cyrillic ``а``: a different name, never folded into the Latin one.
LOOKALIKE = "exаmple.com"


def _public(_host: str) -> list[str]:
    return ["93.184.216.34"]


@pytest.mark.parametrize(("entry", "call"), [(ASCII, UNICODE), (UNICODE, ASCII)])
def test_a_denied_host_is_denied_in_either_spelling(entry, call):
    """🔴 Before: the entry and the URL were compared as written, and the URL was not denied."""
    decision = evaluate(f"https://{call}/x", EgressPolicy(deny_hosts=(entry,)), resolver=_public)
    assert not decision.allow and decision.category == "deny_list", decision.reason


@pytest.mark.parametrize(("entry", "call"), [(ASCII, UNICODE), (UNICODE, ASCII)])
def test_an_allowed_host_is_allowed_in_either_spelling(entry, call):
    """🔴 Before: an allow-only list refused the URL in the other spelling."""
    policy = EgressPolicy(allow_hosts=(entry,), allow_only=True)
    assert evaluate(f"https://{call}/x", policy, resolver=_public).allow


@pytest.mark.parametrize(("entry", "call"), [(ASCII, f"api.{UNICODE}"), (UNICODE, f"api.{ASCII}")])
def test_an_entry_covers_its_subdomains_in_either_spelling(entry, call):
    assert host_matches(call, (entry,))


def test_a_name_in_another_script_stays_its_own_host():
    """The control: normalising spellings folds no lookalike into the name it imitates."""
    assert not host_matches(LOOKALIKE, ("example.com",))
    allowed = EgressPolicy(allow_hosts=("example.com",), allow_only=True)
    assert not evaluate(f"https://{LOOKALIKE}/x", allowed, resolver=_public).allow
    denied = EgressPolicy(deny_hosts=(LOOKALIKE,))
    assert evaluate("https://example.com/x", denied, resolver=_public).allow


def test_the_check_resolves_the_name_a_client_dials():
    """🔴 Before: it resolved the Unicode name, through a codec that spells some names otherwise."""
    asked: list[str] = []
    evaluate(
        f"https://{UNICODE}/x", EgressPolicy(), resolver=lambda h: asked.append(h) or _public(h)
    )
    assert asked == [ASCII]


DEVIATION = "straße.example"


def test_a_name_idna_2003_spells_otherwise_is_reached_by_its_one_ascii_form():
    """Not refused: it is resolved and pinned as ``xn--strae-oqa``, the form every client is
    handed, and the form IDNA 2003 gives it (``strasse``) is held to the same rules."""
    asked: list[str] = []
    decision = evaluate(
        f"https://{DEVIATION}/x", EgressPolicy(), resolver=lambda h: asked.append(h) or _public(h)
    )
    assert decision.allow and decision.host == "xn--strae-oqa.example", decision.reason
    assert asked == ["xn--strae-oqa.example", "strasse.example"]


def test_a_name_whose_other_spelling_reaches_this_machine_is_refused():
    """🔴 Before: only one spelling was looked at, and a client that encodes the name on its
    own reached the other, on this machine."""
    addresses = {"xn--strae-oqa.example": ["93.184.216.34"], "strasse.example": ["127.0.0.1"]}
    decision = evaluate(f"https://{DEVIATION}/x", EgressPolicy(), resolver=addresses.__getitem__)
    assert not decision.allow and decision.address == "127.0.0.1", decision.reason


def test_a_host_with_no_ascii_form_is_refused_under_its_own_name():
    """Refused before any lookup, and named, so the audit row and what a run is told say which
    host it was (as every other refusal's do, under the same redaction)."""
    decision = evaluate("https://\u2603.example/x", EgressPolicy(), resolver=_public)
    assert not decision.allow and decision.category == "malformed"
    assert decision.host == "\u2603.example"


def test_urllib_is_handed_the_ascii_form():
    """``urllib`` encodes a Unicode host with IDNA 2003 on its own; it is given the form the
    check resolved instead, login and port kept."""
    from personalclaw.net.guard import dialled_url

    assert dialled_url(f"https://u:p@{DEVIATION}:8443/a?b") == (
        "https://u:p@xn--strae-oqa.example:8443/a?b"
    )
    assert dialled_url("https://plain.example/x") == "https://plain.example/x"


def test_urllib_sends_each_request_under_the_ascii_form(monkeypatch):
    """Every request ``open_url``'s opener sends, a redirect's included, is rewritten before the
    check and before ``urllib`` encodes it."""
    import urllib.request

    seen: list[str] = []
    monkeypatch.setattr(net_client, "check", lambda url, then: seen.append(url))
    request = urllib.request.Request(f"https://{DEVIATION}/x")
    net_client._AskTheGuardFirst("then").default_open(request)
    assert seen == ["https://xn--strae-oqa.example/x"] and request.host == "xn--strae-oqa.example"


@pytest.mark.parametrize("call", ["xn--strae-oqa.example", "strasse.example"])
def test_a_denied_name_two_clients_spell_two_ways_is_denied_in_both(call):
    assert host_matches(call, ("straße.example",), denies=True)


#: Each way a host may be written: (the first hop, the redirect's hop).
HOPS = {
    "ascii": ("plain.example", "other.example"),
    "unicode": (UNICODE, "zürich.example"),
    "deviation": (DEVIATION, "faß.example"),
    "mixed case": ("BÜCHER.Example", "ZÜRICH.example"),
    "trailing dot": (f"{UNICODE}.", "zürich.example."),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("hops", HOPS.values(), ids=HOPS)
async def test_the_address_checked_is_the_address_dialled_on_every_hop(monkeypatch, hops):
    """End to end, through a redirect: on each hop the connector asks for the name the check
    resolved, and dials the address the check returned for it. 🔴 Before: a Unicode hop's pin was
    kept under the Unicode name, the connector asked for the ASCII one, missed, and looked the
    name up again, unchecked."""
    checked: dict[str, list[str]] = {}
    dialled: list[tuple[str, list[str]]] = []
    real = net_client._pinned_resolver

    def _recording(host_to_ips):
        inner = real(host_to_ips)

        class _Recording(type(inner)):
            async def resolve(self, host, port=0, family=0):
                got = await inner.resolve(host, port, family)
                dialled.append((host.rstrip("."), [g["host"] for g in got]))
                return got

        return _Recording()

    def _guard_resolve(name: str) -> list[str]:
        checked[name] = ["127.0.0.1"]
        return checked[name]

    monkeypatch.setattr(net_client, "_pinned_resolver", _recording)
    first, second = hops
    app = web.Application()
    server = TestServer(app, host="127.0.0.1")

    async def _a(_request):
        raise web.HTTPFound(f"http://{second}:{server.port}/b")

    app.router.add_get("/a", _a)
    app.router.add_get("/b", lambda _r: web.Response(text="ok"))
    async with server:
        got = await net_client.fetch(
            f"http://{first}:{server.port}/a",
            policy=EgressPolicy(allow_private=True),
            resolver=_guard_resolve,
        )
    assert got.status == 200
    assert len(dialled) == 2, dialled
    for name, ips in dialled:
        assert ips == checked[name], (name, checked)


@pytest.mark.asyncio
async def test_a_name_with_no_checked_address_is_never_looked_up(monkeypatch):
    """The fallback is gone: the connector asking for any name but the one pinned is refused,
    before any lookup, whatever that lookup would answer."""
    from aiohttp.resolver import ThreadedResolver

    async def _would_answer(self, host, port=0, family=0):
        return [{"hostname": host, "host": "10.0.0.9", "port": port, "family": 2, "proto": 0}]

    monkeypatch.setattr(ThreadedResolver, "resolve", _would_answer)
    pinned = net_client._pinned_resolver({ASCII: ["93.184.216.34"]})
    with pytest.raises(OSError, match="not dialled"):
        await pinned.resolve(UNICODE, 443)
    with pytest.raises(OSError, match="not dialled"):
        await pinned.resolve(ASCII, 443, family=10)  # AF_INET6: no pinned address of that family


def _recording_pins(monkeypatch) -> list[tuple[str, list[str]]]:
    """Each name the connector asks its pinned resolver for, with the addresses it is given."""
    dialled: list[tuple[str, list[str]]] = []
    real = net_client._pinned_resolver

    def _recording(host_to_ips):
        inner = real(host_to_ips)

        class _Recording(type(inner)):
            async def resolve(self, host, port=0, family=0):
                got = await inner.resolve(host, port, family)
                dialled.append((host.rstrip("."), [g["host"] for g in got]))
                return got

        return _Recording()

    monkeypatch.setattr(net_client, "_pinned_resolver", _recording)
    return dialled


@pytest.fixture
def searched():
    """A session that a web search gave links to; forgotten after the test."""
    from personalclaw.web.fetch import clear_session

    yield "dashboard:searched"
    clear_session("dashboard:searched")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["unicode", "ascii page redirecting to a unicode host"])
async def test_web_fetch_of_a_searched_link_dials_the_address_it_checked(
    monkeypatch, searched, path
):
    """The path that asks nobody: web_fetch opens a link a web search returned. On each hop the
    address the egress check validated is the one dialled. 🔴 Before: a Unicode hop was looked up
    again at connect, past the check."""
    from personalclaw.web.fetch import record_seen_urls, web_fetch

    checked: dict[str, list[str]] = {}

    def _guard_resolve(name: str) -> list[str]:
        checked[name] = ["127.0.0.1"]
        return checked[name]

    monkeypatch.setattr("personalclaw.net.guard._resolve", _guard_resolve)
    dialled = _recording_pins(monkeypatch)
    app = web.Application()
    server = TestServer(app, host="127.0.0.1")

    async def _a(_request):
        raise web.HTTPFound(f"http://{DEVIATION}:{server.port}/b")

    app.router.add_get("/a", _a)
    app.router.add_get("/b", lambda _r: web.Response(text="found it"))
    async with server:
        first = (
            f"http://{DEVIATION}:{server.port}/b"
            if path == "unicode"
            else f"http://plain.example:{server.port}/a"
        )
        record_seen_urls(searched, [first])
        got = await web_fetch(first, session_key=searched, policy=EgressPolicy(allow_private=True))
    assert got.ok, got.error
    assert dialled and all(ips == checked[name] for name, ips in dialled), (dialled, checked)
    assert ("xn--strae-oqa.example", ["127.0.0.1"]) in dialled


@pytest.mark.asyncio
async def test_web_fetch_refuses_a_searched_name_whose_other_spelling_reaches_this_machine(
    monkeypatch, searched
):
    """The same link whose IDNA 2003 spelling resolves here: refused, and nothing is dialled."""
    from personalclaw.web.fetch import record_seen_urls, web_fetch

    addresses = {"xn--strae-oqa.example": ["93.184.216.34"], "strasse.example": ["127.0.0.1"]}
    monkeypatch.setattr("personalclaw.net.guard._resolve", addresses.__getitem__)
    dialled = _recording_pins(monkeypatch)
    link = f"https://{DEVIATION}/"
    record_seen_urls(searched, [link])
    got = await web_fetch(link, session_key=searched)
    assert not got.ok and "127.0.0.1" in got.error, got.error
    assert dialled == []


ALLOW_ENTRIES = ["straße.example", "xn--strae-oqa.example"]


@pytest.mark.parametrize("entry", ALLOW_ENTRIES)
def test_an_allowed_name_never_allows_the_domain_idna_2003_spells_it_as(entry):
    """``strasse.example`` is another domain: an Allowed ``straße`` entry, kept from before or
    written by hand, is not a way to it, on an allow-only list, past the private floor, or past
    the shell's ask."""
    from personalclaw import run_bounds

    assert not host_matches("strasse.example", (entry,))
    listed = EgressPolicy(allow_hosts=(entry,), allow_only=True)
    assert not evaluate("https://strasse.example/x", listed, resolver=_public).allow
    private = EgressPolicy(allow_hosts=(entry,))
    refused = evaluate("https://strasse.example/x", private, resolver=lambda _h: ["10.0.0.5"])
    assert not refused.allow and refused.category == "private", refused.reason
    assert run_bounds.unlisted(["strasse.example"], private) == ("strasse.example",)


@pytest.mark.parametrize("entry", ALLOW_ENTRIES)
@pytest.mark.parametrize("call", ["straße.example", "xn--strae-oqa.example", "strasse.example"])
def test_a_denied_name_is_denied_in_all_three_spellings(entry, call):
    decision = evaluate(f"https://{call}/x", EgressPolicy(deny_hosts=(entry,)), resolver=_public)
    assert not decision.allow and decision.category == "deny_list", (entry, call)


@pytest.mark.parametrize("call", ["ｅｘａｍｐｌｅ.com", "example。com", "EXAMPLE.com."])
def test_a_denied_host_written_in_wide_letters_or_another_full_stop_is_denied(call):
    """🔴 Before: fullwidth letters and the ideographic full stop passed a Denied
    ``example.com``, and the client dialled example.com."""
    decision = evaluate(
        f"https://{call}/x", EgressPolicy(deny_hosts=("example.com",)), resolver=_public
    )
    assert not decision.allow and decision.category == "deny_list", call


def test_the_host_lists_are_read_from_the_config_in_their_ascii_form(tmp_path, monkeypatch):
    """A list written before this, or by hand, is read as the writer now stores it."""
    import json

    from personalclaw.config.loader import AppConfig

    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    egress = {"allow_hosts": [UNICODE, "straße.example"], "deny_hosts": [f"API.{UNICODE}"]}
    (tmp_path / "config.json").write_text(
        json.dumps({"security": {"egress": egress}}), encoding="utf-8"
    )
    loaded = AppConfig.load().security.egress
    assert loaded.allow_hosts == [ASCII, "xn--strae-oqa.example"]
    assert loaded.deny_hosts == [f"api.{ASCII}"]


def test_the_settings_keep_a_host_in_its_ascii_form():
    """An entry written in Unicode is kept as the name a client dials; one with no ASCII form is
    refused at the write, not stored to match nothing."""
    spec = _EDITABLE_CONFIG["security.egress"]
    value = {"allow_hosts": [UNICODE], "deny_hosts": [f"API.{UNICODE}."]}
    stored = coerce_edit_value("security.egress", value, spec)
    assert stored["allow_hosts"] == [ASCII] and stored["deny_hosts"] == [f"api.{ASCII}"]
    assert coerce_edit_value("security.egress", {"allow_hosts": [DEVIATION]}, spec)[
        "allow_hosts"
    ] == ["xn--strae-oqa.example"]
    with pytest.raises(ConfigValueError, match="no ASCII form"):
        coerce_edit_value("security.egress", {"allow_hosts": ["\u2603.example"]}, spec)
