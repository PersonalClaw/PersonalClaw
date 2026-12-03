"""One readiness vocabulary: every state has its words, tone and action, and every action its words.

``personalclaw.readiness`` answers "can this be used now, and if not, what does the owner do, and
where?" for every MCP server, app, channel, provider and model, in fifteen states and twelve action
kinds (shared contracts §7.2). This rail holds the vocabulary closed in both directions:

- every state has words, a tone and a default action, and every table entry names a state;
- every action kind has a label (``none`` and ``wait_until`` have none), an agent sentence and a
  place, and every action kind is some state's default, so an unused action is a red;
- every place ``where_for`` can build has its words, and every place in words is one it builds;
- every producer row maps what it measured to exactly one state, and the rows reach every state;
- every registered producer passes its reasons through the display mask.

Each check is a function proven red on a planted copy, so a check that stops matching cannot pass
in silence. Each producer's own issue adds its rows beside the fixture producer's.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import pytest
from readiness_rows import (
    FIXTURE_ROWS,
    Board,
    display_mask,
    fact_for,
    fresh_module,
    readiness,
    register_every_kind,
)

pytestmark = pytest.mark.quick


#: The fifteen states and twelve action kinds, as the shared contracts fix them (§7.2, §7.3).
CONTRACT_STATES = (
    "ready",
    "checking",
    "switched_off",
    "waiting_for_allow",
    "needs_setup",
    "needs_sign_in",
    "needs_access",
    "needs_prerequisite",
    "not_installed",
    "exhausted",
    "failed",
    "stopped",
    "unavailable",
    "withdrawn",
    "unknown",
)
CONTRACT_ACTIONS = (
    "none",
    "check_again",
    "switch_on",
    "allow",
    "open_settings",
    "sign_in",
    "allow_access",
    "install",
    "wait_until",
    "retry",
    "open_details",
    "uninstall",
)

#: Each state's words, tone and default action, as the design's table writes them (§3.4).
CONTRACT_WORDS = {
    "ready": ("Ready", "ok", "none"),
    "checking": ("Checking", "neutral", "none"),
    "switched_off": ("Switched off", "neutral", "switch_on"),
    "waiting_for_allow": ("Waiting for your Allow", "warn", "allow"),
    "needs_setup": ("Needs setup", "warn", "open_settings"),
    "needs_sign_in": ("Needs you to sign in", "warn", "sign_in"),
    "needs_access": ("Needs more access", "warn", "allow_access"),
    "needs_prerequisite": ("Needs something installed", "warn", "open_details"),
    "not_installed": ("Not installed", "neutral", "install"),
    "exhausted": ("Limit reached", "warn", "wait_until"),
    "failed": ("Failed", "danger", "retry"),
    "stopped": ("Stopped after repeated failures", "danger", "retry"),
    "unavailable": ("Can't run on this computer", "warn", "open_details"),
    "withdrawn": ("Withdrawn by its source", "danger", "uninstall"),
    "unknown": ("Couldn't check", "warn", "check_again"),
}

#: The action kinds with no button of their own: checking shows progress, a limit shows its time.
NO_LABEL = {"none", "wait_until"}

#: Every place a readiness action can send the owner, and its name in words.
CONTRACT_PLACES = {
    "#/tools": "the Tools page",
    "#/apps": "the app's panel in Apps",
    "#/settings/providers": "Settings → Models & Providers → Providers",
    "#/settings/models": "Settings → Models & Providers → Models",
    "#/settings/usage": "Settings → Usage",
    "#/settings/security": "Settings → Security",
}


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A registry, a frame sender and a memory of this test's own."""
    yield from fresh_module(monkeypatch)


