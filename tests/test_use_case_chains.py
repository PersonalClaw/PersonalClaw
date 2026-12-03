"""Sovereign vocabulary + ordered fallback chains.

The stored value of every use case is an ordered CHAIN (position 0 = default,
1..n = fallbacks). `resolution_chain` composes [override?] + chain; the seam walk
skips a breaker-OPEN entry, skips an unbuildable entry only when a later entry
exists (the stale-pin rule re-scoped), and raises when the whole chain fails.
"""

from __future__ import annotations

import json

import pytest

from personalclaw.providers import use_cases as uc
from personalclaw.usage_ledger import Attribution

pytestmark = pytest.mark.deep


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    import personalclaw.config.loader as cfg

    monkeypatch.setattr(cfg, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(cfg, "config_path", lambda: tmp_path / "config.json")
    return tmp_path


# ── Vocabulary ───────────────────────────────────────────────────────────────


def test_vocabulary_has_all_five_subcategories():
    assert uc.CHAT_SUBCATEGORIES == (
        "code_tools",
        "reasoning",
        "background",
        "orchestration",
        "loops",
    )
    for sub in uc.CHAT_SUBCATEGORIES:
        assert sub in uc.VALID_USE_CASES
        assert uc.parent_capability(sub) == "chat"


def test_capabilities_are_their_own_parent():
    assert uc.parent_capability("chat") == "chat"
    assert uc.parent_capability("embedding") == "embedding"


# ── Tolerant reads + resolution_chain ────────────────────────────────────────


class TestTolerantChainReads:
    def test_bare_string_value_reads_as_one_entry_chain(self, isolated_store):
        (isolated_store / "active_models.json").write_text(
            json.dumps({"chat": "native:some-model"})
        )
        active = uc.load_active_models()
        assert active["chat"] == ["native:some-model"]

    def test_list_values_read_verbatim_in_order(self, isolated_store):
        chain = ["native:a", "native:b", "native:c"]
        uc.save_active_models({"chat": chain})
        assert uc.load_active_models()["chat"] == chain

    def test_missing_keys_behave_as_today(self, isolated_store):
        assert uc.load_active_models() == {}
        assert uc.active_model_refs("chat") == []


class TestResolutionChain:
    def test_no_override_returns_chain(self, isolated_store):
        uc.save_active_models({"chat": ["native:a", "native:b"]})
        assert uc.resolution_chain("chat") == ["native:a", "native:b"]

    def test_override_prepends(self, isolated_store):
        uc.save_active_models({"chat": ["native:a", "native:b"]})
        assert uc.resolution_chain("chat", session_override="native:x") == [
            "native:x",
            "native:a",
            "native:b",
        ]

    def test_override_already_in_chain_keeps_front_position(self, isolated_store):
        uc.save_active_models({"chat": ["native:a", "native:b"]})
        assert uc.resolution_chain("chat", session_override="native:b") == [
            "native:b",
            "native:a",
        ]

    def test_unbound_subcategory_returns_parent_chat_chain(self, isolated_store):
        uc.save_active_models({"chat": ["native:a", "native:b"]})
        assert uc.resolution_chain("loops") == ["native:a", "native:b"]

    def test_bound_subcategory_uses_own_chain(self, isolated_store):
        uc.save_active_models({"chat": ["native:a"], "background": ["native:cheap"]})
        assert uc.resolution_chain("background") == ["native:cheap"]

    def test_override_with_empty_chain(self, isolated_store):
        assert uc.resolution_chain("chat", session_override="native:x") == ["native:x"]


# ── The chain-aware seam walk ────────────────────────────────────────────────


class TestChainWalk:
    """Drive resolve_provider_for_use_case through chains via a stubbed config
    registry — the walk logic (breaker skip, unbuildable skip, exhausted raise)
    is what's under test, not provider construction."""

    def _stub_registry(self, monkeypatch, buildable: dict[str, object]):
        """_resolve_from_config_registry returns buildable[provider_hint] or None.
        Also widens _known_provider_names so the test refs survive store pruning."""
        from personalclaw.providers import provider_bridge as pb

        def fake_resolve(capability, **kw):
            hint = kw.get("provider_hint", "")
            return buildable.get(hint)

        monkeypatch.setattr(pb, "_resolve_from_config_registry", fake_resolve)
        monkeypatch.setattr(
            uc,
            "_known_provider_names",
            lambda: {"p1", "p2", "p3", "dead", "dead1", "dead2"},
        )

    def _reset_breakers(self):
        from personalclaw.guardrails.breaker import reset_breakers

        reset_breakers()

    def test_first_entry_wins_when_buildable(self, isolated_store, monkeypatch):
        from personalclaw.providers.provider_bridge import resolve_provider_for_use_case

        self._reset_breakers()
        uc.save_active_models({"reasoning": ["p1:m1", "p2:m2"]})
        sentinel1, sentinel2 = object(), object()
        self._stub_registry(monkeypatch, {"p1": sentinel1, "p2": sentinel2})
        assert resolve_provider_for_use_case("reasoning") is sentinel1

    def test_breaker_open_skips_to_next_entry(self, isolated_store, monkeypatch):
        from personalclaw.guardrails.breaker import get_breaker
        from personalclaw.providers.provider_bridge import resolve_provider_for_use_case

        self._reset_breakers()
        uc.save_active_models({"reasoning": ["p1:m1", "p2:m2"]})
        sentinel2 = object()
        self._stub_registry(monkeypatch, {"p1": object(), "p2": sentinel2})
        b = get_breaker("p1")
        for _ in range(b.threshold):
            b.record_failure()
        assert b.is_open()
        assert resolve_provider_for_use_case("reasoning") is sentinel2
        self._reset_breakers()

    def test_breaker_open_on_last_entry_still_tries_it(self, isolated_store, monkeypatch):
        """A one-entry chain with an OPEN breaker still ATTEMPTS the build — skip
        only routes around an entry when a later one exists (never skip into the
        exhausted-raise when the provider might actually build)."""
        from personalclaw.guardrails.breaker import get_breaker
        from personalclaw.providers.provider_bridge import resolve_provider_for_use_case

        self._reset_breakers()
        uc.save_active_models({"reasoning": ["p1:m1"]})
        sentinel = object()
        self._stub_registry(monkeypatch, {"p1": sentinel})
        b = get_breaker("p1")
        for _ in range(b.threshold):
            b.record_failure()
        assert resolve_provider_for_use_case("reasoning") is sentinel
        self._reset_breakers()

    def test_unbuildable_mid_chain_skips_with_later_entry(self, isolated_store, monkeypatch):
        from personalclaw.providers.provider_bridge import resolve_provider_for_use_case

        self._reset_breakers()
        uc.save_active_models({"reasoning": ["dead:m1", "p2:m2"]})
        sentinel2 = object()
        self._stub_registry(monkeypatch, {"p2": sentinel2})
        assert resolve_provider_for_use_case("reasoning") is sentinel2

    def test_one_entry_dead_chain_raises_stale_pin(self, isolated_store, monkeypatch):
        """The stale-pin rule is preserved: a single dead pinned ref still raises
        (never silently falls back past the user's selection)."""
        from personalclaw.providers.provider_bridge import (
            ProviderResolutionError,
            resolve_provider_for_use_case,
        )

        self._reset_breakers()
        uc.save_active_models({"reasoning": ["dead:m1"]})
        self._stub_registry(monkeypatch, {})
        with pytest.raises(ProviderResolutionError, match="dead"):
            resolve_provider_for_use_case("reasoning")

    def test_fully_dead_chain_raises(self, isolated_store, monkeypatch):
        from personalclaw.providers.provider_bridge import (
            ProviderResolutionError,
            resolve_provider_for_use_case,
        )

        self._reset_breakers()
        uc.save_active_models({"reasoning": ["dead1:m1", "dead2:m2"]})
        self._stub_registry(monkeypatch, {})
        with pytest.raises(ProviderResolutionError):
            resolve_provider_for_use_case("reasoning")


# ── Consumer axes ────────────────────────────────────────────────────────────


class TestConsumerAxes:
    @pytest.mark.asyncio
    async def test_one_shot_ingestion_collapses_to_background(self):
        from unittest.mock import AsyncMock, patch

        from personalclaw import llm_helpers

        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                return_value=provider,
            ) as resolve,
            patch("personalclaw.llm_helpers.stream_and_collect", AsyncMock(return_value="ok")),
        ):
            out = await llm_helpers.one_shot_completion("hi", use_case="ingestion")
        assert out == "ok"
        assert resolve.call_args.args[0] == "background"

    @pytest.mark.asyncio
    async def test_one_shot_loops_axis_honored(self):
        from unittest.mock import AsyncMock, patch

        from personalclaw import llm_helpers

        provider = AsyncMock()
        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                return_value=provider,
            ) as resolve,
            patch("personalclaw.llm_helpers.stream_and_collect", AsyncMock(return_value="ok")),
        ):
            await llm_helpers.one_shot_completion("hi", use_case="loops")
        assert resolve.call_args.args[0] == "loops"

    @pytest.mark.asyncio
    async def test_every_loop_judge_resolves_the_judge_axis_metered(
        self, isolated_store, monkeypatch, subtests
    ):
        """A judge grading on the binding that produced the work it grades repeats the worker's
        mistakes. So every loop judge, each driven with its production resolution, resolves the
        axis ``loops.judge_use_case`` names (``reasoning`` when it names none), never the worker's
        ``loops``, and resolves that axis's model itself behind the spend guard
        (``resolve_metered_model``), whatever the axis. The stage gate's judge walks the judge
        axis's chain when it binds more than one model."""
        from table_rows import row

        from personalclaw.llm.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
        from personalclaw.loop import gates, judge
        from personalclaw.providers import provider_bridge as pb

        class _Judge:
            async def start(self):
                pass

            async def shutdown(self):
                pass

            async def stream(self, _prompt):
                yield LLMEvent(
                    kind=EVENT_TEXT_CHUNK,
                    text='{"done": false, "done_reason": "not yet", "marginal_value": 2, '
                    '"quality_score": 3, "regressed": false}',
                )
                yield LLMEvent(kind=EVENT_COMPLETE)

        resolved: list[tuple] = []

        # How ``resolve_metered_model`` asks for an axis: its model itself, behind the guard.
        metered = ("_force_model_axis", "_model_axis_only", "_metered")

        def _resolve(use_case, **kw):
            guarded = tuple(kw.get(flag) is True for flag in metered)
            resolved.append((use_case, guarded, kw.get("model_override")))
            return _Judge()

        monkeypatch.setattr(pb, "resolve_provider_for_use_case", _resolve)
        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1"})
        finding = {"cycle": 1, "summary": "s"}

        async def _primary():
            return await judge.assess_cycle("goal", "dod", finding, [], loop_id="l1")

        async def _skeptic():
            return await judge.assess_cycle_skeptic("goal", "dod", finding, [], loop_id="l1")

        async def _gate():
            return await gates.judge_verdict("PASS or FAIL?", loop_id="l1")

        sites = [
            ("the primary judge", _primary, 1),
            ("the skeptic", _skeptic, 1),
            ("the stage gate's judge", _gate, 1),
            ("the stage gate's judge over a chain", _gate, 2),
        ]
        named = [(None, "reasoning"), ("orchestration", "orchestration")]
        assert len(sites) * len(named) == 8, "a row was dropped from the table"
        for site, drive, bound in sites:
            for setting, axis in named:
                case = f"{site}, judge axis {setting or 'unset'}"
                with row(subtests, case=case):
                    loops = {} if setting is None else {"judge_use_case": setting}
                    (isolated_store / "config.json").write_text(
                        json.dumps({"agents": {}, "default_agent": "personalclaw", "loops": loops})
                    )
                    chain = ["p1:judge-a", "p1:judge-b"][:bound]
                    uc.save_active_models({"loops": ["p1:worker"], axis: chain})
                    resolved.clear()

                    assert await drive(), f"{case}: the judge gave no verdict"

                    override = "p1:judge-a" if bound > 1 else None
                    assert resolved == [(axis, (True,) * 3, override)], f"{case}: {resolved}"

    @pytest.mark.asyncio
    async def test_a_chore_is_asked_of_the_background_axis(self, isolated_store):
        """Every chore reaches its model through ``chores.run_chore``, so the Background binding
        is the one a chat's title, organize proposal, follow-ups and consolidation are asked of."""
        from unittest.mock import AsyncMock, patch

        from personalclaw import chores

        provider = AsyncMock()
        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                return_value=provider,
            ) as resolve,
            patch("personalclaw.llm_helpers.stream_and_collect", AsyncMock(return_value="ok")),
        ):
            out = await chores.run_chore("hi", usage=chores.chore_usage("dashboard:c1"))
        assert out == "ok"
        assert resolve.call_args.args[0] == "background"

    def test_guard_extends_to_all_noninteractive_axes(self, isolated_store, monkeypatch):
        """Resolving each non-interactive axis threads _guard_use_case (breaker +
        audit see the true axis)."""
        from personalclaw.providers import provider_bridge as pb

        seen: dict[str, str] = {}

        def fake_resolve(capability, **kw):
            seen[kw.get("provider_hint", "")] = kw.get("_guard_use_case", "")
            return object()

        monkeypatch.setattr(pb, "_resolve_from_config_registry", fake_resolve)
        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1"})
        for axis in ("reasoning", "background", "loops", "orchestration"):
            seen.clear()
            uc.save_active_models({axis: ["p1:m1"]})
            pb.resolve_provider_for_use_case(axis)
            assert seen.get("p1") == axis, f"{axis} not guard-wrapped"


