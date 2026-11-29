"""The loops' auto-nudge, wired as the gateway starts (row 87, moved out of gateway.py).

:class:`GatewayAutonudge` holds ``_init_autonudge``: it starts the auto-nudge service
(:mod:`personalclaw.triggers.nudge`, feature-flagged) and hands it the gateway's ``_fire``, which
injects a cycle's message into the chat a loop is bound to, and its ``_observer``. With it are the
pieces only it reads: the row a cycle starts with, the cycle's message, a nudged turn's time
limit and the re-prompt cap.

A mixin of :class:`personalclaw.gateway.GatewayOrchestrator`, moved verbatim, so the nudge reads
the gateway's own state (``dashboard_state``, ``autonudge_svc``, the watchdogs, the session tasks)
as it did, and logs under the gateway's name, as it did. Nothing here imports the gateway.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from personalclaw.config import loader as config_loader
from personalclaw.constants import CHAT_TURN_IDLE_LIMIT
from personalclaw.dashboard import turn_deadline
from personalclaw.dashboard.handlers.autonudge import render_nudge_message
from personalclaw.triggers.nudge import (
    AutoNudgeService,
    NudgeLoop,
)
from personalclaw.triggers.nudge import enabled as autonudge_enabled

#: The gateway's own log: the nudge logs as it did there.
logger = logging.getLogger("personalclaw.gateway")


def config_dir() -> Path:
    """The active home, re-resolved per call, as :func:`personalclaw.gateway.config_dir` is."""
    return config_loader.config_dir()


#: The row a loop's cycle starts its turn with: a ``nudge`` row, shown as one.
_NUDGE_ROW = ("nudge", "msg msg-nudge")


def _cycle_message(session: Any, msg: str, cycle: int) -> str:
    """Cycle *cycle*'s message to a chat its autonudge drives, built once the cycle is delivered:
    its words, numbered, and for a loop's worker the owner's steer the gateway hands over with
    them (``loop.manager.steer_message``). The steer is part of the message itself, so a re-prompt
    on a fresh session, which sends this message again, carries it too; the worker never reads or
    deletes the steer's file."""
    tagged = f"[auto-nudge cycle {cycle}]\n{msg}"
    if getattr(session, "_app", "") != "loop":
        return tagged
    from personalclaw.loop.manager import steer_message

    steer = steer_message(session.key)
    return f"{tagged}\n\n{steer}" if steer else tagged


# How long a single autonudge-driven goal loop turn may show no work before it is stopped
# (`turn_deadline`). Loop cycles run long (subagent fan-out, 15-20 min), so this is generous —
# it only fires to free a genuinely-wedged turn (e.g. an ACP turn that hung and never emitted
# turn-end). The same number as the watchdog's own cap on a turn (_MAX_TURN_SECS).
_NUDGE_TURN_TIMEOUT = 1800.0

# A loop cycle's deliverable is its finding file (`loop.files.finding_file`: a stage worker's
# findings/cycle_NNN.json, a task worker's findings/task_<id>_NNN.json). Some ACP worker agents
# (notably claude-code) end their turn after the "orient" phase — reading status/brief/findings
# and DESCRIBING a plan — without invoking any write tool, because the agent self-paces a single
# prompt to end_turn once it stops emitting. When a loop worker turn ends with no new finding and
# (for a task worker) its task not done, re-prompt the SAME logical cycle with a forceful
# continuation (up to _MAX_CYCLE_REPROMPTS, each one shown on the loop's page) so the agent
# actually executes the work + writes. The re-prompt loop runs inside the turn task and
# suppresses autonudge re-arm so the idle timer can't fire a competing next-cycle nudge mid-loop.
# Native workers write in one turn so their finding is counted at once and this never fires. A
# turn she ended with a Deny is never re-prompted: the loop waits for her instead
# (`LoopWatchdog.hold_after_decline`).
_MAX_CYCLE_REPROMPTS = 3


