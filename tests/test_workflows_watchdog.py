"""The watchdog — crash recovery, orphan reaping, and retention.

Everything here is about what happens ACROSS process lifetimes, which is the part a
controller cannot cover: after a restart no run has a controller, so a run left in
RUNNING sits there forever and a user reads that as "still working" while nothing is.

Retention gets the strictest tests in this file because it is the only destructive path
here. `run_id` reaches the sweep from a stored row, and a row is not a trust
boundary — a `..`-shaped id must delete nothing.
"""

from __future__ import annotations

import asyncio

import pytest

from personalclaw.workflows import store
from personalclaw.workflows.coalescer import BATCH_EVENT
from personalclaw.workflows.controller import EngineServices, RunController
from personalclaw.workflows.models import (
    InstanceState,
    NodeInstance,
    RunStatus,
    WorkflowRun,
)
from personalclaw.workflows.watchdog import (
    WorkflowWatchdog,
    _sweep_run_dir,
    prune_runs,
    registry_key,
)

pytestmark = [pytest.mark.anyio, pytest.mark.deep]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("personalclaw.workflows.store.config_dir", lambda: home)
    return home


SPEC = {
    "name": "wd",
    "root": {
        "kind": "sequence",
        "id": "s",
        "children": [
            {"kind": "transform", "id": "a", "config": {"expr": "1"}},
            {"kind": "transform", "id": "b", "config": {"expr": "2"}},
        ],
    },
}


def _run(status=RunStatus.RUNNING, spec=SPEC, **kw) -> WorkflowRun:
    run = store.create(
        WorkflowRun(id="", workflow_name=spec.get("name", "wd"), status=status, **kw)
    )
    store.write_spec(run.id, spec)
    store.save(run)
    return run


class TestRegistryKey:
    def test_the_key_mirrors_the_loop_convention(self) -> None:
        assert registry_key("abc123") == "workflow:abc123"


class TestAdoption:
    async def test_a_running_run_with_no_controller_is_adopted(self) -> None:
        """After a restart every live run is in exactly this state."""
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert wd.controller(run.id) is not None
        await wd.stop()

    async def test_an_adopted_run_is_driven_to_completion(self) -> None:
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        controller = wd.controller(run.id)
        assert await controller.run_to_completion(timeout=20) == RunStatus.COMPLETE
        await wd.stop()

    async def test_a_run_is_never_adopted_twice(self) -> None:
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        first = wd.controller(run.id)
        await wd._poll_once()
        assert wd.controller(run.id) is first
        await wd.stop()

    async def test_an_externally_registered_controller_is_not_re_adopted(self) -> None:
        """A chat tool that starts a run owns its controller; the watchdog must not build
        a second one and put two writers on the journal."""
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        mine = RunController(run, SPEC, services=EngineServices())
        wd.register(mine)
        await wd._poll_once()
        assert wd.controller(run.id) is mine
        await wd.stop()

    async def test_a_run_with_an_unreadable_spec_fails_loudly(self) -> None:
        run = _run()
        (store.run_dir(run.id) / "spec.json").unlink()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        saved = store.get(run.id)
        assert saved.status == RunStatus.FAILED
        assert "spec" in saved.error_message
        await wd.stop()

    async def test_a_finished_controller_is_dropped_from_the_registry(self) -> None:
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        await wd.controller(run.id).run_to_completion(timeout=20)
        await wd._poll_once()
        assert wd.controller(run.id) is None
        await wd.stop()