class TestInnerModelAxis:
    """The native runtime's INNER model resolves under the governing sub-category
    axis (the flagged risk: it previously hardcoded "chat", making every
    sub-category binding cosmetic for native agents)."""

    def _capture_inner(self, monkeypatch):
        from personalclaw.providers import provider_bridge as pb

        captured: dict[str, str] = {}
        real = pb.resolve_provider_for_use_case

        def spy(use_case, **kw):
            if kw.get("_force_model_axis"):
                captured["inner_axis"] = use_case
                raise RuntimeError("stop after capture")
            return real(use_case, **kw)

        monkeypatch.setattr(pb, "resolve_provider_for_use_case", spy)
        return captured

    def test_code_tools_session_resolves_code_tools_chain(self, isolated_store, monkeypatch):
        from personalclaw.providers import provider_bridge as pb

        captured = self._capture_inner(monkeypatch)
        with pytest.raises(RuntimeError, match="stop after capture"):
            pb._build_native_runtime(
                use_case="code_tools",
                session_key="s",
                agent=None,
                model_override=None,
                cwd=None,
                model_axis="code_tools",
            )
        assert captured["inner_axis"] == "code_tools"

    def test_background_axis_threads_through(self, isolated_store, monkeypatch):
        from personalclaw.providers import provider_bridge as pb

        captured = self._capture_inner(monkeypatch)
        with pytest.raises(RuntimeError, match="stop after capture"):
            pb._build_native_runtime(
                use_case="chat",
                session_key="cron:system:heartbeat-tasks:1",
                agent="personalclaw-lite",
                model_override=None,
                cwd=None,
                model_axis="background",
            )
        assert captured["inner_axis"] == "background"

    def test_no_axis_defaults_to_chat(self, isolated_store, monkeypatch):
        from personalclaw.providers import provider_bridge as pb

        captured = self._capture_inner(monkeypatch)
        with pytest.raises(RuntimeError, match="stop after capture"):
            pb._build_native_runtime(
                use_case="chat",
                session_key="s",
                agent=None,
                model_override=None,
                cwd=None,
            )
        assert captured["inner_axis"] == "chat"


