"""A chat in a project runs the model its project's defaults name, after its own pick and before its
agent's pin, and a project model that cannot serve is said with the project's name.

``providers.provider_bridge._inner_model`` asks, in order: the chat's own pick, the model the copy
of its project's defaults gave it when it was made (``memory_locality.taken_defaults``), the
agent's pin, then the chain. The project comes before the agent because it is the narrower scope.
A choice that cannot serve is said, never healed away ("ran on X instead of project Billing API's
model Y"), and how the model a turn ran on was chosen names the project.
"""

from __future__ import annotations

from typing import Any

import pytest

from personalclaw.llm.capabilities import Capability, ProviderCapability
from personalclaw.llm.registry import ProviderEntry, ProviderRegistry

pytestmark = pytest.mark.quick


LIVE = "fake-oai"
LIVE_REF = f"{LIVE}:fake-model-1"
OTHER_REF = "other-oai:other-1"
GONE_REF = "fake-oai:no-such-model"
CHAT = "dashboard:billing-chat"


class _Answers:
    served_ref = ""

    def __init__(self, entry: str, model: str) -> None:
        self.entry, self.model = entry, model

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def complete(self, messages: list[dict], **_kw: Any):  # pragma: no cover - not called
        yield None


def _capability() -> ProviderCapability:
    return ProviderCapability(
        type="fakeoai",
        capabilities=frozenset({Capability.CHAT}),
        supports_streaming=True,
        supports_tools=False,
        supports_embeddings=False,
        supports_vision=False,
        max_context_tokens=8192,
    )


@pytest.fixture
def active(monkeypatch) -> dict[str, list[str]]:
    registry = ProviderRegistry()

    def _factory(*, entry: ProviderEntry, session_key: str | None = None, **kwargs: Any):
        return _Answers(entry.name, str(kwargs.get("model") or entry.model))

    registry.register_type(_capability(), _factory)
    registry.register_entry(ProviderEntry(name=LIVE, type="fakeoai", model="fake-model-1"))
    registry.register_entry(ProviderEntry(name="other-oai", type="fakeoai", model="other-1"))
    monkeypatch.setattr("personalclaw.llm.registry.get_default_registry", lambda: registry)
    bound: dict[str, list[str]] = {"chat": [LIVE_REF, OTHER_REF]}
    monkeypatch.setattr("personalclaw.providers.use_cases.load_active_models", lambda: bound)
    return bound


@pytest.fixture
def project_model(monkeypatch) -> dict[str, Any]:
    """The copy of its project's defaults chat :data:`CHAT` took, by session key."""
    held: dict[str, Any] = {}

    def taken(key: str, *, state: Any = None) -> dict[str, Any]:
        return held if key == CHAT else {}

    monkeypatch.setattr("personalclaw.memory_locality.taken_defaults", taken)
    return held


def _take(held: dict[str, Any], model: str) -> None:
    held.update(project_id="p-billing", project_name="Billing API", values={"model": model})


def _agent(name: str, model: str) -> None:
    from personalclaw.config.loader import AgentProfile, AppConfig

    cfg = AppConfig.load()
    cfg.agents[name] = AgentProfile(model=model)
    cfg.save()


def _native(agent: str | None = None, model_override: str | None = None, key: str = CHAT):
    from personalclaw.providers import provider_bridge

    return provider_bridge._build_native_runtime(
        use_case="chat", session_key=key, agent=agent, model_override=model_override, cwd=None
    )


def test_a_chat_in_a_project_runs_its_projects_model(active, project_model) -> None:
    from personalclaw.providers.provider_bridge import how_chosen

    _take(project_model, OTHER_REF)
    runtime = _native()
    assert runtime.served_model_ref == OTHER_REF
    assert runtime.model_substitution is None
    assert how_chosen(runtime, OTHER_REF) == "project Billing API's model"


def test_the_projects_model_comes_before_the_agents_pin(active, project_model) -> None:
    _take(project_model, OTHER_REF)
    _agent("Researcher", LIVE_REF)
    assert _native(agent="Researcher").served_model_ref == OTHER_REF


def test_the_chats_own_pick_comes_before_the_projects(active, project_model) -> None:
    _take(project_model, OTHER_REF)
    assert _native(model_override=LIVE_REF).served_model_ref == LIVE_REF


def test_a_chat_its_project_gave_no_model_runs_as_before(active, project_model) -> None:
    _agent("Researcher", OTHER_REF)
    _take(project_model, OTHER_REF)
    assert _native(agent="Researcher", key="dashboard:another").served_model_ref == OTHER_REF
    assert _native(key="dashboard:another").served_model_ref == LIVE_REF


def test_substitution_names_the_project_model(active, project_model) -> None:
    _take(project_model, GONE_REF)
    runtime = _native()
    note = runtime.model_substitution
    assert note is not None
    assert (note.requested, note.served) == (GONE_REF, LIVE_REF)
    assert note.sentence() == (
        f"ran on {LIVE_REF} instead of project Billing API's model {GONE_REF}: it is not one of "
        "the chat models set up in Settings → Models & Providers → Models. Pick another model for "
        "Billing API on its project page, or add it in Settings → Models & Providers → Models"
    )


def test_the_project_model_reads_the_open_chats_own_copy(tmp_path) -> None:
    """``memory_locality.taken_defaults`` reads the copy the open chat keeps, and nothing for work
    that is no chat's or a chat that is not open."""
    from types import SimpleNamespace

    from personalclaw import memory_locality

    copy = {"project_id": "p-billing", "project_name": "Billing API", "values": {"effort": "low"}}
    state = SimpleNamespace(_sessions={"billing-chat": SimpleNamespace(project_defaults=copy)})
    assert memory_locality.taken_defaults(CHAT, state=state) == copy
    assert memory_locality.taken_defaults("dashboard:closed", state=state) == {}
    assert memory_locality.taken_defaults("cron:nightly", state=state) == {}
    assert memory_locality.taken_defaults("", state=state) == {}