def vocabulary_problems(
    states: tuple[str, ...],
    words: Mapping[str, Any],
    defaults: Mapping[str, str],
    actions: tuple[str, ...],
    labels: Mapping[str, str],
    sentences: Mapping[str, str],
    tones: tuple[str, ...],
) -> list[str]:
    """What is missing or extra between the states, actions and their tables, both ways."""
    problems = []
    for table, name in ((words, "STATE_WORDS"), (defaults, "DEFAULT_ACTION")):
        problems += [f"{name} has no row for {s}" for s in states if s not in table]
        problems += [f"{name} names {s}, which is no state" for s in table if s not in states]
    for state in states:
        entry = words.get(state)
        if entry is not None and (not entry.words or entry.tone not in tones):
            problems.append(f"{state}'s words {entry!r} are empty or of no known tone")
        if state in defaults and defaults[state] not in actions:
            problems.append(f"{state}'s default action {defaults[state]!r} is no action kind")
    used = set(defaults.values())
    problems += [f"no state's default action is {a}" for a in actions if a not in used]
    for table, name in ((labels, "ACTION_LABELS"), (sentences, "AGENT_SENTENCES")):
        problems += [f"{name} has no row for {a}" for a in actions if a not in table]
        problems += [f"{name} names {a}, which is no action" for a in table if a not in actions]
    for action in actions:
        if action in labels and bool(labels[action]) == (action in NO_LABEL):
            problems.append(f"{action}'s label {labels[action]!r} is wrong for its kind")
        if action in sentences and "{label}" not in sentences[action]:
            problems.append(f"{action}'s agent sentence does not name the subject")
    return problems


def _vocabulary(rd: Any, **planted: Any) -> list[str]:
    tables = {
        "states": rd.STATES,
        "words": rd.STATE_WORDS,
        "defaults": rd.DEFAULT_ACTION,
        "actions": rd.ACTION_KINDS,
        "labels": rd.ACTION_LABELS,
        "sentences": rd.AGENT_SENTENCES,
        "tones": rd.TONES,
    }
    return vocabulary_problems(**{**tables, **planted})


def test_the_vocabulary_is_the_contracts_fifteen_states_and_twelve_actions():
    rd = readiness()
    assert rd.STATES == CONTRACT_STATES
    assert rd.ACTION_KINDS == CONTRACT_ACTIONS
    assert rd.TONES == ("ok", "neutral", "warn", "danger")
    shown = {s: (w.words, w.tone, rd.DEFAULT_ACTION[s]) for s, w in rd.STATE_WORDS.items()}
    assert shown == CONTRACT_WORDS


def test_every_state_has_words_a_tone_and_an_action_and_every_action_its_words():
    rd = readiness()
    assert _vocabulary(rd) == []
    assert rd.ACTION_LABELS == {
        "none": "",
        "check_again": "Check again",
        "switch_on": "Switch on",
        "allow": "Allow",
        "open_settings": "Open settings",
        "sign_in": "Sign in",
        "allow_access": "Allow access",
        "install": "Install",
        "wait_until": "",
        "retry": "Retry",
        "open_details": "See details",
        "uninstall": "Uninstall",
    }


def test_the_vocabulary_check_is_red_on_a_planted_copy():
    rd = readiness()
    no_words = {s: w for s, w in rd.STATE_WORDS.items() if s != "exhausted"}
    assert _vocabulary(rd, words=no_words) == ["STATE_WORDS has no row for exhausted"]
    extra = {**rd.STATE_WORDS, "degraded": rd.STATE_WORDS["failed"]}
    assert _vocabulary(rd, words=extra) == ["STATE_WORDS names degraded, which is no state"]
    unused = {**rd.DEFAULT_ACTION, "withdrawn": "open_details"}
    assert _vocabulary(rd, defaults=unused) == ["no state's default action is uninstall"]
    no_sentence = {a: t for a, t in rd.AGENT_SENTENCES.items() if a != "retry"}
    assert _vocabulary(rd, sentences=no_sentence) == ["AGENT_SENTENCES has no row for retry"]
    labelled = {**rd.ACTION_LABELS, "wait_until": "Wait"}
    assert _vocabulary(rd, labels=labelled) == ["wait_until's label 'Wait' is wrong for its kind"]