# ── Call-failure chain advance in one_shot_completion ────────────────────────


class TestCallFailureAdvance:
    def _providers(self, behaviors):
        """Build AsyncMock providers whose stream_and_collect behavior is keyed by
        the model_override ref they were resolved with."""
        from unittest.mock import AsyncMock

        built = {}
        for ref, result in behaviors.items():
            p = AsyncMock()
            p._ref = ref
            built[ref] = (p, result)
        return built

    @pytest.mark.asyncio
    async def test_entry0_failure_advances_to_entry1(self, isolated_store, monkeypatch):
        from unittest.mock import AsyncMock, patch

        from personalclaw import llm_helpers

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2"})
        uc.save_active_models({"background": ["p1:m1", "p2:m2"]})

        providers = self._providers({"p1:m1": RuntimeError("boom"), "p2:m2": "recovered"})

        def fake_resolve(use_case, **kw):
            return providers[kw["model_override"]][0]

        async def fake_stream(provider, prompt, **_kw):
            result = providers[provider._ref][1]
            if isinstance(result, Exception):
                raise result
            return result

        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                side_effect=fake_resolve,
            ),
            patch(
                "personalclaw.llm_helpers.stream_and_collect", AsyncMock(side_effect=fake_stream)
            ),
        ):
            out = await llm_helpers.one_shot_completion("hi", use_case="background")
        assert out == "recovered"

    @pytest.mark.asyncio
    async def test_whole_chain_failure_surfaces_one_error(self, isolated_store, monkeypatch):
        from unittest.mock import AsyncMock, patch

        from personalclaw import llm_helpers

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2"})
        uc.save_active_models({"background": ["p1:m1", "p2:m2"]})

        providers = self._providers(
            {"p1:m1": RuntimeError("boom1"), "p2:m2": RuntimeError("boom2")}
        )

        def fake_resolve(use_case, **kw):
            return providers[kw["model_override"]][0]

        async def fake_stream(provider, prompt, **_kw):
            raise providers[provider._ref][1]

        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                side_effect=fake_resolve,
            ),
            patch(
                "personalclaw.llm_helpers.stream_and_collect", AsyncMock(side_effect=fake_stream)
            ),
            pytest.raises(RuntimeError, match="fallback chain failed"),
        ):
            await llm_helpers.one_shot_completion("hi", use_case="background")

    @pytest.mark.asyncio
    async def test_output_contract_error_advances_and_the_last_is_raised(
        self, isolated_store, monkeypatch
    ):
        """A model that answered, but not in the shape asked for, has not served the call: the
        next entry is asked. When none can, the caller gets the last one's contract error, whose
        text it may still salvage."""
        from unittest.mock import AsyncMock, patch

        from personalclaw import llm_helpers
        from personalclaw.guardrails.failure import OutputContractError

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2"})
        uc.save_active_models({"background": ["p1:m1", "p2:m2"]})
        calls: list[str] = []

        def fake_resolve(use_case, **kw):
            from unittest.mock import AsyncMock

            calls.append(kw["model_override"])
            return AsyncMock()

        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                side_effect=fake_resolve,
            ),
            patch(
                "personalclaw.llm_helpers.stream_and_collect",
                AsyncMock(return_value="not json"),
            ),
            pytest.raises(OutputContractError),
        ):
            await llm_helpers.one_shot_completion("hi", use_case="background", output_type=dict)
        assert calls == ["p1:m1", "p2:m2"]

    @pytest.mark.asyncio
    async def test_single_entry_chain_takes_plain_path(self, isolated_store, monkeypatch):
        """A one-entry chain behaves exactly as the single binding always did (no
        wrapper, no advance)."""
        from unittest.mock import AsyncMock, patch

        from personalclaw import llm_helpers

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1"})
        uc.save_active_models({"background": ["p1:m1"]})
        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                return_value=AsyncMock(),
            ) as resolve,
            patch("personalclaw.llm_helpers.stream_and_collect", AsyncMock(return_value="ok")),
        ):
            out = await llm_helpers.one_shot_completion("hi", use_case="background")
        assert out == "ok"
        # plain path: resolved once with NO model_override
        assert resolve.call_count == 1
        assert not resolve.call_args.kwargs.get("model_override")


