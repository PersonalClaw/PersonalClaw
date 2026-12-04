"""Every security control falls back, on a home that never set it, to the value it declares.

The owner's Approval mode had never been set, and Settings showed "Ask each time", the narrowest
value it can hold: a home that never chose is held to its safe default. So every
``SecurityControl`` declares that value beside itself (``first_run``), and, when it is not the
narrowest value the control can hold, why (``first_run_because``): a tighter one locks the owner
out, breaks ordinary work, or cannot be written. This walks every control, a new one included, and
fails when one declares no first-run value, when a home that never set it reads anything else (the
loaded config the gateway runs on, the config API Settings reads, an automation step's reading, an
agent that never set the field, a run whose overlay never set the knob), or when a value that is
not the narrowest says nothing of why, or one that is says something.

A few defaults are a new install's only (``durability.install_origin``): an existing install,
upgraded, keeps what it ran under. Such a control declares what an existing home reads apart
(``upgrade_reads``, with why), and the walk reads both kinds of home: a new one, decided and seeded
as its first start does it, reads ``first_run``; an existing one that never set the control reads
``upgrade_value``.

The web reads the same controls, and where the config API's payload lacks one it shows a fallback
written beside the read (``cfg.scan_mode ?? 'redact'``). That fallback is a first-run value too, so
every ``??`` fallback on a control's name in ``web/src`` is listed here, and a listed one shows the
value the control declares: Settings never shows a value the backend does not hold.

``tests/rails/test_every_security_control_is_walked_for_its_first_run_value_tree.py`` holds the
walk to every module that declares a control.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter
from typing import Any

import pytest
import source_index

from personalclaw import automation_posture
from personalclaw.config import editable
from personalclaw.config.edit_spec import AS_FIRST_RUN, UNDECLARED, SecurityControl, Sized
from personalclaw.dashboard.handlers import agents
from personalclaw.durability import install_origin
from personalclaw.workflows import supervisor_policy

pytestmark = [pytest.mark.security, pytest.mark.deep]

CONFIG = "config"
STEP = "automation step"
AGENT = "agent profile"
AGENT_FILE = "agent runtime file"
RUN = "run override"
PROBE_AGENT = "first-run-probe"


def _controls() -> list[tuple[str, str, dict, SecurityControl]]:
    """Every security control, where it is declared: the editable config's fields, an
    automation step's posture keys, an agent's fields in its profile and in the agent CLI's
    runtime file, and a run's policy overlay."""
    tables = (
        (CONFIG, editable._EDITABLE_CONFIG),
        (STEP, automation_posture.POSTURE_SPECS),
        (AGENT, agents._AGENT_FIELD_SPECS),
        (AGENT_FILE, agents._AGENT_DETAIL_PATCH_SPECS),
    )
    found = [
        (where, key, spec, spec["security"])
        for where, table in tables
        for key, spec in table.items()
        if isinstance(spec.get("security"), SecurityControl)
    ]
    found += [
        (RUN, key, {"type": "int"}, control)
        for key, control in supervisor_policy.POLICY_OVERRIDE_SECURITY.items()
        if isinstance(control, SecurityControl)
    ]
    return found


CONTROLS = _controls()
IDS = [f"{where}:{key}" for where, key, _spec, _control in CONTROLS]


def _plain(value: Any) -> Any:
    """A value as the config API sends it: a nested config (the egress posture) as its fields."""
    return dataclasses.asdict(value) if dataclasses.is_dataclass(value) else value