class TestOrphanReaping:
    async def test_a_run_whose_work_finished_but_status_did_not_is_reaped(self) -> None:
        """The process died between the last node and the terminal write."""
        run = _run()
        store.write_state(
            run.id,
            {
                "root.children[0]": NodeInstance("root.children[0]", InstanceState.DONE),
                "root.children[1]": NodeInstance("root.children[1]", InstanceState.DONE),
            },
        )
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert store.get(run.id).status == RunStatus.COMPLETE
        assert wd.controller(run.id) is None  # reaped, not adopted
        await wd.stop()

    async def test_a_failed_terminal_state_reaps_to_failed(self) -> None:
        run = _run()
        store.write_state(
            run.id,
            {
                "root.children[0]": NodeInstance("root.children[0]", InstanceState.DONE),
                "root.children[1]": NodeInstance("root.children[1]", InstanceState.FAILED),
            },
        )
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert store.get(run.id).status == RunStatus.FAILED
        await wd.stop()

    async def test_a_partially_complete_run_is_adopted_not_reaped(self) -> None:
        """Reaping mid-flight work would discard the remaining nodes."""
        run = _run()
        store.write_state(
            run.id,
            {"root.children[0]": NodeInstance("root.children[0]", InstanceState.DONE)},
        )
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert wd.controller(run.id) is not None
        await wd.stop()

    async def test_an_adopted_run_resumes_without_re_running_finished_work(self) -> None:
        """The whole point of adoption: a restart must not redo completed nodes, and an
        earlier node's output has to survive into a later node's bindings."""
        spec = {
            "name": "wd",
            "root": {
                "kind": "sequence",
                "id": "s",
                "children": [
                    {"kind": "transform", "id": "a", "config": {"expr": "FIRST"}},
                    {"kind": "wait", "id": "pause", "config": {"duration_secs": 1}},
                    {
                        "kind": "transform",
                        "id": "b",
                        "config": {"expr": "saw {{nodes.a.output}}"},
                    },
                ],
            },
        }
        run = _run(spec=spec)
        first = RunController(run, spec, services=EngineServices())
        await first.start()
        for _ in range(40):
            import asyncio as _a

            await _a.sleep(0.1)
            inst = first.instances.get("root.children[1]")
            if inst and inst.state.value == "waiting":
                break
        await first.stop()
        assert first.instances["root.children[0]"].state == InstanceState.DONE

        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        adopted = wd.controller(run.id)
        assert adopted is not None, "the watchdog abandoned a live run"
        assert await adopted.run_to_completion(timeout=30) == RunStatus.COMPLETE
        assert adopted._outputs["b"] == "saw FIRST"
        await wd.stop()

    async def test_a_run_with_no_state_at_all_is_adopted(self) -> None:
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert wd.controller(run.id) is not None
        await wd.stop()


#: One question with no deadline, then one step: a run whose tick loop stops at the question.
ASKS_FIRST = {
    "name": "asks-first",
    "root": {
        "kind": "sequence",
        "id": "s",
        "children": [
            {
                "kind": "gate",
                "id": "approve",
                "config": {"kind": "approval", "prompt": "ok?", "timeout_secs": 0},
            },
            {"kind": "transform", "id": "after", "config": {"expr": "the run carried on"}},
        ],
    },
}


class TestAControllerThatCanNoLongerDriveItsRun:
    """A controller drives its run from a task on the event loop that launched it. One launched on
    a loop that then closed — an agent's tool made its call on a loop of its own — was left with a
    controller that would never move it, which the registry still answered as the run's driver, so
    nothing ever took the run over and it read `running` on its first step for good."""

    async def test_it_is_no_driver_and_the_run_is_taken_over(self) -> None:
        """🔴 Before: the dead controller was the run's driver, and the run never moved again."""
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        # Launched on a loop of its own, which closes as soon as the launch returns.
        await asyncio.to_thread(asyncio.run, wd.launch(run, SPEC))
        assert store.get(run.id).status == RunStatus.RUNNING
        assert wd.controller(run.id) is None, "a controller that cannot move the run is its driver"

        await wd._poll_once()

        adopted = wd.controller(run.id)
        assert adopted is not None, "the run was not taken over"
        assert await adopted.run_to_completion(timeout=20) == RunStatus.COMPLETE
        await wd.stop()

    async def test_the_step_it_had_in_flight_runs_again(self) -> None:
        """The step a gone controller had started was that controller's own task, and went with
        it. Left `running`, nothing would dispatch it again and the run waited on it forever, so a
        resumed run puts it back in the queue at its epoch, its lost attempt uncharged — the same
        a gateway that died mid-step leaves behind. 🔴 Before: the adopted run never moved."""
        # What a controller that died mid-step leaves: the run started, its first step dispatched.
        run = _run(started_at="2026-01-01T00:00:00Z")
        store.write_state(
            run.id,
            {
                "root.children[0]": NodeInstance(
                    "root.children[0]",
                    InstanceState.RUNNING,
                    attempt=1,
                    started_at="2026-01-01T00:00:00Z",
                )
            },
        )
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()

        adopted = wd.controller(run.id)
        assert adopted is not None
        assert await adopted.run_to_completion(timeout=5) == RunStatus.COMPLETE
        assert store.read_state(run.id)["root.children[0]"].attempt == 1
        await wd.stop()

    async def test_a_run_parked_on_a_question_keeps_its_controller(self) -> None:
        """A tick loop that stopped on purpose is no dead one: a run parked on its owner's answer
        keeps the controller her answer restarts, poll after poll, and nothing runs it again."""
        run = _run(spec=ASKS_FIRST)
        wd = WorkflowWatchdog(None, EngineServices())
        parked = await wd.launch(run, ASKS_FIRST)
        assert await parked.wait_for_terminal(timeout=10) == RunStatus.NEEDS_INPUT
        await asyncio.wait_for(asyncio.shield(parked._task), timeout=5)  # type: ignore[arg-type]

        await wd._poll_once()
        await wd._poll_once()

        assert wd.controller(run.id) is parked
        assert store.get(run.id).status == RunStatus.NEEDS_INPUT
        await wd.stop()