# ── The same advance for the DIRECT resolve consumers ────────────────────────
# The advance applies in one_shot_completion AND THE DIRECT RESOLVE CONSUMERS.
# Every arm below is discriminating: it fails outright if the advance is deleted from
# the site (the site returns its degraded value / raises instead of the next entry's
# text), and the exclusion arm fails if someone later "unifies" the interactive path
# into the walk.


class _Chunk:
    """One EVENT_TEXT_CHUNK-shaped event."""

    def __init__(self, text: str) -> None:
        from personalclaw.llm.base import EVENT_TEXT_CHUNK

        self.kind = EVENT_TEXT_CHUNK
        self.text = text


class _ScriptedProvider:
    """A provider whose stream is scripted per resolved ref.

    ``script`` is either the text to emit, or an ``Exception`` to raise, or a
    ``(partial_text, Exception)`` pair — emit, then fail mid-stream.
    """

    def __init__(self, ref: str, script) -> None:
        self._ref = ref
        self._script = script
        self.started = False
        self.shutdown_calls = 0

    async def start(self) -> None:
        if isinstance(self._script, Exception) and isinstance(self._script, ConnectionError):
            # A "cannot even start" entry — distinct from one that starts then fails.
            raise self._script
        self.started = True

    async def shutdown(self) -> None:
        self.shutdown_calls += 1

    async def _emit(self):
        script = self._script
        if isinstance(script, tuple):
            text, exc = script
            yield _Chunk(text)
            raise exc
        if isinstance(script, Exception):
            raise script
        yield _Chunk(script)

    def complete(self, _messages):
        return self._emit()

    def stream(self, _prompt):
        return self._emit()