def _at(tree: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        tree = tree[part] if isinstance(tree, dict) else getattr(tree, part)
    return tree


@pytest.fixture
def never_set(tmp_path, monkeypatch):
    """A home whose config file sets nothing: what a first run reads."""
    from personalclaw.config.loader import AppConfig, config_dir

    home = config_dir()
    # One agent, set to nothing: what an agent that never set a field holds.
    (home / "config.json").write_text(json.dumps({"agents": {PROBE_AGENT: {}}}), encoding="utf-8")
    loaded = AppConfig.load()
    return loaded, loaded.to_dict()


def _unset(where: str, key: str, never_set: tuple[Any, dict]) -> list[tuple[str, Any]]:
    """What each reader of the control reads on a home that never set it."""
    if where == STEP:
        return [("the step's reading", automation_posture._posture_value({}, key))]
    if where == RUN:
        # The knob as the engine reads an overlay that never set it; a loop under that overlay
        # stops at its template's own cap.
        assert supervisor_policy.loop_cycle_cap({"max_iterations": 7}, {}) == 7
        return [
            ("the engine's reading", supervisor_policy.loop_iteration_cap({})),
            ("a run with no overlay", supervisor_policy.loop_iteration_cap(None)),
        ]
    if where == AGENT_FILE:
        # What the write path compares a runtime file that omits the key against.
        return [("the runtime file's default", agents._PROFILE_DEFAULTS[key])]
    loaded, payload = never_set
    if where == AGENT:
        return [
            ("the profile's default", agents._PROFILE_DEFAULTS[key]),
            ("the loaded agent", getattr(loaded.agents[PROBE_AGENT], key)),
            ("the config API's payload", payload["agents"][PROBE_AGENT][key]),
        ]
    return [
        ("the loaded config", _plain(_at(loaded, key))),
        ("the config API's payload", _at(payload, key)),
    ]


def _candidates(spec: dict, control: SecurityControl, unset: Any) -> list[Any]:
    """Values the control can hold, beside *unset*, to read which of them is tighter."""
    order = getattr(control.loosens, "strict_to_loose", None)
    if order is not None:
        return list(order)
    kind = spec.get("type")
    if kind == "bool":
        return [True, False]
    if kind == "enum":
        return list(spec.get("values", ()))
    if kind == "str" and spec.get("values"):
        return list(spec["values"])
    if kind == "str":
        return ["", "x", unset]
    if kind in ("int", "float") and isinstance(unset, (int, float)):
        return [0, 1, unset / 2 if kind == "float" else unset // 2, unset, unset * 2 + 1]
    if kind == "str_list":
        return [[], ["x"]]
    if kind == "duration":
        return ["1m", "15m", "1h", "1d", "30d", "90d"]
    return []


#: A loop template the overlay's cap is read against: the control judges the cycles a loop
#: would stop at (``supervisor_policy._OVERRIDE_READERS``), not the knob's own number.
TEMPLATE_LOOP = {"max_iterations": 6}


def _tighter(where: str, spec: dict, control: SecurityControl, unset: Any) -> list[Any]:
    """The values the control can hold that are tighter than *unset*: writing *unset* over one
    of them would loosen the control."""
    if where == RUN:
        read = supervisor_policy._OVERRIDE_READERS["max_cycles"]
        at = read(TEMPLATE_LOOP, {"max_cycles": unset} if unset else {})
        return [
            k for k in (1, 3, 6, 30) if control.loosens(read(TEMPLATE_LOOP, {"max_cycles": k}), at)
        ]
    return [
        w for w in _candidates(spec, control, unset) if w != unset and control.loosens(w, unset)
    ]


def _sized(spec: dict, control: SecurityControl) -> bool:
    """Whether the first-run value is a size: a number or a lifetime other than the zero that
    means "none" or "no limit"."""
    kind = spec.get("type")
    return kind in ("int", "float", "duration") and control.first_run not in (0, 0.0, "")


def test_the_walk_holds_every_control() -> None:
    """Vacuity: the walk reads both places a control is declared, the owner's case among them."""
    assert len(CONTROLS) >= 50, IDS
    assert f"{CONFIG}:agent.approval_mode" in IDS and f"{STEP}:capability" in IDS
    assert {f"{AGENT}:approval_mode", f"{AGENT}:tools", f"{AGENT_FILE}:tools"} <= set(IDS)
    assert f"{RUN}:max_cycles" in IDS


@pytest.mark.parametrize("where, key, spec, control", CONTROLS, ids=IDS)
def test_each_control_declares_its_first_run_value(where, key, spec, control) -> None:
    assert control.first_run is not UNDECLARED, (
        f"{where} {key} declares no first-run value: say what a home that never set it holds "
        "(SecurityControl.first_run)"
    )


@pytest.fixture
def new_home(tmp_path, monkeypatch):
    """A home no start has served, as its first start leaves it: decided a new install, and seeded
    with a new install's defaults."""
    from personalclaw.config.loader import AppConfig

    home = tmp_path / "fresh-home"
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    install_origin.forget()
    assert install_origin.decide() == install_origin.NEW
    loaded = AppConfig.load()
    yield loaded, loaded.to_dict()
    install_origin.forget()


@pytest.mark.parametrize("where, key, spec, control", CONTROLS, ids=IDS)
def test_a_new_install_reads_its_first_run_value(where, key, spec, control, new_home) -> None:
    if where != CONFIG:
        assert control.upgrade_reads is AS_FIRST_RUN
        return
    loaded, payload = new_home
    for reader, value in (
        ("the loaded config", _plain(_at(loaded, key))),
        ("the config API's payload", _at(payload, key)),
    ):
        assert value == _plain(control.first_run), (
            f"{key}: on a new install {reader} reads {value!r}, not the declared first-run value "
            f"{control.first_run!r}"
        )


@pytest.mark.parametrize("where, key, spec, control", CONTROLS, ids=IDS)
def test_only_a_new_installs_own_defaults_read_apart_on_an_existing_one(
    where, key, spec, control
) -> None:
    """A control reads apart on an existing install exactly when a new install is seeded with it,
    and says why; a new install's seed is its first-run value."""
    seeded = install_origin.NEW_INSTALL_SETTINGS
    if where == CONFIG and key in seeded:
        assert control.upgrade_reads is not AS_FIRST_RUN, f"{key} is seeded but reads alike"
        assert control.upgrade_reads != control.first_run
        assert control.upgrade_reads_because.strip(), f"{key}: say why an upgrade reads apart"
        assert (
            seeded[key] == control.first_run
        ), f"{key}: a new install is seeded with {seeded[key]!r}, declared {control.first_run!r}"
    else:
        assert (
            control.upgrade_reads is AS_FIRST_RUN and not control.upgrade_reads_because
        ), f"{where} {key} reads apart on an existing install, which no new install's seed explains"


def test_a_new_installs_seeds_are_each_a_control() -> None:
    walked = {key for where, key, _spec, _control in CONTROLS if where == CONFIG}
    assert set(install_origin.NEW_INSTALL_SETTINGS) <= walked


@pytest.mark.parametrize("where, key, spec, control", CONTROLS, ids=IDS)
def test_a_home_that_never_set_it_reads_its_declared_value(
    where, key, spec, control, never_set
) -> None:
    """An existing install that never set the control: the home a ``{}`` config is."""
    for reader, value in _unset(where, key, never_set):
        assert value == _plain(control.upgrade_value), (
            f"{where} {key}: {reader} falls back to {value!r}, not the value an existing install "
            f"declares for it, {control.upgrade_value!r}"
        )


@pytest.mark.parametrize("where, key, spec, control", CONTROLS, ids=IDS)
def test_a_first_run_value_that_is_not_the_narrowest_says_why(where, key, spec, control) -> None:
    tighter = _tighter(where, spec, control, control.first_run)
    if tighter:
        assert str(control.first_run_because).strip(), (
            f"{where} {key} starts at {control.first_run!r}, and {tighter!r} is tighter: say why "
            "a home that never set it is not held to the narrowest value "
            "(SecurityControl.first_run_because)"
        )
    else:
        assert not control.first_run_because, (
            f"{where} {key} starts at its narrowest value, {control.first_run!r}, so it gives no "
            "reason: drop first_run_because"
        )


@pytest.mark.parametrize("where, key, spec, control", CONTROLS, ids=IDS)
def test_a_sized_first_run_value_names_its_size(where, key, spec, control) -> None:
    """A number someone chose gives its reason as a :class:`Sized` that carries the number, so a
    change to the number fails here until its reason is moved with it."""
    because = control.first_run_because
    if isinstance(because, Sized):
        assert because.bound == control.first_run, (
            f"{where} {key} starts at {control.first_run!r} but its reason was written for "
            f"{because.bound!r}: say why the new size is right, and move the bound with it"
        )
        assert because.why.strip(), f"{where} {key}: a size with no reason"
    elif _tighter(where, spec, control, control.first_run) and _sized(spec, control):
        pytest.fail(
            f"{where} {key} starts at the size {control.first_run!r}: give its reason as "
            "Sized(bound, why), so a change to the size is seen in review"
        )


@pytest.fixture
def discarded(tmp_path, monkeypatch):
    """A home whose config file cannot be read: what the gateway holds until it is repaired."""
    from personalclaw.config.loader import AppConfig, config_dir, config_discard

    (config_dir() / "config.json").write_text("{not json", encoding="utf-8")
    loaded = AppConfig.load()
    assert config_discard() is not None, "the unreadable file was not discarded"
    return loaded


@pytest.mark.parametrize(
    "where, key, spec, control",
    [c for c in CONTROLS if c[0] == CONFIG],
    ids=[i for i in IDS if i.startswith(f"{CONFIG}:")],
)
def test_a_discarded_read_holds_the_declared_value_and_never_a_looser_one(
    where, key, spec, control, discarded
) -> None:
    """An unreadable config file holds each control at its first-run value, or at the value
    ``CONFIG_ON_DISCARDED_READ`` declares for it, which is never looser."""
    from personalclaw.config.loader import CONFIG_ON_DISCARDED_READ

    held = _plain(_at(discarded, key))
    declared = CONFIG_ON_DISCARDED_READ.get(key, control.upgrade_value)
    assert held == _plain(
        declared
    ), f"{key}: a discarded read holds {held!r}, not the declared {declared!r}"
    assert not control.loosens(_plain(control.upgrade_value), _plain(declared)), (
        f"{key}: a discarded read holds {declared!r}, looser than an existing install's "
        f"{control.upgrade_value!r}"
    )


@pytest.mark.parametrize(
    "where, key, spec, control",
    [c for c in CONTROLS if c[0] == CONFIG],
    ids=[i for i in IDS if i.startswith(f"{CONFIG}:")],
)
def test_a_new_installs_discarded_read_never_loosens_past_its_first_run_value(
    where, key, spec, control, new_home
) -> None:
    """A new install whose config file can no longer be read holds no control looser than it
    started at: its own defaults are held over the defaults (``held_on_a_discarded_read``)."""
    from personalclaw.config.loader import AppConfig, config_dir

    (config_dir() / "config.json").write_text("{not json", encoding="utf-8")
    held = _plain(_at(AppConfig.load(), key))
    assert not control.loosens(_plain(control.first_run), held), (
        f"{key}: a new install's discarded read holds {held!r}, looser than it started at, "
        f"{control.first_run!r}"
    )


def test_the_discarded_read_declares_only_controls():
    """Vacuity: every value the discarded read declares is a control the walk reads."""
    from personalclaw.config.loader import CONFIG_ON_DISCARDED_READ

    walked = {key for where, key, _spec, _control in CONTROLS if where == CONFIG}
    assert CONFIG_ON_DISCARDED_READ and set(CONFIG_ON_DISCARDED_READ) <= walked


def test_an_agent_that_never_set_its_tools_or_mode_still_asks_before_a_write() -> None:
    """The reason the profile's tool list may start at every tool: a chat with an agent that never
    set its tools or its approval mode, under the global mode's first-run value, is seeded with no
    trust, so each call that needs approval asks."""
    from personalclaw.dashboard.chat_runner import _apply_approval_floor
    from personalclaw.dashboard.state import _ChatSession

    assert (
        agents._PROFILE_DEFAULTS["tools"] == [] and agents._PROFILE_DEFAULTS["approval_mode"] == ""
    )
    session = _ChatSession("chat-first-run-probe")
    session.agent = PROBE_AGENT
    _apply_approval_floor(
        session,
        session_key=session.key,
        agent_approval_mode=agents._PROFILE_DEFAULTS["approval_mode"],
        global_approval_mode=editable._EDITABLE_CONFIG["agent.approval_mode"]["security"].first_run,
    )
    assert not session._trust and not session._trust_reads, "a never-set agent was trusted"
    assert session._trust_from_floor == ""


def test_approval_mode_starts_by_asking() -> None:
    """The owner's case, by name: a home that never set its Approval mode asks each time."""
    approval = editable._EDITABLE_CONFIG["agent.approval_mode"]["security"]
    assert approval.first_run == "interactive"
    assert approval.first_run_because == ""


# ── the web's fallbacks on a control ──────────────────────────────────────────────────────────


#: The places a control is declared, by the id the first-run walk gives it.
def _controls_by_id() -> dict[str, Any]:
    tables = {
        "config": editable._EDITABLE_CONFIG,
        "automation step": automation_posture.POSTURE_SPECS,
        "agent profile": agents._AGENT_FIELD_SPECS,
    }
    found = {
        f"{where}:{key}": spec["security"]
        for where, table in tables.items()
        for key, spec in table.items()
        if isinstance(spec.get("security"), SecurityControl)
    }
    found.update(
        {
            f"run override:{key}": control
            for key, control in supervisor_policy.POLICY_OVERRIDE_SECURITY.items()
            if isinstance(control, SecurityControl)
        }
    )
    return found


#: A ``??`` fallback whose left side ends in a name: ``.<name> ?? <literal>``.
_LITERAL = r"""('[^']*'|"[^"]*"|-?\d+(?:\.\d+)?|true|false|\[\]|\{\}|[A-Za-z_]+\[0\]\.key)"""
_FALLBACK = re.compile(r"\.(\w+)\s*\?\?\s*" + _LITERAL)

#: Every ``??`` fallback in ``web/src`` on a control's name, by (file, name, fallback as written):
#: the control it shows and how many such reads the file holds, or why it is not one.
WEB_FALLBACKS: dict[tuple[str, str, str], tuple[str, int]] = {
    ("lib/api.ts", "mcp_elicitation_servers", "[]"): ("config:security.mcp_elicitation_servers", 1),
    ("app/Onboarding.tsx", "max_dollars_per_day", "0"): (
        "config:guardrails.budgets.max_dollars_per_day",
        1,
    ),
    ("pages/agents/AgentForm.tsx", "approval_mode", "''"): ("agent profile:approval_mode", 1),
    ("pages/agents/AgentForm.tsx", "tools", "[]"): ("agent profile:tools", 1),
    ("pages/capabilities/CapabilityPermissions.tsx", "approval_mode", "''"): (
        "agent profile:approval_mode",
        1,
    ),
    ("pages/loops/runFold.ts", "max_cycles", "0"): ("run override:max_cycles", 1),
    ("pages/schedule/ScheduleForm.tsx", "approval_mode", "''"): (
        "automation step:approval_mode",
        1,
    ),
    ("pages/settings/AgentDefaultsPanel.tsx", "approval_mode", "APPROVAL_MODES[0].key"): (
        "config:agent.approval_mode",
        1,
    ),
    ("pages/settings/DurabilityPanel.tsx", "sync_transport", "''"): (
        "config:durability.sync_transport",
        1,
    ),
    ("pages/settings/DurabilityPanel.tsx", "sync_encrypt", "'auto'"): (
        "config:durability.sync_encrypt",
        1,
    ),
    ("pages/settings/GuardrailsPanel.tsx", "max_tokens_per_day", "0"): (
        "config:guardrails.budgets.max_tokens_per_day",
        1,
    ),
    ("pages/settings/GuardrailsPanel.tsx", "max_dollars_per_day", "0"): (
        "config:guardrails.budgets.max_dollars_per_day",
        1,
    ),
    ("pages/settings/GuardrailsPanel.tsx", "max_tokens_per_run", "0"): (
        "config:guardrails.budgets.max_tokens_per_run",
        1,
    ),
    ("pages/settings/GuardrailsPanel.tsx", "scan_mode", "'redact'"): (
        "config:guardrails.scan_mode",
        1,
    ),
    ("pages/settings/GuardrailsPanel.tsx", "circuit_threshold", "30"): (
        "config:guardrails.loop_breaker.circuit_threshold",
        1,
    ),
    ("pages/settings/UsagePanel.tsx", "max_dollars_per_day", "0"): (
        "config:guardrails.budgets.max_dollars_per_day",
        1,
    ),
    ("pages/settings/UsagePanel.tsx", "max_tokens_per_day", "0"): (
        "config:guardrails.budgets.max_tokens_per_day",
        1,
    ),
    ("pages/settings/settingsWidgets.tsx", "approval_mode", "'interactive'"): (
        "config:agent.approval_mode",
        1,
    ),
}

#: ``??`` fallbacks on a control's name that do not show that control, and why.
NOT_A_CONTROL: dict[tuple[str, str, str], tuple[str, int]] = {
    ("pages/settings/ChatPanel.tsx", "tools", "{}"): (
        "the config's whole tools section, handed to the Chat panel: not an agent's tool list",
        1,
    ),
    ("pages/settings/settingsWidgets.tsx", "approval_mode", "''"): (
        "the words Settings' search matches the panel by, not a value it shows",
        1,
    ),
    ("pages/tools/ToolsPage.tsx", "tools", "[]"): (
        "the tools another program offers to import, and a list of found ones: not a control",
        2,
    ),
}


def _web_root():
    return source_index.REPO / "web" / "src"


def _sites() -> Counter[tuple[str, str, str]]:
    """Each ``??`` fallback in the web's source on a control's name, counted per file."""
    names = {cid.split(":", 1)[1].rsplit(".", 1)[-1] for cid in _controls_by_id()}
    root = _web_root()
    found: Counter[tuple[str, str, str]] = Counter()
    for path in source_index.under(source_index.web_files(), root, (".ts", ".tsx")):
        if ".test." in path.name or "__tests__" in path.parts:
            continue
        for match in _FALLBACK.finditer(source_index.text(path)):
            if match.group(1) in names:
                found[(path.relative_to(root).as_posix(), match.group(1), match.group(2))] += 1
    return found


def _value(site: tuple[str, str, str]) -> Any:
    """A fallback as the page holds it."""
    written = site[2]
    if written.endswith("[0].key"):
        # The first of the options list the page imports: its first ``key:``.
        listing = source_index.text(_web_root() / "pages/settings/approvalModes.ts")
        head = listing.split(f"export const {written.split('[', 1)[0]}", 1)[1]
        return re.search(r"key:\s*'([^']*)'", head).group(1)
    if written[0] in "'\"":
        return written[1:-1]
    literals: dict[str, Any] = {"[]": [], "{}": {}, "true": True, "false": False}
    return literals[written] if written in literals else float(written)


def test_every_web_fallback_on_a_control_is_listed():
    sites = _sites()
    listed = {**WEB_FALLBACKS, **NOT_A_CONTROL}
    unlisted = sorted(set(sites) - set(listed))
    assert not unlisted, (
        "a page falls back to a value of its own where it reads a security control: list it in "
        f"WEB_FALLBACKS with the control it shows, or in NOT_A_CONTROL with why: {unlisted}"
    )
    gone = sorted(set(listed) - set(sites))
    assert not gone, f"listed fallbacks the web no longer holds, drop them: {gone}"
    miscounted = {s: (sites[s], listed[s][1]) for s in sites if sites[s] != listed[s][1]}
    assert not miscounted, f"(found, listed) reads per file: {miscounted}"


@pytest.mark.parametrize("site", sorted(WEB_FALLBACKS), ids=lambda s: f"{s[0]}:{s[1]}")
def test_a_web_fallback_shows_the_value_its_control_declares(site):
    control = _controls_by_id()[WEB_FALLBACKS[site][0]]
    shown = _value(site)
    # The payload carries every field it holds, so a fallback is read only for a home whose
    # payload lacks the field: an existing install that never set it.
    assert shown == control.upgrade_value, (
        f"{site[0]} shows {site[1]} as {shown!r} where the payload lacks it, and the control "
        f"declares {control.upgrade_value!r} for an existing home that never set it"
    )


def test_the_web_read_finds_the_fallbacks_it_lists():
    """Vacuity: the read finds the Guardrails panel's budget fallbacks and the approval mode's."""
    sites = _sites()
    assert ("pages/settings/GuardrailsPanel.tsx", "scan_mode", "'redact'") in sites
    assert (
        "pages/settings/AgentDefaultsPanel.tsx",
        "approval_mode",
        "APPROVAL_MODES[0].key",
    ) in sites
    assert (
        _value(("pages/settings/AgentDefaultsPanel.tsx", "approval_mode", "APPROVAL_MODES[0].key"))
        == "interactive"
    )
