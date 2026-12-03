"""Tests for the ``subagent_run`` ``cwd`` parameter.

Covers:
- ``validate_cwd`` helper: absolute, exists, realpath, allowlist matching,
  symlink traversal, and the empty default that keeps a spawn in the workspace.
- ``SubagentManager.spawn`` cwd rejection path: invalid cwd returns a done
  ``SubagentInfo`` with an ``error`` and emits a ``rejected_invalid_cwd`` SEL
  event without incrementing the running count.
- ``SubagentManager.spawn`` cwd success path: valid cwd is resolved and
  stored on ``SubagentInfo`` so downstream factories can pick it up.
"""

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from personalclaw.subagent import SubagentManager, validate_cwd

pytestmark = pytest.mark.quick


@pytest.fixture(autouse=True)
def _workspace_of_this_test(tmp_path_factory, monkeypatch):
    """The workspace ``validate_cwd`` always admits, pinned to a folder of this test's own and
    outside its ``tmp_path``: a ``PERSONALCLAW_WORKSPACE`` exported by the developer's shell must
    not decide what is admitted, and no test here may create a folder in it."""
    monkeypatch.setenv("PERSONALCLAW_WORKSPACE", str(tmp_path_factory.mktemp("workspace")))


def _workspace() -> str:
    """The workspace ``validate_cwd`` always admits, resolved the way it resolves it."""
    from personalclaw.config.loader import workspace_root

    return os.path.realpath(workspace_root())


# ---------------------------------------------------------------------------
# validate_cwd helper
# ---------------------------------------------------------------------------