def _scripted_resolver(scripts: dict[str, object], calls: list[str]):
    """A ``resolve_provider_for_use_case`` stand-in keyed by the ref it is given."""

    def fake_resolve(use_case, **kw):
        ref = kw.get("model_override") or ""
        calls.append(ref)
        return _ScriptedProvider(ref, scripts[ref] if ref else scripts["__plain__"])

    return fake_resolve


class TestDirectConsumerAdvance:
    """The non-interactive DIRECT resolve consumers walk the same chain."""

    @pytest.mark.asyncio
    async def test_knowledge_node_advances_past_a_failed_entry0(self, isolated_store, monkeypatch):
        """DISCRIMINATING: without the advance this returns "" (the node's degrade)."""
        from unittest.mock import patch

        from personalclaw.knowledge.pipeline.nodes import _llm

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2"})
        uc.save_active_models({"image_modality": ["p1:m1", "p2:m2"]})
        calls: list[str] = []
        resolver = _scripted_resolver(
            {"p1:m1": RuntimeError("breaker open"), "p2:m2": "recovered"}, calls
        )
        with patch(
            "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
            side_effect=resolver,
        ):
            out = await _llm.complete_text("image_modality", "describe")
        assert out == "recovered"
        assert calls == ["p1:m1", "p2:m2"]  # rebuilt from N+1, once per remaining entry

    @pytest.mark.asyncio
    async def test_knowledge_node_single_entry_chain_takes_plain_path(
        self, isolated_store, monkeypatch
    ):
        """The one-entry rule: today's plain resolve, NO model_override."""
        from unittest.mock import patch

        from personalclaw.knowledge.pipeline.nodes import _llm

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1"})
        uc.save_active_models({"image_modality": ["p1:m1"]})
        calls: list[str] = []
        with patch(
            "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
            side_effect=_scripted_resolver({"__plain__": "plain text"}, calls),
        ):
            out = await _llm.complete_text("image_modality", "describe")
        assert out == "plain text"
        assert calls == [""]  # one resolve, no override

    @pytest.mark.asyncio
    async def test_knowledge_node_whole_chain_failure_hands_back_no_partial_answer(
        self, isolated_store, monkeypatch
    ):
        """An exhausted chain degrades (never raises into the pipeline) and hands back
        nothing: the part of an answer that arrived before its call failed is not the answer,
        and the node stored it as its whole text."""
        from unittest.mock import patch

        from personalclaw.knowledge.pipeline.nodes import _llm

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2"})
        uc.save_active_models({"image_modality": ["p1:m1", "p2:m2"]})
        calls: list[str] = []
        resolver = _scripted_resolver(
            {
                "p1:m1": ("first-half", RuntimeError("dropped")),
                "p2:m2": ("second-half", RuntimeError("dropped too")),
            },
            calls,
        )
        with patch(
            "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
            side_effect=resolver,
        ):
            out = await _llm.complete_text("image_modality", "describe")
        assert calls == ["p1:m1", "p2:m2"]
        assert out == ""

    @pytest.mark.asyncio
    async def test_loop_gate_judge_advances_past_a_failed_entry0(self, isolated_store, monkeypatch):
        """DISCRIMINATING: without the advance this returns "" — a can't-judge that
        stalls a complete stage while a live fallback sits one entry down."""
        from unittest.mock import patch

        from personalclaw.loop import gates

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2"})
        uc.save_active_models({"reasoning": ["p1:m1", "p2:m2"]})
        calls: list[str] = []
        resolver = _scripted_resolver(
            {"p1:m1": ConnectionError("provider down"), "p2:m2": "PASS — criteria met"}, calls
        )
        with patch(
            "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
            side_effect=resolver,
        ):
            out = await gates.judge_verdict("grade this", loop_id="l1")
        assert out == "PASS — criteria met"
        assert gates.verdict_rendered(out) is True
        assert calls == ["p1:m1", "p2:m2"]

    @pytest.mark.asyncio
    async def test_loop_gate_judge_single_entry_chain_takes_plain_path(
        self, isolated_store, monkeypatch
    ):
        from unittest.mock import patch

        from personalclaw.loop import gates

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1"})
        uc.save_active_models({"reasoning": ["p1:m1"]})
        calls: list[str] = []
        with patch(
            "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
            side_effect=_scripted_resolver({"__plain__": "FAIL"}, calls),
        ):
            out = await gates.judge_verdict("grade this", loop_id="l1")
        assert out == "FAIL"
        assert calls == [""]

    @pytest.mark.asyncio
    async def test_interactive_screen_frame_resolve_does_NOT_advance(
        self, isolated_store, monkeypatch
    ):
        """The load-bearing EXCLUSION: the interactive chat turn advances at call-start
        only. A vision describe on a human-watched turn must resolve ONCE and let the
        caller drop the optional annotation, not stack a second provider's timeout.
        DISCRIMINATING in the other direction — it fails if this is ever unified."""
        from unittest.mock import patch

        from personalclaw.dashboard import screen_frames

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2"})
        uc.save_active_models({"image_modality": ["p1:m1", "p2:m2"]})
        calls: list[str] = []
        resolver = _scripted_resolver(
            {"__plain__": RuntimeError("vision provider down"), "p2:m2": "never reached"}, calls
        )
        with (
            patch(
                "personalclaw.providers.provider_bridge.resolve_provider_for_use_case",
                side_effect=resolver,
            ),
            pytest.raises(RuntimeError, match="vision provider down"),
        ):
            await screen_frames._describe_screen_frame(
                "data:image/png;base64,AA==", usage=Attribution(source="chat")
            )
        assert calls == [""]  # resolved once, with NO model_override — no chain walk