class TestStickyCancel:
    async def test_a_cancel_with_no_controller_is_honoured(self) -> None:
        """A cancel issued while the gateway was down must not be lost — and it lands through a
        controller's terminal writer, so it closes what the run still holds (its waits, tokens,
        Inbox rows, approvals, leases). The watchdog writing the row itself closed none of them."""
        run = _run()
        store.request_cancel(run.id)
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        controller = wd.controller(run.id)
        assert controller is not None, "the cancel was not handed to a controller"
        await asyncio.wait_for(controller._terminal.wait(), timeout=5)
        assert store.get(run.id).status == RunStatus.CANCELLED
        assert not store.cancel_requested(run.id)  # intent consumed
        await wd.stop()

    async def test_a_live_controller_cancels_itself(self) -> None:
        """Two writers on one run is the failure mode; the controller owns its own
        terminal write. The watchdog WAKES it, because a controller whose loop has exited — a
        run parked at a gate, a paused one — has no next step to read the intent on."""
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        mine = RunController(run, SPEC, services=EngineServices())
        wd.register(mine)
        store.request_cancel(run.id)
        await wd._poll_once()
        # The watchdog deferred rather than writing the status itself…
        assert store.cancel_requested(run.id)
        # …and the controller it woke wrote it.
        await asyncio.wait_for(mine._terminal.wait(), timeout=5)
        assert store.get(run.id).status == RunStatus.CANCELLED
        await wd.stop()


class TestBootSweep:
    """The one-time boot sweep: decide crash-survivor ISOLATED runs
    honestly by whether their substrate outlived the process, before adoption relaunches
    them. Inline runs are left to adoption (their journal is the recoverable state)."""

    async def test_an_isolated_run_whose_worktree_survived_is_suspended(self, tmp_path) -> None:
        wt = tmp_path / "wt-live"
        wt.mkdir()
        run = _run()
        run.extra["worktree_path"] = str(wt)
        store.save(run)
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        saved = store.get(run.id)
        assert saved.status == RunStatus.PAUSED  # SUSPENDED — resumable
        assert wd.controller(run.id) is None  # swept, not relaunched
        await wd.stop()

    async def test_an_isolated_run_whose_worktree_is_gone_is_cancelled(self, tmp_path) -> None:
        run = _run()
        run.extra["worktree_path"] = str(tmp_path / "wt-gone")  # never created
        store.save(run)
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert store.get(run.id).status == RunStatus.CANCELLED  # zombie, honestly aborted
        await wd.stop()

    async def test_an_inline_run_is_left_to_adoption_not_swept(self) -> None:
        """An inline run's journal is its recoverable state; the sweep must not cancel it —
        adoption resumes it. (A run with no recorded worktree is inline.)"""
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        # Not cancelled by the sweep; adoption picked it up instead.
        assert store.get(run.id).status != RunStatus.CANCELLED
        assert wd.controller(run.id) is not None
        await wd.stop()

    async def test_the_sweep_runs_only_once(self, tmp_path) -> None:
        """A controller-less RUNNING isolated run on a LATER poll is a genuinely new run,
        not a stale one — sweeping again would abort live work."""
        wt = tmp_path / "wt2"
        wt.mkdir()
        run = _run()
        run.extra["worktree_path"] = str(wt)
        store.save(run)
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert store.get(run.id).status == RunStatus.PAUSED
        # A second isolated run appears after boot; the sweep already ran, so it is not
        # swept — it is adopted/handled as a live run.
        assert wd._swept is True
        await wd.stop()

    async def test_a_run_with_a_live_controller_is_never_swept(self, tmp_path) -> None:
        wt = tmp_path / "wt3"
        wt.mkdir()
        run = _run()
        run.extra["worktree_path"] = str(wt)
        store.save(run)
        wd = WorkflowWatchdog(None, EngineServices())
        mine = RunController(run, SPEC, services=EngineServices())
        wd.register(mine)
        await wd._poll_once()
        # A live controller owns the run — the sweep leaves its status alone.
        assert store.get(run.id).status == RunStatus.RUNNING
        await wd.stop()

    async def test_a_terminal_run_is_left_untouched(self, tmp_path) -> None:
        wt = tmp_path / "wt4"
        wt.mkdir()
        run = _run(status=RunStatus.COMPLETE)
        run.extra["worktree_path"] = str(wt)
        store.save(run)
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        assert store.get(run.id).status == RunStatus.COMPLETE
        await wd.stop()


