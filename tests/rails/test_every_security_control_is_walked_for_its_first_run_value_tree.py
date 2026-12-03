"""Every module that declares a security control is one the first-run walk reads.

``tests/test_every_security_control_falls_back_to_its_declared_first_run_value.py`` holds each
``SecurityControl`` to the value it declares for a home that never set it, and it reads the
controls where they are declared: the editable config's fields, an automation step's posture keys,
an agent's fields and a run's policy overlay. A control declared anywhere else would never be
walked, so this reads the source tree for every place one is made and holds it to those modules: a
new one reds here until the walk reads it.

The web reads the same controls, and where the config API's payload lacks one it shows a fallback
written beside the read (``cfg.scan_mode ?? 'redact'``). That fallback is a first-run value too, so
every ``??`` fallback on a control's name in ``web/src`` is listed here, and a listed one shows the
value the control declares: Settings never shows a value the backend does not hold.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from typing import Any

import pytest
import source_index

pytestmark = pytest.mark.security

#: The modules the walk reads, by their path in the package.
WALKED = {
    "config/editable.py",
    "automation_posture.py",
    "dashboard/handlers/agents.py",
    "workflows/supervisor_policy.py",
}


def _declaring() -> dict[str, int]:
    """Each module of the package that makes a ``SecurityControl``, and how many it makes."""
    found: dict[str, int] = {}
    for path, tree in source_index.package_trees():
        rel = path.as_posix().split("/src/personalclaw/", 1)[-1]
        made = sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == "SecurityControl")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "SecurityControl")
            )
        )
        if made:
            found[rel] = made
    return found


def test_every_module_that_declares_a_security_control_is_walked():
    declaring = _declaring()
    unwalked = sorted(set(declaring) - WALKED)
    assert not unwalked, (
        "a security control is declared where the first-run walk does not read it, so a home "
        f"that never set it is held to nothing: {unwalked}"
    )


def test_the_read_finds_the_controls_it_walks():
    """Vacuity: the read finds the editable config's controls, the step's two, an agent's three
    and the overlay's one, and each walked module still declares some."""
    declaring = _declaring()
    assert set(declaring) == WALKED, sorted(set(declaring) ^ WALKED)
    assert declaring["config/editable.py"] >= 30 and declaring["automation_posture.py"] == 2
    assert declaring["dashboard/handlers/agents.py"] == 3
    assert declaring["workflows/supervisor_policy.py"] == 1


#: The places a control is declared, by the id the first-run walk gives it.
def _controls() -> dict[str, Any]:
    from personalclaw import automation_posture
    from personalclaw.config import editable
    from personalclaw.config.edit_spec import SecurityControl
    from personalclaw.dashboard.handlers import agents
    from personalclaw.workflows import supervisor_policy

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
    names = {cid.split(":", 1)[1].rsplit(".", 1)[-1] for cid in _controls()}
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
    control = _controls()[WEB_FALLBACKS[site][0]]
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