class TestValidateCwd:
    """``validate_cwd`` is the single validation surface for the cwd parameter."""

    def test_empty_cwd_returns_empty_no_error(self) -> None:
        """Empty cwd is the default — allowed without regard to roots."""
        resolved, err = validate_cwd("", ["~/workspace"])
        assert resolved == ""
        assert err == ""

    def test_empty_allowed_roots_admit_the_workspace_only(self, tmp_path: Path) -> None:
        """The default, ``[]``: a folder inside the workspace is admitted, and one outside it is
        refused with the workspace named, so the caller learns where it may work instead."""
        inside = Path(_workspace()) / "cwd-test-project"
        inside.mkdir(parents=True, exist_ok=True)

        resolved, err = validate_cwd(str(inside), [])
        assert (resolved, err) == (os.path.realpath(inside), "")

        resolved, err = validate_cwd(str(tmp_path), [])
        assert resolved == ""
        assert err == (
            f"cwd is not in the workspace ({_workspace()}) or under any allowed root: []. "
            "Add its folder in Settings → Agent defaults → Allowed working directories."
        )

    def test_relative_cwd_rejected(self) -> None:
        """Relative paths are ambiguous and rejected."""
        resolved, err = validate_cwd("relative/path", ["~/workspace"])
        assert resolved == ""
        assert "absolute" in err

    def test_nonexistent_cwd_rejected(self, tmp_path: Path) -> None:
        """Non-existent path is rejected (subprocess.Popen would fail cryptically)."""
        resolved, err = validate_cwd(str(tmp_path / "does-not-exist"), [str(tmp_path)])
        assert resolved == ""
        assert "does not exist" in err or "not a directory" in err

    def test_cwd_that_is_a_file_rejected(self, tmp_path: Path) -> None:
        """A file path is not a valid cwd."""
        f = tmp_path / "file.txt"
        f.write_text("x")
        resolved, err = validate_cwd(str(f), [str(tmp_path)])
        assert resolved == ""
        assert "directory" in err

    def test_valid_cwd_under_allowed_root_accepted(self, tmp_path: Path) -> None:
        """Happy path: valid absolute dir under an allowed root."""
        (tmp_path / "project").mkdir()
        resolved, err = validate_cwd(str(tmp_path / "project"), [str(tmp_path)])
        assert err == ""
        assert resolved == os.path.realpath(str(tmp_path / "project"))

    def test_cwd_outside_allowed_roots_rejected(self, tmp_path: Path) -> None:
        """A valid directory outside the allowlist is rejected."""
        other = tmp_path / "other"
        other.mkdir()
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        resolved, err = validate_cwd(str(other), [str(allowed)])
        assert resolved == ""
        assert "or under any allowed root" in err

    def test_symlink_target_outside_allowlist_rejected(self, tmp_path: Path) -> None:
        """Symlink pointing outside the allowlist is rejected after realpath."""
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        secret = tmp_path / "secret"
        secret.mkdir()
        link = allowed / "link"
        link.symlink_to(secret)
        resolved, err = validate_cwd(str(link), [str(allowed)])
        assert resolved == ""
        assert "or under any allowed root" in err

    def test_symlink_target_inside_allowlist_accepted(self, tmp_path: Path) -> None:
        """Symlink that resolves inside the allowlist is accepted; resolved path is the realpath."""
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        real = allowed / "real"
        real.mkdir()
        link = allowed / "link"
        link.symlink_to(real)
        resolved, err = validate_cwd(str(link), [str(allowed)])
        assert err == ""
        assert resolved == os.path.realpath(str(real))

    def test_tilde_expanded_in_allowed_roots(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``~`` in allowed_roots expands via ``expanduser``."""
        monkeypatch.setenv("HOME", str(tmp_path))
        project = tmp_path / "ws" / "proj"
        project.mkdir(parents=True)
        resolved, err = validate_cwd(str(project), ["~/ws"])
        assert err == ""
        assert resolved == os.path.realpath(str(project))

    def test_tilde_expanded_in_cwd(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``~`` in cwd argument expands via ``expanduser``."""
        monkeypatch.setenv("HOME", str(tmp_path))
        project = tmp_path / "proj"
        project.mkdir()
        resolved, err = validate_cwd("~/proj", [str(tmp_path)])
        assert err == ""
        assert resolved == os.path.realpath(str(project))

    def test_cwd_equals_allowed_root_accepted(self, tmp_path: Path) -> None:
        """Cwd exactly matching an allowed root (not just a subdirectory) is accepted."""
        resolved, err = validate_cwd(str(tmp_path), [str(tmp_path)])
        assert err == ""
        assert resolved == os.path.realpath(str(tmp_path))

    def test_prefix_without_separator_not_treated_as_under_root(
        self,
        tmp_path: Path,
    ) -> None:
        """``/tmp/allow-extra`` must not match root ``/tmp/allow`` (prefix gotcha)."""
        allow = tmp_path / "allow"
        allow.mkdir()
        sibling = tmp_path / "allow-extra"
        sibling.mkdir()
        resolved, err = validate_cwd(str(sibling), [str(allow)])
        assert resolved == ""
        assert "or under any allowed root" in err

    def test_every_unlisted_folder_gets_the_one_refusal(self, tmp_path: Path) -> None:
        """A folder outside the workspace and every allowed root is refused before anything
        reads it: one made and one never made get the same refusal, word for word."""
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        made = tmp_path / "made"
        made.mkdir()
        never_made = tmp_path / "never-made"
        refusals = {validate_cwd(str(folder), [str(allowed)]) for folder in (made, never_made)}
        assert refusals == {
            (
                "",
                f"cwd is not in the workspace ({_workspace()}) or under any allowed root: "
                f"{[str(allowed)]}. Add its folder in Settings → Agent defaults → Allowed "
                "working directories.",
            )
        }

    def test_a_listed_folder_that_is_no_directory_still_says_so(self, tmp_path: Path) -> None:
        """Inside an allowed root, a folder that is not a directory is refused for that."""
        resolved, err = validate_cwd(str(tmp_path / "never-made"), [str(tmp_path)])
        assert (resolved, err) == ("", "cwd does not exist or is not a directory")


@pytest.mark.parametrize(
    ("folder", "root", "admitted"),
    [
        pytest.param("allow", "allow", True, id="the root itself"),
        pytest.param("allow/child", "allow", True, id="a folder below the root"),
        pytest.param("allow-extra", "allow", False, id="a sibling sharing the root's prefix"),
    ],
)
def test_a_folder_is_in_a_root_when_it_is_the_root_or_below_it(
    tmp_path: Path, folder: str, root: str, admitted: bool
) -> None:
    """The one check that decides whether a folder is in an allowed root: the root itself and a
    folder below it are, a sibling whose name only starts with the root's is not."""
    for name in ("allow/child", "allow-extra"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    resolved, err = validate_cwd(str(tmp_path / folder), [str(tmp_path / root)])
    assert (resolved != "", err == "") == (admitted, admitted), err
    if admitted:
        assert resolved == os.path.realpath(tmp_path / folder)


def test_a_root_of_the_filesystem_admits_that_folder_alone() -> None:
    """A root of `/` admits `/` and no folder below it, as the check always has: the root's own
    name ends in the separator a folder below it would start with."""
    assert validate_cwd("/", ["/"]) == ("/", "")
    resolved, err = validate_cwd(os.path.realpath(os.sep + "tmp"), ["/"])
    assert resolved == "" and "or under any allowed root" in err


# ---------------------------------------------------------------------------
# SubagentManager.spawn integration — cwd is threaded onto SubagentInfo
# ---------------------------------------------------------------------------


def _mock_sessions() -> MagicMock:
    """Minimal mock so ``spawn()`` can run without touching real providers."""
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_or_create = MagicMock()
    sessions.release = MagicMock()
    sessions.reset = MagicMock()
    sessions.record_success = MagicMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_approval_policy = MagicMock(return_value="")
    return sessions


def _mock_ctx_builder_auto_spawn() -> MagicMock:
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = True
    return ctx


@contextlib.contextmanager
def _only_the_cwd_gate_can_fire() -> Iterator[None]:
    """Neutralise every refusal gate ``spawn`` consults BEFORE the cwd check.

    The memory, incident and budget gates each return a done ``SubagentInfo``
    whose ``error`` begins ``"spawn refused: "``, leave ``_running_count``
    untouched, and log a *different* SEL outcome. So a cwd test that identifies
    its subject by that shared prefix cannot tell which gate answered, and an
    ambient incident flag or an exhausted day budget makes it report a missing
    ``rejected_invalid_cwd`` row for a refusal that never reached the cwd check —
    a failure indistinguishable from "the guard refuses but stopped auditing".
    Making the precondition explicit is what keeps the subject unambiguous, and
    it holds if a fourth gate is ever added ahead of the cwd check.
    """
    from personalclaw.guardrails.budgets import Budget

    with (
        patch(
            "personalclaw.subagent_admission.check_memory_available", return_value=(True, 1024.0)
        ),
        patch("personalclaw.guardrails.incident.incident_active", return_value=False),
        # Unlimited short-circuits the gate before it meters spend, so this also
        # keeps the test off the real home's ``spend.json``.
        patch("personalclaw.guardrails.budgets.budget_from_config", return_value=Budget()),
    ):
        yield


class TestSpawnCwd:
    """``SubagentManager.spawn`` correctly validates and stores cwd."""

    @pytest.mark.asyncio
    async def test_spawn_without_cwd_leaves_field_empty(self) -> None:
        """Omitting cwd stores an empty string (subagent runs in the default sandbox)."""
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        with patch("personalclaw.subagent.Stats"), patch("personalclaw.subagent.sel"):
            info = manager.spawn("t")
        assert info is not None
        assert info.cwd == ""

    @pytest.mark.asyncio
    async def test_spawn_with_valid_cwd_stores_resolved_path(
        self,
        tmp_path: Path,
    ) -> None:
        """Happy path: valid cwd is resolved and stored on SubagentInfo."""
        project = tmp_path / "project"
        project.mkdir()

        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        mock_cfg = MagicMock()
        mock_cfg.agent.spawn_min_memory_gb = 0
        mock_cfg.agent.subagent_cwd_allowed_roots = [str(tmp_path)]
        with (
            patch("personalclaw.subagent.Stats"),
            patch("personalclaw.subagent.sel"),
            patch("personalclaw.subagent_admission.AppConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd=str(project))

        assert info is not None
        assert info.error == ""
        assert info.cwd == os.path.realpath(str(project))

    @pytest.mark.asyncio
    async def test_spawn_with_invalid_cwd_rejects_and_emits_sel(
        self,
        tmp_path: Path,
    ) -> None:
        """Invalid cwd returns a done SubagentInfo with error and emits rejected_invalid_cwd SEL.

        The rejection happens before the running count is incremented, so
        running_count is unchanged.

        Identified by the gate's own outcome and its own reason text, never by the
        ``"spawn refused: "`` prefix three earlier gates share — see
        ``_only_the_cwd_gate_can_fire``.
        """
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        running_before = manager._running_count
        allowed_roots = [str(tmp_path / "allowed")]
        mock_cfg = MagicMock()
        # A real float so a lapse in the helper reds on the memory gate's own message
        # rather than on formatting a MagicMock.
        mock_cfg.agent.spawn_min_memory_gb = 4.0
        mock_cfg.agent.subagent_cwd_allowed_roots = allowed_roots
        (tmp_path / "allowed").mkdir()

        sel_mock = MagicMock()
        with (
            _only_the_cwd_gate_can_fire(),
            patch("personalclaw.subagent.Stats"),
            patch("personalclaw.subagent.sel", return_value=sel_mock),
            patch("personalclaw.subagent_admission.sel", return_value=sel_mock),
            patch("personalclaw.subagent_admission.AppConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd="/etc")

        # The SEL outcome IS the subject: one row, and the cwd gate's row. Asserting
        # the whole list rather than a filtered count means an earlier gate answering
        # reds by naming itself instead of reporting a missing audit row.
        assert [c.kwargs.get("outcome") for c in sel_mock.log_tool_invocation.call_args_list] == [
            "rejected_invalid_cwd"
        ]
        assert "cwd" in sel_mock.log_tool_invocation.call_args_list[0].kwargs["metadata"]
        assert info is not None
        assert info.done is True
        assert info.error == (
            f"spawn refused: cwd is not in the workspace ({_workspace()}) or under any allowed "
            f"root: {allowed_roots}. Add its folder in Settings → Agent defaults → Allowed "
            "working directories."
        )
        assert manager._running_count == running_before

    @pytest.mark.asyncio
    async def test_a_spawn_in_any_unlisted_folder_gets_the_one_refusal(
        self,
        tmp_path: Path,
    ) -> None:
        """The spawn's reply, what the spawn tool answers its caller, is the same for an unlisted
        folder that was made and one never made: the same refusal, the same audit row."""
        allowed_roots = [str(tmp_path / "allowed")]
        (tmp_path / "allowed").mkdir()
        (tmp_path / "made").mkdir()
        mock_cfg = MagicMock()
        mock_cfg.agent.spawn_min_memory_gb = 4.0
        mock_cfg.agent.subagent_cwd_allowed_roots = allowed_roots
        replies = []
        for folder in (tmp_path / "made", tmp_path / "never-made"):
            manager = SubagentManager(
                sessions=_mock_sessions(),
                ctx_builder=_mock_ctx_builder_auto_spawn(),
            )
            sel_mock = MagicMock()
            with (
                _only_the_cwd_gate_can_fire(),
                patch("personalclaw.subagent.Stats"),
                patch("personalclaw.subagent.sel", return_value=sel_mock),
                patch("personalclaw.subagent_admission.sel", return_value=sel_mock),
                patch("personalclaw.subagent_admission.AppConfig.load", return_value=mock_cfg),
            ):
                info = manager.spawn("t", cwd=str(folder))
            assert info is not None
            row = sel_mock.log_tool_invocation.call_args_list[0].kwargs
            replies.append((info.done, info.error, row["outcome"], row["metadata"]["reason"]))
        refusal = (
            f"cwd is not in the workspace ({_workspace()}) or under any allowed root: "
            f"{allowed_roots}. Add its folder in Settings → Agent defaults → Allowed working "
            "directories."
        )
        assert replies == [(True, f"spawn refused: {refusal}", "rejected_invalid_cwd", refusal)] * 2

    @pytest.mark.asyncio
    async def test_cwd_refusal_survives_every_hostile_earlier_gate(
        self,
        tmp_path: Path,
    ) -> None:
        """Negative control for the test above (#3425).

        Makes all three earlier gates hostile at the ambient layer — low memory,
        incident mode active, day budget exceeded — which is the state that used to
        make the cwd test red with ``assert 0 == 1`` for a missing audit row. The
        precondition helper must still leave the cwd gate as the only one that can
        answer; if it stops neutralising any one of the three, this reds and the
        outcome list names the gate that answered instead.
        """
        from personalclaw.guardrails.budgets import Budget, BudgetVerdict

        hostile_meter = MagicMock()
        hostile_meter.check_day = MagicMock(
            return_value=(BudgetVerdict.EXCEEDED, "day token budget exceeded (9/1)")
        )
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        mock_cfg = MagicMock()
        mock_cfg.agent.spawn_min_memory_gb = 4.0
        mock_cfg.agent.subagent_cwd_allowed_roots = [str(tmp_path / "allowed")]
        (tmp_path / "allowed").mkdir()

        sel_mock = MagicMock()
        with (
            patch(
                "personalclaw.subagent_admission.check_memory_available", return_value=(False, 0.1)
            ),
            patch("personalclaw.guardrails.incident.incident_active", return_value=True),
            patch(
                "personalclaw.guardrails.budgets.budget_from_config",
                return_value=Budget(max_tokens=1),
            ),
            patch("personalclaw.guardrails.budgets.get_meter", return_value=hostile_meter),
            _only_the_cwd_gate_can_fire(),
            patch("personalclaw.subagent.Stats"),
            patch("personalclaw.subagent.sel", return_value=sel_mock),
            patch("personalclaw.subagent_admission.sel", return_value=sel_mock),
            patch("personalclaw.subagent_admission.AppConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd="/etc")

        assert [c.kwargs.get("outcome") for c in sel_mock.log_tool_invocation.call_args_list] == [
            "rejected_invalid_cwd"
        ]
        assert info is not None
        assert info.error.startswith("spawn refused: cwd is not in the workspace")

    @pytest.mark.asyncio
    async def test_spawn_with_the_empty_default_works_in_the_workspace_only(
        self,
        tmp_path: Path,
    ) -> None:
        """The default ``[]`` adds no folder: a cwd in the workspace is taken, one outside is
        refused. Nothing but the owner's own addition widens where a subagent can work."""
        outside = tmp_path / "project"
        outside.mkdir()
        inside = Path(_workspace()) / "project"
        inside.mkdir()
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        mock_cfg = MagicMock()
        mock_cfg.agent.spawn_min_memory_gb = 0
        mock_cfg.agent.subagent_cwd_allowed_roots = []
        with (
            patch("personalclaw.subagent.Stats"),
            patch("personalclaw.subagent.sel"),
            patch("personalclaw.subagent_admission.AppConfig.load", return_value=mock_cfg),
        ):
            refused = manager.spawn("t", cwd=str(outside))
            taken = manager.spawn("t", cwd=str(inside))
        assert refused is not None and refused.done is True
        assert refused.error.startswith("spawn refused: cwd is not in the workspace")
        assert taken is not None and not taken.error, taken.error
        assert taken.cwd == os.path.realpath(inside)

    @pytest.mark.asyncio
    async def test_spawn_at_capacity_queues_cwd_for_dequeue(
        self,
        tmp_path: Path,
    ) -> None:
        """When the pool is at capacity, the resolved cwd must survive the queue.

        The queued spawn carries its FULL parameter set on the addressable
        ``SubagentInfo`` itself (including the resolved cwd), so dequeue re-spawns in
        the requested directory rather than the default sandbox.
        """
        project = tmp_path / "project"
        project.mkdir()
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        # Force capacity: running_count already at max
        manager._running_count = manager._max_concurrent
        mock_cfg = MagicMock()
        mock_cfg.agent.spawn_min_memory_gb = 0
        mock_cfg.agent.subagent_cwd_allowed_roots = [str(tmp_path)]
        with (
            patch("personalclaw.subagent.Stats"),
            patch("personalclaw.subagent.sel"),
            patch("personalclaw.subagent_admission.AppConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd=str(project))

        assert info is not None
        assert info.queued is True, "spawn at capacity should have been queued"
        assert not info.id.startswith("q"), "C1.2: queued spawn gets a real, not placeholder, id"
        # Queue must carry the resolved cwd so dequeue can re-spawn correctly.
        assert len(manager._queue) == 1
        queued = manager._queue[0]
        assert queued is info
        assert queued.cwd == os.path.realpath(str(project))

    @pytest.mark.asyncio
    async def test_spawn_fails_closed_when_config_load_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """If AppConfig.load raises, a cwd outside the workspace is refused (fail-closed).

        With the config unreadable, no folder the owner may have added counts: the spawn keeps
        to the workspace, which a project folder under ``tmp_path`` is not.

        🪤 THE BUDGET GUARD NOW REFUSES THE SAME CAUSE, AND IT RUNS FIRST (#3458). It reads
        the same ``AppConfig.load`` this patch breaks, and an unverifiable spend ceiling is
        also a spawn refusal — so without holding that axis constant this test would pass
        on the *other* guard's message and stop saying anything about ``cwd`` at all. The
        budget half is asserted on its own in ``test_budget_ceiling_unverified.py``; here it
        is pinned to a readable unlimited ceiling so the cwd axis is the only one moving.
        """
        from personalclaw.guardrails.budgets import Budget

        project = tmp_path / "project"
        project.mkdir()
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        load_mock = patch(
            "personalclaw.subagent_admission.AppConfig.load",
            side_effect=OSError("config unreadable"),
        )
        budget_ok = patch(
            "personalclaw.guardrails.budgets.budget_from_config",
            lambda: Budget(),
        )
        with (
            patch("personalclaw.subagent.Stats"),
            patch("personalclaw.subagent.sel"),
            budget_ok,
            load_mock,
        ):
            info = manager.spawn("t", cwd=str(project))

        assert info is not None
        assert info.done is True
        assert info.error.startswith("spawn refused: cwd is not in the workspace")
