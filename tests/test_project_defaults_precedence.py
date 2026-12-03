"""Each value a chat starts from is the first origin's that sets it: the chat's, its project's, its
agent's, then the global one.

``tasks.project_defaults.effective`` is the one precedence (contracts §13.3). The project comes
before the agent because it is the narrower scope: a chat in a project whose defaults name a model
runs that model even when its agent pins another. Extra folders are the project's added to the
always-allowed ones; starters are the project's in place of the saved ones. ``origin_words`` is the
only composer of the words each origin is said in.
"""

from __future__ import annotations

import pytest

from personalclaw.tasks import project_defaults as pd

pytestmark = pytest.mark.quick


FULL = pd.Sources(
    thread={"agent": "chat-agent", "model": "chat:pick", "effort": "high", "folder": "/t"},
    project={
        "agent": "project-agent",
        "model": "project:model",
        "effort": "low",
        "folder": "/p",
        "extra_folders": ["/shared"],
        "starters": [{"title": "Plan", "prompt": "Plan the week."}],
    },
    agent={"model": "agent:pin", "folder": "/a"},
    globals={
        "agent": "PersonalClaw",
        "model": "chain:head",
        "effort": "",
        "folder": "/workspace",
        "extra_folders": ["/always"],
        "starters": [{"title": "Saved", "prompt": "A saved starter."}],
    },
    project_name="Billing API",
    agent_name="reviewer",
)


def _without(**drop: tuple[str, ...]) -> pd.Sources:
    """FULL with the named keys taken out of the named origins."""
    held = {
        name: {k: v for k, v in getattr(FULL, name).items() if k not in drop.get(name, ())}
        for name in ("thread", "project", "agent", "globals")
    }
    return pd.Sources(**held, project_name=FULL.project_name, agent_name=FULL.agent_name)


@pytest.mark.parametrize(
    ("key", "drop", "value", "origin"),
    [
        ("agent", {}, "chat-agent", "thread"),
        ("agent", {"thread": ("agent",)}, "project-agent", "project"),
        ("agent", {"thread": ("agent",), "project": ("agent",)}, "PersonalClaw", "global"),
        ("model", {}, "chat:pick", "thread"),
        ("model", {"thread": ("model",)}, "project:model", "project"),
        ("model", {"thread": ("model",), "project": ("model",)}, "agent:pin", "agent"),
        (
            "model",
            {"thread": ("model",), "project": ("model",), "agent": ("model",)},
            "chain:head",
            "global",
        ),
        ("effort", {}, "high", "thread"),
        ("effort", {"thread": ("effort",)}, "low", "project"),
        ("effort", {"thread": ("effort",), "project": ("effort",)}, "", "global"),
        ("folder", {}, "/t", "thread"),
        ("folder", {"thread": ("folder",)}, "/p", "project"),
        ("folder", {"thread": ("folder",), "project": ("folder",)}, "/a", "agent"),
        (
            "folder",
            {"thread": ("folder",), "project": ("folder",), "agent": ("folder",)},
            "/workspace",
            "global",
        ),
        ("starters", {}, [{"title": "Plan", "prompt": "Plan the week."}], "project"),
        (
            "starters",
            {"project": ("starters",)},
            [{"title": "Saved", "prompt": "A saved starter."}],
            "global",
        ),
    ],
)
def test_each_key_takes_the_first_origin_that_sets_it(key, drop, value, origin) -> None:
    row = pd.effective(_without(**drop))[key]
    assert (row["value"], row["origin"]) == (value, origin)
    assert row["origin_words"] == pd.origin_words(
        origin, project_name="Billing API", agent_name="reviewer"
    )


def test_a_pinned_agent_in_a_project_with_a_model_default_runs_the_projects_model() -> None:
    """The narrower scope wins: the project's model over the agent's pin."""
    sources = _without(thread=("model",))
    assert sources.agent["model"] == "agent:pin"
    row = pd.effective(sources)["model"]
    assert (row["value"], row["origin"], row["origin_words"]) == (
        "project:model",
        "project",
        "From project Billing API",
    )


def test_extra_folders_are_the_projects_added_to_the_always_allowed_ones() -> None:
    row = pd.effective(FULL)["extra_folders"]
    assert row["value"] == [
        {"path": "/shared", "origin": "project"},
        {"path": "/always", "origin": "global"},
    ]
    assert row["origin"] == "project"
    alone = pd.effective(_without(project=("extra_folders",)))["extra_folders"]
    assert (alone["value"], alone["origin"]) == (
        [{"path": "/always", "origin": "global"}],
        "global",
    )


def test_a_project_that_sets_nothing_changes_nothing() -> None:
    bare = pd.Sources(thread={}, project={}, agent={}, globals=FULL.globals)
    rows = pd.effective(bare)
    assert {k: r["origin"] for k, r in rows.items()} == {k: "global" for k in pd.EFFECTIVE_KEYS}


def test_origin_words_name_each_origin() -> None:
    names = {"project_name": "Billing API", "agent_name": "reviewer"}
    assert pd.origin_words("thread", **names) == "Your pick for this chat"
    assert pd.origin_words("project", **names) == "From project Billing API"
    assert pd.origin_words("agent", **names) == "From agent reviewer"
    assert pd.origin_words("global", **names) == "From Settings"
    assert pd.ORIGINS == ("thread", "project", "agent", "global")