class TestPublisher:
    async def test_events_reach_the_per_run_sse_key(self) -> None:
        published: list[tuple[str, str, dict]] = []

        class _Registry:
            def publish(self, key, event, data):
                published.append((key, event, data))

        class _State:
            def workflow_sse(self):
                return _Registry()

        run = _run()
        wd = WorkflowWatchdog(_State(), EngineServices())
        controller = await wd.launch(run, SPEC)
        await controller.run_to_completion(timeout=20)
        await wd.stop()  # flushes any window still open, so nothing is stranded
        assert published
        assert all(k == f"workflow:{run.id}" for k, _, _ in published)
        # Node events are COALESCED, so they may arrive inside a
        # `workflow_batch` envelope. Unwrap before asserting: the claim is that the event
        # reaches the run's key, not that the transport declined to batch it.
        names = set()
        for _key, event, data in published:
            if event == BATCH_EVENT:
                names.update(m["event"] for m in data["events"])
            else:
                names.add(event)
        assert "workflow_node_done" in names

    async def test_a_broken_sse_registry_cannot_kill_a_run(self) -> None:
        class _State:
            def workflow_sse(self):
                raise RuntimeError("sse is down")

        run = _run()
        wd = WorkflowWatchdog(_State(), EngineServices())
        controller = await wd.launch(run, SPEC)
        assert await controller.run_to_completion(timeout=20) == RunStatus.COMPLETE
        await wd.stop()

    async def test_a_run_that_outlasts_the_waiting_window_on_a_bare_state_still_completes(
        self, monkeypatch
    ) -> None:
        """The test above, on a machine slow enough for the run to outlast the waiting list's
        window: its status rang the list (`waiting.changed`), and the window's ring then ran on the
        loop against this state, which has no socket to send on. That raised into the loop and
        failed the test on test-macos (1) (#5294's run 40066560415, #3905). A window of 0 s makes
        every run outlast it."""
        from personalclaw import waiting

        monkeypatch.setattr(waiting, "WINDOW_SECS", 0.0)

        class _State:
            def workflow_sse(self):
                raise RuntimeError("sse is down")

        run = _run()
        wd = WorkflowWatchdog(_State(), EngineServices())
        controller = await wd.launch(run, SPEC)
        assert await controller.run_to_completion(timeout=20) == RunStatus.COMPLETE
        await wd.stop()

    async def test_a_run_update_tells_every_open_page_to_reread_the_runs(self, monkeypatch) -> None:
        """A run starting or ending reaches the dashboard socket as the run list's refresh hint.

        Asserted at the SOCKET, through the real dashboard translator, because the fake this
        replaces could not see the defect. The signal was handed to `_broadcast` as
        `{"type": "workflow_run_update", "run_id": …}`, and `_broadcast` reads `_type`, so it went
        out as a `notification` frame: the bell, the Notifications page and Home re-read their
        notifications on every run update, and no page read it as a run changing. Mission
        Control's Working lane kept a finished run's card until a reload (#3698's "left undone").
        """
        import json

        from personalclaw.dashboard.state import DashboardState

        class _Socket:
            closed = False

            def __init__(self) -> None:
                self.frames: list[dict] = []

            def send_str(self, msg: str):
                self.frames.append(json.loads(msg))

                async def _sent():
                    return None

                return _sent()

        class _Registry:
            def publish(self, *a):
                pass

        owner = _Socket()
        state = DashboardState.__new__(DashboardState)
        state._ws_clients = [owner]
        state._ws_app = {}
        state._ws_scope = {}
        state._ws_release = {}
        state._ws_here = {}
        state._notification_log = []
        state._sessions = {}
        state._pending_approvals = {}
        state.conversation_log = None
        state.workflow_sse = lambda: _Registry()  # type: ignore[method-assign]
        monkeypatch.setattr(
            DashboardState, "_schedule_ws_send", lambda self, coro: (coro.close(), True)[1]
        )

        run = _run()
        wd = WorkflowWatchdog(state, EngineServices())
        controller = await wd.launch(run, SPEC)
        await controller.run_to_completion(timeout=20)
        await wd.stop()

        assert owner.frames, "a run started and finished and no open page was told"
        assert [f["type"] for f in owner.frames if f["type"] == "notification"] == []
        assert all(
            f == {"type": "refresh", "data": {"kinds": ["workflow_runs"]}} for f in owner.frames
        )