def test_every_action_reads_to_an_agent_as_its_sentence_naming_the_place():
    rd = readiness()
    tools = rd.where_for("mcp", "notes", "sign_in")
    cases = {
        "none": "notes is still being checked; try again in a minute or go on without it.",
        "check_again": "Ask the owner to check notes again (the Tools page).",
        "switch_on": "Ask the owner to switch notes on (the Tools page).",
        "allow": "Ask the owner to allow notes (the Tools page); it does not run until they do.",
        "open_settings": "Ask the owner to finish setting notes up (the Tools page).",
        "sign_in": (
            "Ask the owner to sign in to notes (the Tools page). "
            "Do not try again until they say they have."
        ),
        "allow_access": "Ask the owner to give notes the access it needs (the Tools page).",
        "install": "Ask the owner to install what notes needs (the Tools page).",
        "wait_until": (
            "notes can be used again from 2026-12-01T08:00:00+00:00; wait, or use another."
        ),
        "retry": "Ask the owner to retry notes (the Tools page), or go on without it.",
        "open_details": (
            "Tell the owner notes cannot be used now; the details are on the Tools page."
        ),
        "uninstall": "notes was withdrawn by its source; do not use it.",
    }
    assert set(cases) == set(rd.ACTION_KINDS)
    for kind, sentence in cases.items():
        until = "2026-12-01T08:00:00+00:00" if kind == "wait_until" else ""
        action = rd.Action(kind=kind, label=rd.ACTION_LABELS[kind], where=tools, until=until)
        assert rd.action_sentence(action, "notes") == sentence, kind


def places_problems(rd: Any, places: Mapping[str, str]) -> list[str]:
    """Places ``where_for`` builds with no words, and places in words it never builds."""
    built = set()
    for kind in rd.PLACE_KINDS:
        for action in rd.ACTION_KINDS:
            where = rd.where_for(kind, "name", action)
            if action == "none":
                if where:
                    built.add("none")
                continue
            built.add(next((p for p in places if where == p or where.startswith(p + "/")), where))
    problems = [f"{p} has no words" for p in sorted(built - set(places))]
    return problems + [f"no action is taken on {p}" for p in sorted(set(places) - built)]


def test_every_place_an_action_names_has_its_words_and_every_word_a_place():
    rd = readiness()
    assert rd.PLACES == CONTRACT_PLACES
    assert places_problems(rd, rd.PLACES) == []
    assert places_problems(rd, {**rd.PLACES, "#/settings/devices": "Settings → Devices"}) == [
        "no action is taken on #/settings/devices"
    ]
    missing = {p: w for p, w in rd.PLACES.items() if p != "#/settings/usage"}
    assert places_problems(rd, missing) == ["#/settings/usage has no words"]


def test_each_subject_kind_sends_its_actions_to_its_own_place():
    rd = readiness()
    assert rd.where_for("mcp", "notes", "retry") == "#/tools/mcp/notes"
    assert rd.where_for("mcp", "notes", "open_settings") == "#/tools/mcp/notes/edit"
    assert rd.where_for("mcp", "notes", "sign_in") == "#/tools/mcp/notes/sign-in"
    assert rd.where_for("mcp", "mail:inbox", "retry") == "#/tools/mcp/mail:inbox"
    assert rd.where_for("mcp", "a b/c", "retry") == "#/tools/mcp/a%20b%2Fc"
    assert rd.where_for("app", "mail", "switch_on") == "#/apps/mail"
    assert rd.where_for("channel", "mail", "sign_in") == "#/apps/mail"
    assert rd.where_for("provider", "bedrock", "open_settings") == "#/settings/providers/bedrock"
    assert rd.where_for("model", "bedrock:large", "open_details") == "#/settings/models"
    assert rd.where_for("usage", "", "wait_until") == "#/settings/usage"
    assert rd.where_for("security", "", "open_settings") == "#/settings/security"
    assert rd.where_for("mcp", "notes", "none") == ""
    with pytest.raises(ValueError):
        rd.where_for("skill", "notes", "retry")