# ── The PUT accepts ordered chains for every use case ────────────────────────


class TestChainPut:
    @pytest.fixture
    def client_app(self):
        from aiohttp import web

        from personalclaw.dashboard.handlers.model_registry import (
            api_models_active,
            api_models_active_set,
        )

        app = web.Application()
        app.router.add_get("/api/models/active", api_models_active)
        app.router.add_put("/api/models/active/{use_case}", api_models_active_set)
        return app

    @pytest.mark.asyncio
    async def test_multi_entry_chain_persists_in_order(
        self, isolated_store, client_app, monkeypatch
    ):
        from aiohttp.test_utils import TestClient, TestServer

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1", "p2", "p3"})
        async with TestClient(TestServer(client_app)) as c:
            # The chain is replaced whole, so the write names the revision of the one it read.
            base = (await (await c.get("/api/models/active")).json())["revisions"]["reasoning"]
            resp = await c.put(
                "/api/models/active/reasoning",
                json={"models": ["p1:m1", "p2:m2", "p3:m3"]},
                headers={"If-Match": f'"{base}"'},
            )
            assert resp.status == 200
        assert uc.load_active_models()["reasoning"] == ["p1:m1", "p2:m2", "p3:m3"]

    @pytest.mark.asyncio
    async def test_chain_length_capped(self, isolated_store, client_app, monkeypatch):
        from aiohttp.test_utils import TestClient, TestServer

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1"})
        async with TestClient(TestServer(client_app)) as c:
            resp = await c.put(
                "/api/models/active/reasoning",
                json={"models": [f"p1:m{i}" for i in range(21)]},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_unknown_provider_prefix_still_rejected(
        self, isolated_store, client_app, monkeypatch
    ):
        from aiohttp.test_utils import TestClient, TestServer

        monkeypatch.setattr(uc, "_known_provider_names", lambda: {"p1"})
        async with TestClient(TestServer(client_app)) as c:
            resp = await c.put(
                "/api/models/active/reasoning",
                json={"models": ["p1:m1", "ghost:m2"]},
            )
            assert resp.status == 400