class TestLoopHubAdoption:
    """`keys_equivalent` at its adoption call site.

    The helper existed with ZERO callers, so nothing adopted anything. During coexistence a
    legacy loop can run as a template: the cockpit subscribes on `loop:<id>` while the engine
    publishes on `workflow:<run_id>`. Those name the same container, and the frontend already
    matches all three key forms — but nothing published to the loop hub, so the match had
    nothing to match. The stream connects, the cockpit renders, no update ever arrives, and
    there is no error to see. Absence IS the failure.
    """

    async def test_a_watching_loop_cockpit_receives_the_runs_events(self) -> None:
        from personalclaw.dashboard.sse import SseRegistry

        loop_registry = SseRegistry()

        class _State:
            def workflow_sse(self):
                class R:
                    def publish(self, *a):
                        pass

                return R()

            def loop_sse(self):
                return loop_registry

        run = _run()
        # A cockpit is ALREADY watching this container as a loop — `hub()` creates and
        # subscribes, which is what a live cockpit's SSE connection does.
        hub = loop_registry.hub(f"loop:{run.id}")
        received: list[str] = []
        hub.publish = lambda event, data: received.append(event)  # type: ignore[method-assign]

        wd = WorkflowWatchdog(_State(), EngineServices())
        controller = await wd.launch(run, SPEC)
        await controller.run_to_completion(timeout=20)
        await wd.stop()
        assert received, "a watching loop cockpit received nothing — the adoption is inert"

    async def test_the_mirror_does_NOT_resurrect_an_unwatched_loop_hub(self) -> None:
        """`peek`, never `hub`. Creating one would leak a hub per workflow run and resurrect a
        stream for a container nobody is watching."""
        from personalclaw.dashboard.sse import SseRegistry

        loop_registry = SseRegistry()

        class _State:
            def workflow_sse(self):
                class R:
                    def publish(self, *a):
                        pass

                return R()

            def loop_sse(self):
                return loop_registry

        run = _run()
        wd = WorkflowWatchdog(_State(), EngineServices())
        controller = await wd.launch(run, SPEC)
        await controller.run_to_completion(timeout=20)
        await wd.stop()
        assert loop_registry.peek(f"loop:{run.id}") is None

    async def test_the_mirror_is_gated_by_keys_equivalent(self) -> None:
        """The guard is the helper itself, in ONE place, so a future change to either key scheme
        cannot silently start mirroring onto an unrelated hub."""
        import inspect

        from personalclaw.workflows.watchdog import WorkflowWatchdog as W

        source = inspect.getsource(W._publish_to_equivalent_loop_hub)
        assert "keys_equivalent" in source
        assert ".peek(" in source and ".hub(" not in source

    async def test_a_broken_loop_registry_cannot_kill_a_run(self) -> None:
        """The mirror is a convenience for a surface that may not be open. Losing a run to it
        would be strictly worse than losing the mirror."""

        class _State:
            def workflow_sse(self):
                class R:
                    def publish(self, *a):
                        pass

                return R()

            def loop_sse(self):
                raise RuntimeError("loop sse is down")

        run = _run()
        wd = WorkflowWatchdog(_State(), EngineServices())
        controller = await wd.launch(run, SPEC)
        assert await controller.run_to_completion(timeout=20) == RunStatus.COMPLETE
        await wd.stop()