def rows_problems(rows: tuple[tuple[str, str], ...], states: tuple[str, ...]) -> list[str]:
    """Producer rows naming no state, a measurement named twice, and states no row reaches."""
    problems = [
        f"{seen!r} maps to {state!r}, which is no state"
        for seen, state in rows
        if state not in states
    ]
    seen = [s for s, _state in rows]
    problems += [
        f"{s!r} maps to more than one state" for s in sorted({s for s in seen if seen.count(s) > 1})
    ]
    reached = {state for _seen, state in rows}
    return problems + [f"no producer row answers {s}" for s in states if s not in reached]


def test_every_producer_row_maps_to_one_state_and_the_rows_reach_every_state():
    rd = readiness()
    assert rows_problems(FIXTURE_ROWS, rd.STATES) == []
    board = Board()
    register_every_kind(board)
    for status, state in FIXTURE_ROWS:
        board.facts[status] = (status, [fact_for(status)])
        answer = rd.capability_readiness(f"app:{status}")
        assert answer.state == state, status
        assert answer.action.kind == rd.DEFAULT_ACTION[state], status


def test_the_rows_check_is_red_on_a_planted_copy():
    rd = readiness()
    without_stopped = tuple(r for r in FIXTURE_ROWS if r[1] != "stopped")
    assert rows_problems(without_stopped, rd.STATES) == ["no producer row answers stopped"]
    degraded = (*FIXTURE_ROWS, ("slow", "degraded"))
    assert rows_problems(degraded, rd.STATES) == ["'slow' maps to 'degraded', which is no state"]
    twice = (*FIXTURE_ROWS, ("signed out", "needs_access"))
    assert rows_problems(twice, rd.STATES) == ["'signed out' maps to more than one state"]


def test_a_fact_names_only_a_state_an_action_and_a_place_of_the_vocabulary():
    rd = readiness()
    with pytest.raises(ValueError, match="degraded"):
        rd.Fact(state="degraded")
    with pytest.raises(ValueError, match="reinstall"):
        rd.Fact(state="failed", action="reinstall")
    with pytest.raises(ValueError, match="#/settings/devices"):
        rd.Fact(state="needs_setup", where="#/settings/devices")
    assert rd.Fact(state="needs_setup", where="#/settings/security").where == "#/settings/security"


def mask_problems(registry: Mapping[str, tuple[Any, Any]], mask: Any) -> list[str]:
    """Registered kinds whose producer's reasons pass something other than *mask*."""
    return [
        f"{kind}'s reasons do not pass the display mask"
        for kind, (_p, m) in registry.items()
        if m is not mask
    ]


def test_every_producer_passes_its_reasons_through_the_display_mask():
    rd = readiness()
    register_every_kind(Board())
    assert set(rd._PRODUCERS) == set(rd.SUBJECT_KINDS)
    assert mask_problems(rd._PRODUCERS, display_mask()) == []
    planted = {**rd._PRODUCERS, "model": (Board().producer, lambda text: text)}
    assert mask_problems(planted, display_mask()) == [
        "model's reasons do not pass the display mask"
    ]


def test_a_kind_is_registered_once_and_only_a_subject_kind():
    rd = readiness()
    board = Board()
    rd.register_producer("mcp", board.producer, mask=display_mask())
    rd.register_producer("mcp", board.producer, mask=display_mask())  # the same one, again: kept
    with pytest.raises(ValueError, match="already"):
        rd.register_producer("mcp", Board().producer, mask=display_mask())
    with pytest.raises(ValueError, match="skill"):
        rd.register_producer("skill", board.producer, mask=display_mask())