class GatewayAutonudge:
    """The loops' auto-nudge, started with the gateway (see the module docstring)."""

    # The gateway's own state and paths the nudge reads, set and defined by
    # :class:`personalclaw.gateway.GatewayOrchestrator`.
    _cfg: Any
    _session_tasks: Any
    autonudge_svc: Any
    dashboard_state: Any
    loop_watchdog: Any
    subagent_mgr: Any
    workflow_watchdog: Any
    _announce_ended_work: Any
    _chain_after_workflow_run: Any
    _report_to_its_trigger: Any
    _surface_attention_card: Any
    _workflow_records_at_start: Any

    async def _init_autonudge(self) -> None:
        """Initialize and start the auto-nudge service (feature-flagged)."""
        if not autonudge_enabled():
            logger.info("AutoNudge disabled via feature flag")
            return

        async def _fire(loop: NudgeLoop) -> bool | str:
            """Inject nudge message into the bound chat session.

            Returns True if the nudge was actually dispatched, False if skipped
            (session missing, dashboard not ready, or turn still active), and
            ``idle_poll.SKIP_LOOP_HELD`` when the worker's loop may start no turn
            now (``manager.turn_held``: it waits on her answer, is not running, or is
            at a cap). The service uses this to avoid counting skipped cycles toward
            max_cycles.
            """
            # Guard (not assert): stripped under -O; also _init_autonudge() can
            # run before _init_dashboard(). Mirrors _observer's guard below.
            if self.dashboard_state is None:
                logger.warning(
                    "AutoNudge: dashboard not ready — skipping fire for loop %s", loop.id
                )
                return False
            dstate = self.dashboard_state
            session = dstate._sessions.get(loop.session_name)
            if session is None:
                logger.warning(
                    "AutoNudge: session %s missing — removing loop %s", loop.session_name, loop.id
                )
                await self.autonudge_svc.remove(loop.id)  # type: ignore[union-attr]
                return False
            if getattr(session, "_app", "") == "loop":
                # A loop spends only while it runs and has budget left: one waiting on its
                # owner's answer kept taking a paid turn at every idle interval, and the cycle
                # cap, read off a running loop's new finding only, never stopped it.
                from personalclaw.loop.manager import turn_held
                from personalclaw.triggers import idle_poll as _idle_poll

                held = turn_held(session.key)
                if held:
                    logger.debug("AutoNudge hold: %s starts no turn: %s", session.key, held)
                    return _idle_poll.SKIP_LOOP_HELD
            msg = render_nudge_message(loop.message, loop.stop_sentinel_path)
            from personalclaw.dashboard.chat import (  # circular import: gateway -> dashboard.chat -> gateway (chat dispatch references GatewayOrchestrator)  # noqa: E501
                run_chat,
            )

            if session.running or getattr(session, "_suppress_autonudge_rearm", False):
                # Turn still active — drop this nudge. The next idle poll will
                # try again once the turn ends. Queueing would stack
                # identical 3KB+ nudges and blow up the context window.
                # Returning False keeps cycle_count accurate (only delivered
                # nudges count toward max_cycles).
                #
                # The suppression flag matters HERE now: the timer world armed no
                # timer mid-cycle, so nothing could fire in a re-prompt GAP (running briefly
                # False between re-prompts). The poll world stays due the whole cycle, so the
                # flag the re-prompt loop already sets is the fence that keeps a competing
                # next-cycle nudge out of the gap.
                logger.info(
                    "AutoNudge skip: session %s is running (loop %s cycle %d)",
                    session.key,
                    loop.id,
                    loop.cycle_count,
                )
                return False
            tagged = _cycle_message(session, msg, loop.cycle_count + 1)
            # Show nudge as a distinct "nudge" role message, taken in as every message is.
            session.take_in_at_door(dstate, tagged, *_NUDGE_ROW)

            # Every unified Loop kind (goal/code/general/design) is a cycle-driven
            # worker (app="loop", keyed loop-<id>) whose deliverable is a per-cycle
            # finding file — they share the deliverable-forcing re-prompt + turn path.
            _app = getattr(session, "_app", "")
            _is_loop = _app == "loop"

            def _finding_count(_key: str) -> int:
                try:
                    from personalclaw.loop.manager import worker_finding_count

                    return worker_finding_count(_key)
                except Exception:
                    logger.debug("finding count failed for %s", _key, exc_info=True)
                    return 0

            async def _run_one(_sess, _msg, turn_timeout: float) -> None:
                # The bound is on the turn's silence: each step it shows starts the clock again,
                # and while one of its calls runs or waits on the owner's answer (an Attended
                # loop's worker asks about each) the clock stops. Quiet for all of it, the turn
                # is stopped and ends saying so (`turn_deadline`).
                await turn_deadline.run_within(
                    dstate, _sess, run_chat(dstate, _sess, _msg), turn_timeout
                )

            def _cycle_still_armed(_sess: Any) -> bool:
                """Is the loop that fired this cycle still armed to run it?

                Three facts, all required: incident mode is off (the switch holds every loop),
                the session is still the one the dashboard has registered under its key (a
                delete pops it), and the nudge loop that fired the cycle still exists and is
                active (a pause deactivates it, a stop removes it).
                """
                from personalclaw.guardrails.incident import incident_active

                key = str(getattr(_sess, "key", "") or "")
                if incident_active() or not key or dstate._sessions.get(key) is not _sess:
                    return False
                nudge_svc = self.autonudge_svc
                armed = nudge_svc.get_by_session(key) if nudge_svc is not None else None
                return armed is not None and bool(getattr(armed, "active", False))

            async def _run_turn_bounded(_sess=session, _msg=tagged) -> None:
                # Bound each turn so a wedged worker turn can't hold the session
                # `running` forever. Loop cycles run long (subagent fan-out,
                # 15-20 min), so a generous bound (matches the watchdog cap).
                turn_timeout = _NUDGE_TURN_TIMEOUT if _is_loop else CHAT_TURN_IDLE_LIMIT
                if not _is_loop:
                    await _run_one(_sess, _msg, turn_timeout)
                    return
                # Goal loop: drive the cycle to an actual deliverable. Some ACP
                # workers (claude-code) end their turn after only reading, and
                # then NO-OP further prompts on the same session — so a plain
                # re-prompt yields an empty turn. Before each retry we start a
                # FRESH ACP session (start_fresh_turn_session) so the agent
                # re-engages, then re-prompt. Bounded by _MAX_CYCLE_REPROMPTS.
                # Suppress autonudge re-arm for the whole loop so the idle timer
                # doesn't fire a competing next-cycle nudge mid-loop; re-arm once
                # at the end. Native workers write in one turn → loop exits
                # immediately, fresh-session never invoked.
                from personalclaw.loop import manager as _loop_manager

                before = _finding_count(_sess.key)
                _sess._suppress_autonudge_rearm = True
                try:
                    await _run_one(_sess, _msg, turn_timeout)
                    for attempt in range(_MAX_CYCLE_REPROMPTS):
                        if getattr(_sess, "_last_turn_errored", False):
                            break
                        # Run without tools, it wrote nothing and could not if asked again.
                        if _loop_manager.ran_without_tools(dstate, _sess):
                            break
                        # Asked again only for a finding still owed (never a finished task's,
                        # never after her Deny): a check that fails asks nothing.
                        try:
                            due, _title = await _loop_manager.reprompt_due(_sess, before)
                        except Exception:
                            logger.warning(
                                "re-prompt check failed for %s", _sess.key, exc_info=True
                            )
                            due, _title = False, ""
                        if not due:
                            break
                        if not _cycle_still_armed(_sess):
                            # The loop was paused, stopped or deleted while this cycle ran. The
                            # re-prompts are the SAME cycle, so they end with it — this is what
                            # used to write a finding minutes after "Paused", and re-save a
                            # deleted loop's transcript as an orphan chat.
                            logger.info(
                                "AutoNudge: %s is no longer armed — abandoning the cycle's "
                                "re-prompts",
                                _sess.key,
                            )
                            break
                        _loop_manager.announce_reprompt(
                            dstate, _sess.key, attempt + 1, _MAX_CYCLE_REPROMPTS, _title
                        )
                        # Re-engage: a no-op'd ACP session won't service a repeat
                        # prompt, so begin a fresh agent session on the live
                        # process. The live provider lives in the SessionManager
                        # (NOT on the dashboard _ChatSession), keyed by the
                        # history key (dashboard:<session.key>).
                        fresh_started = False
                        try:
                            from personalclaw.dashboard.chat_utils import _history_key_for

                            hkey = _history_key_for(_sess.key)
                            prov = dstate.sessions.get_provider(hkey)
                            fresh = getattr(prov, "start_fresh_turn_session", None)
                            if fresh is not None:
                                await fresh()
                                fresh_started = True
                                # The fresh ACP session has NO context; make the
                                # next turn re-inject the worker system prompt.
                                dstate.sessions.mark_new(hkey)
                            else:
                                logger.debug(
                                    "no start_fresh_turn_session on provider for %s", _sess.key
                                )
                        except Exception:
                            logger.debug(
                                "fresh turn session failed for %s", _sess.key, exc_info=True
                            )
                        # A fresh ACP session has NO conversation context (the
                        # agent greets "ready when you are"), so a bare "you forgot
                        # to write" continuation is meaningless — re-send the FULL
                        # self-contained cycle prompt (loop id, dir, protocol)
                        # plus an explicit write reminder.
                        _reprompt = _loop_manager.cycle_reprompt(_sess.key)
                        retry_msg = (_msg + "\n\n" + _reprompt) if fresh_started else _reprompt
                        _sess.take_in_at_door(dstate, retry_msg, *_NUDGE_ROW, starts=True)
                        # The re-prompt is this cycle's turn too, so the session reads as
                        # running through it. `run_chat` clears `task` as each turn ends, and a
                        # session reading idle is one a Pause, a Stop or incident mode does not
                        # stop (`manager.halt_turn`): the re-prompt then ran on to its end.
                        _sess.task = asyncio.current_task()
                        await _run_one(_sess, retry_msg, turn_timeout)
                    # A cycle she ended with a Deny says so, and its loop waits for her.
                    if _loop_manager.declined_in_turn(_sess) and self.loop_watchdog is not None:
                        await self.loop_watchdog.hold_after_decline(_sess, before)
                    # A cycle run without tools wrote nothing: its loop waits for a model that can.
                    elif (
                        _loop_manager.ran_without_tools(dstate, _sess)
                        and self.loop_watchdog is not None
                    ):
                        await self.loop_watchdog.hold_without_tools(_sess)
                finally:
                    _sess._suppress_autonudge_rearm = False
                    # Re-arm the idle timer ONCE now the logical cycle is done. A turn that ended
                    # with incident mode on was stopped by the hold, so it is not the worker's
                    # error (three in a row would switch the loop's cycles off for good).
                    try:
                        from personalclaw.guardrails.incident import incident_active
                        from personalclaw.triggers.nudge import get_instance as _an_get

                        _an = _an_get()
                        if _an is not None:
                            _an.notify_turn_complete(
                                _sess.key,
                                errored=getattr(_sess, "_last_turn_errored", False)
                                and not incident_active(),
                                refused=getattr(_sess, "_last_turn_refusal", None) is not None,
                            )
                    except Exception:
                        logger.debug("re-arm after cycle failed for %s", _sess.key, exc_info=True)

            task = asyncio.create_task(_run_turn_bounded())
            # Mirror dashboard /api/chat/send path so session.running == True and sidebar
            # shows the "turn active" three-dots indicator immediately.
            session.task = task
            self.dashboard_state._background_tasks.add(task)
            task.add_done_callback(self.dashboard_state._background_tasks.discard)
            # For loop worker sessions, report the turn outcome to the supervisor
            # so a broken worker fails the loop fast instead of burning cycles
            # silently. A turn that ends with an `error` message (how run_chat
            # records a crash) counts as a failed cycle.
            # The unified watchdog supervises every kind (sessions are app="loop",
            # keyed loop-<id>); it counts the STAGE worker's turns. A parallel task
            # worker (loop-<id>-<taskid>) is not reported: its own nudge loop switches
            # off after its turns keep failing, and the scheduler asks its owner
            # (`nudge.why_it_ended`).
            if getattr(session, "_app", "") == "loop" and self.loop_watchdog is not None:
                from personalclaw.loop.manager import worker_ids

                def _report_turn(_t: "asyncio.Task", _key: str = session.key) -> None:
                    sess = (
                        self.dashboard_state._sessions.get(_key) if self.dashboard_state else None
                    )
                    errored = bool(sess and getattr(sess, "_last_turn_errored", False))
                    refusal = getattr(sess, "_last_turn_refusal", None) if sess else None
                    cid, task_id = worker_ids(_key)
                    if not cid or self.loop_watchdog is None:
                        return
                    # A spend ceiling's refusal is no fault of the worker's: the loop waits for
                    # its owner, rather than counting toward failing it.
                    if refusal is not None:
                        self.loop_watchdog.hold_for_spend_cap(_key, refusal)
                        return
                    if not task_id:
                        self.loop_watchdog.record_turn_outcome(cid, ok=not errored)

                task.add_done_callback(_report_turn)
            self._session_tasks[session.key] = task
            self.dashboard_state.push_sessions_update()
            return True

        def _observer(event: str, loop: NudgeLoop | None) -> None:
            if self.dashboard_state and loop is not None:
                self.dashboard_state.broadcast_ws(
                    "autonudge_state",
                    {
                        "event": event,
                        "session": loop.session_name,
                        "loop": {
                            "id": loop.id,
                            "session_name": loop.session_name,
                            "message": loop.message,
                            "idle_secs": loop.idle_secs,
                            "max_cycles": loop.max_cycles,
                            "cycle_count": loop.cycle_count,
                            "active": loop.active,
                            "last_fire_ts": loop.last_fire_ts,
                        },
                    },
                )

        self.autonudge_svc = AutoNudgeService(base_dir=config_dir(), on_fire=_fire)
        self.autonudge_svc.subscribe(_observer)
        await self.autonudge_svc.start()

        # Goal-loop supervisor — drives loop lifecycle on top of autonudge. Needs
        # both the dashboard state (worker sessions) and the autonudge service, so
        # it's started here once both exist. With no state yet, the watchdog is
        # skipped.
        if self.dashboard_state is not None:
            # The unified Loop supervisor — ONE watchdog for every kind
            # (general/goal/code/design) on top of autonudge. Replaces the legacy
            # goal-loop + code watchdogs at the cutover. Loops left
            # RUNNING/PLANNING by a crash/restart are re-armed by the watchdog's OWN first
            # poll, before it reads a single loop — there is deliberately no boot hook here
            # ("one adoption/reaping path": both work-unit nouns sweep from the
            # supervisor that owns them, through `concurrency.boot_sweep`). A hook here could
            # not be retried when it raised, and awaiting it delayed everything below,
            # including HTTP readiness, by however long N stranded planner passes took.
            from personalclaw.loop.watchdog import LoopWatchdog

            self.loop_watchdog = LoopWatchdog(self.dashboard_state, self.autonudge_svc)
            self.loop_watchdog.start()

        # The workflow engine's supervisor. It adopts runs the
        # store still thinks are live — after a restart NO run has a controller, so
        # without this they sit in RUNNING forever, which a user reads as "still
        # working" while nothing is.
        if self._cfg.workflows.enabled:
            from personalclaw.workflows.bundled_defs import register_bundled_provider
            from personalclaw.workflows.controller import EngineServices
            from personalclaw.workflows.native_defs import register_native_provider
            from personalclaw.workflows.tick import Limits
            from personalclaw.workflows.watchdog import WorkflowWatchdog

            # The native filesystem def provider — where a user's OWN workflows live.
            # `defs.py` is only a registry seam, so without this nothing writable is
            # registered and saving a definition fails with "no writable provider" unless
            # an app happens to contribute one.
            register_native_provider()
            # The shipped template library. Read-only, served straight from the
            # package — no boot-time copy into the user's home, so an upgrade ships new
            # templates with no "did the user edit it?" reconciliation.
            register_bundled_provider()
            # The home's workflow records, brought up to this build before the supervisor drives
            # any run or a fire binds an Allow.
            self._workflow_records_at_start()

            wf_cfg = self._cfg.workflows
            # The run-end learner writes through a MemoryService over
            # the same vector store the rest of the process uses. Handed in here so a terminal
            # run mines its own ledger for failed steps and files lesson proposals — inert until
            # this service reports `has_vector`, so an embedder-less box (or a partially-inited
            # orchestrator, e.g. a test that drives only this path) learns nothing rather than
            # crashing. `over_vector_store(None)` is itself an inert service, so the `getattr`
            # default is a real no-op, not a workaround.
            from personalclaw.memory_service import MemoryService
            from personalclaw.workflows.verify import run_verify_block

            self.workflow_watchdog = WorkflowWatchdog(
                self.dashboard_state,
                EngineServices(
                    subagents=self.subagent_mgr,
                    # The deterministic verifier every `verify_command` gate runs through.
                    # Previously UNSET here, which made every verification gate
                    # in production fail INTERNAL with "no verifier wired" — the engine's
                    # gate contract was complete and its last mile was missing, so two
                    # shipped templates ended on a gate that could not run. Screened +
                    # rlimited + tristate by `loop.gates.run_verify_command`.
                    verify=run_verify_block,
                    model_tiers=wf_cfg.model_tiers(),
                    lane_limits=Limits(lanes=wf_cfg.lane_caps()),
                    node_timeout_total=wf_cfg.default_node_timeout_total_secs,
                    node_timeout_stall=wf_cfg.default_node_timeout_stall_secs,
                    memory=MemoryService.over_vector_store(getattr(self, "vector_memory", None)),
                    # A run a trigger started says how it went on the trigger's route when it
                    # ends; the fire that started it only said it launched.
                    report_to_trigger=self._report_to_its_trigger,
                    # And the automation its failure paused says so, as a fire's does.
                    on_attention=self._surface_attention_card,
                    # What waits on a run (`run_completed`) runs when the run ends.
                    run_ended=self._chain_after_workflow_run,
                    # The chat that started a subagent batch hears how its tasks ended.
                    announce=self._announce_ended_work,
                ),
            )
            self.workflow_watchdog.start()
            # Publish the supervisor so BOTH consumers can reach it: the REST handlers
            # read `state.workflows`, and the `run-workflow` action provider
            # reads `ActionServices.workflows`. Without this the routes create runs nobody
            # drives, and the trigger provider returns "no supervisor available" — both
            # already handle a None, but both are inert until this line runs.
            if self.dashboard_state is not None:
                self.dashboard_state.workflows = self.workflow_watchdog
            try:
                from personalclaw.action_providers.services import get_action_services

                svc = get_action_services()
                if svc is not None:
                    svc.workflows = self.workflow_watchdog
            except Exception:
                logger.debug("could not attach the workflow supervisor to action services")
            # A batch the previous run left waiting for its owner's answer is asked again, now
            # that its tasks have a supervisor to start on (`batch_start.resume`).
            if self.dashboard_state is not None:
                from personalclaw.workflows.batch_start import resume

                try:
                    resume(self.dashboard_state, self.workflow_watchdog)
                except Exception:  # noqa: BLE001 - a batch's ask is never worth the gateway
                    logger.warning("could not ask again the batches left waiting", exc_info=True)