class TestRetention:
    async def test_old_terminal_runs_are_pruned_oldest_first(self) -> None:
        for i in range(5):
            r = store.create(
                WorkflowRun(
                    id="",
                    workflow_name="keeper",
                    status=RunStatus.COMPLETE,
                    created_at=f"2026-01-0{i + 1}T00:00:00Z",
                )
            )
            store.save(r)
        assert await prune_runs("keeper", keep=2) == 3
        remaining, total = store.list_runs(workflow_name="keeper")
        assert total == 2
        # Newest survive.
        assert {r.created_at for r in remaining} == {"2026-01-05T00:00:00Z", "2026-01-04T00:00:00Z"}

    async def test_a_pinned_run_is_never_pruned(self) -> None:
        for i in range(4):
            r = store.create(
                WorkflowRun(
                    id="",
                    workflow_name="pin",
                    status=RunStatus.COMPLETE,
                    pinned=(i == 0),
                    created_at=f"2026-01-0{i + 1}T00:00:00Z",
                )
            )
            store.save(r)
        await prune_runs("pin", keep=1)
        remaining, _ = store.list_runs(workflow_name="pin")
        assert any(r.pinned for r in remaining)

    async def test_a_still_running_run_is_never_pruned(self) -> None:
        for i in range(4):
            r = store.create(
                WorkflowRun(
                    id="",
                    workflow_name="live",
                    status=RunStatus.RUNNING if i == 0 else RunStatus.COMPLETE,
                    created_at=f"2026-01-0{i + 1}T00:00:00Z",
                )
            )
            store.save(r)
        await prune_runs("live", keep=1)
        remaining, _ = store.list_runs(workflow_name="live")
        assert any(r.status == RunStatus.RUNNING for r in remaining)

    async def test_pruning_under_the_cap_is_a_no_op(self) -> None:
        r = store.create(WorkflowRun(id="", workflow_name="few", status=RunStatus.COMPLETE))
        store.save(r)
        assert await prune_runs("few", keep=10) == 0

    async def test_the_directory_goes_before_the_row(self) -> None:
        """Deleting the row first would orphan megabytes of journal with nothing left to
        find it by."""
        for i in range(3):
            r = store.create(
                WorkflowRun(
                    id="",
                    workflow_name="dirs",
                    status=RunStatus.COMPLETE,
                    created_at=f"2026-01-0{i + 1}T00:00:00Z",
                )
            )
            store.save(r)
            store.write_spec(r.id, SPEC)
        dirs_before = {p.name for p in store.runs_root().iterdir() if p.is_dir()}
        await prune_runs("dirs", keep=1)
        dirs_after = {p.name for p in store.runs_root().iterdir() if p.is_dir()}
        rows, _ = store.list_runs(workflow_name="dirs")
        assert len(dirs_after) == 1
        assert {r.id for r in rows} == dirs_after
        assert len(dirs_before) == 3


class TestSweepContainment:
    """The only destructive path here. A stored row is not a trust boundary."""

    def test_a_traversal_id_deletes_nothing(self, tmp_path) -> None:
        sentinel = store.runs_root().parent / "MUST_SURVIVE.txt"
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text("do not delete me")
        for bad in ("..", "../..", "../MUST_SURVIVE.txt", "/etc", "../../../"):
            assert _sweep_run_dir(bad) is False, bad
        assert sentinel.exists()
        assert sentinel.read_text() == "do not delete me"

    def test_the_runs_root_itself_is_refused(self) -> None:
        store.runs_root().mkdir(parents=True, exist_ok=True)
        assert _sweep_run_dir(".") is False
        assert store.runs_root().exists()

    def test_a_legitimate_run_dir_is_swept(self) -> None:
        run = store.create(WorkflowRun(id="", workflow_name="ok"))
        store.write_spec(run.id, SPEC)
        assert store.run_dir(run.id).exists()
        assert _sweep_run_dir(run.id) is True
        assert not store.run_dir(run.id).exists()

    def test_an_absent_dir_is_reported_as_swept(self) -> None:
        """Idempotence: a retried prune after a partial failure must not stall."""
        assert _sweep_run_dir("never-existed") is True


class TestLifecycle:
    async def test_start_and_stop_are_idempotent(self) -> None:
        wd = WorkflowWatchdog(None, EngineServices())
        wd.start()
        wd.start()
        await wd.stop()
        await wd.stop()

    async def test_stop_halts_every_adopted_controller(self) -> None:
        run = _run()
        wd = WorkflowWatchdog(None, EngineServices())
        await wd._poll_once()
        await wd.stop()
        assert wd.controller(run.id) is None
