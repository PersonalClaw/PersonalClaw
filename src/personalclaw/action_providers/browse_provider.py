"""``browse`` — the autonomous web-interaction action provider.

A standard :class:`~personalclaw.action_providers.base.ActionProvider`, which is the whole
point: a workflow action node, a schedule trigger, a lifecycle hook and an event trigger all
invoke it by NAME through the seams they already use, so browse inherits the denylist, the
incident kill switch, the rung ladder and the injection screen without any of those seams
learning what a browser is. This is provider-fidelity wiring; the failure it
avoids is a bespoke "browse runner" beside the dispatch path, governed by nothing.

``action_config``::

    {"goal": "…", "start_url": "https://…",
     "max_steps": 20,              # optional; the default
     "target": "gateway",          # optional; "gateway" (default) | "user_browser"
     "cdp_url": "ws://127.0.0.1:9222/devtools/page/…",   # the page target to drive
     "screenshot_dir": "/path",    # optional; capture-to-PATH, never base64
     "vision_grounding": false}    # optional; default false — see below

**The located vision path is per-invocation and OFF by default**. ``vision_grounding``
opts one run into ``CLICK_VISION`` for pages whose only control is a canvas or image-map. It is a
task-level flag rather than a config field on purpose: the desktop driver's coordinate methods are
a per-call ``click_method`` the caller NAMES for exactly this reason (``computer_use/tools.py``:
"the coordinate methods must be named explicitly and are audited separately; 'auto' never resolves
onto them"), and a global switch would make the located path the standing default for every task
the moment one task needed it. It also needs ``screenshot_dir`` — grounding reads the step capture —
and a model bound to ``image_modality`` in Settings → Models, without which the first
``CLICK_VISION`` parks with a typed "no vision model available" reason.

**Two execution targets, one selector**. ``target`` picks WHICH browser:
``gateway`` (the default, and the only behaviour) drives the ``cdp_url`` on this
config under the gateway's own profile; ``user_browser`` drives the operator's own browser
through the connector. The vocabulary, the connector and both refusals live in
:mod:`personalclaw.browse.target` — read its module docstring for why an unconnected
``user_browser`` task SKIPS instead of falling back, and why it can never run unattended.

**Where the guards are.** The budget is checked inside
:func:`~personalclaw.browse.loop.run_browse_loop`, immediately before each model call, and the
incident kill switch is checked here before a browser is touched. Neither lives in a helper
that only the default path calls: a gate placed one level away from where the work happens is
bypassed by the next caller that supplies its own plumbing, which is exactly how a guard ends
up shipped and inert.

**The credential handoff**. Three things happen here and nowhere else:

* **Before a model call is spent.** :func:`~personalclaw.browse.handoff.session_state` is
  consulted on ``start_url``. A site whose recorded session has gone stale parks IMMEDIATELY, which
  is the whole value of a pre-run check — parking on step 14 wastes thirteen steps the user paid
  for. A site with no profile at all does NOT park unless ``start_url`` is itself a sign-in page:
  "we have never logged in here" is the normal state of every public page on the web, and parking on
  it would make the handoff fire on every run.
* **The park routes through the SHIPPED needs-input gate.** A ``login_required`` park is a park:
  ``_to_result`` already maps every park to ``outcome="needs_input"``, which the engine's
  action-node dispatch maps to WAITING and ``workflows/attention.py`` projects into the inbox.
  The handoff adds a reason and a card, not a second park/resume.
* **"Authenticated" is OBSERVED, never asserted.** :func:`~personalclaw.browse.handoff.record_login`
  is called when a run that started without a fresh session COMPLETES on a site known to ask for a
  sign-in: it started on a sign-in page, or a run met the site's sign-in page and this one did not
  end on one. It goes by the addresses of the pages, never by what they say, and a finished run on
  a site that never asked records nothing. It is also what makes the second run cheap:
  run 1 records the session, run 2 reads ``fresh`` and never asks the human again.

**Browser lifecycle is still NOT here**; the handoff does not change that. ``browse/transport.py``
records the decision: core does not discover Chrome, does not own a ``--user-data-dir`` process and
does not supervise one — so it opens no sign-in window either. The person signs in in the browser
the step drives (its ``cdp_url`` target), and answering the park runs the step again there. Absent
a target the provider returns a typed, actionable failure rather than pretending to browse — an
action that silently no-ops is worse than one that says it cannot run.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from personalclaw import filled_secrets
from personalclaw.action_providers.base import (
    ActionContext,
    ActionProvider,
    ActionResult,
    run_identity,
    site_of,
)
from personalclaw.browse.handoff import PARK_LOGIN_REQUIRED
from personalclaw.browse.loop import (
    MAX_STEPS_DEFAULT,
    PARK_BUDGET_EXHAUSTED,
    PARK_HUMAN_CHALLENGE,
    PARK_KILLED,
    PARK_NAVIGATION_BLOCKED,
    PARK_STEP_EXHAUSTED,
    PARK_STUCK,
    PARK_TAB_CLOSED,
    PARK_TAKEN_OVER,
    PARK_VISION_UNAVAILABLE,
    BrowseLoopResult,
    BrowseStep,
    run_browse_loop,
)
from personalclaw.errors import AgentError

logger = logging.getLogger(__name__)

PROVIDER_NAME = "browse"

#: ``ActionResult.outcome`` for a run that stopped early with work worth keeping. The engine's
#: action-node dispatch maps it to a WAITING instance, which the controller surfaces as
#: ``needs_input`` — see :func:`personalclaw.workflows.engine.dispatch_action`.
OUTCOME_NEEDS_INPUT = "needs_input"

#: ``ActionResult.outcome`` for a task that did not run and left nothing behind. The engine maps
#: it to ``NO_CHANGE`` (``workflows.engine.dispatch_action``) — a skip is not a failure, so the
#: retry machinery must not hammer a connector that simply is not attached.
OUTCOME_SKIP = "skip"

#: The model use-case axis the loop's decisions route through. ``reasoning`` rather than
#: ``background``: choosing the next action on an adversarial page is the reasoning axis's job,
#: and the background axis is bound to the cheap models digests use.
USE_CASE = "reasoning"

#: How much of a finished run's notes its one-line summary quotes. The notes stay whole on
#: `stdout`; the history row shows a line, and a page of notes is not one.
_SUMMARY_NOTES_MAX = 300


def _budget_check() -> tuple[str, str]:
    """The day + run budget verdict, consulted before every model call in the loop.

    Day scope first: it is the ceiling a user actually sets, and a run that would blow the day
    must not be allowed to spend its first token. Never raises — an unreadable meter answers
    ``ok`` because failing browse closed on a bookkeeping error would take out the feature
    without protecting a cent (the model-call chokepoint still meters the call itself).

    🪤 THAT INCLUDES :class:`BudgetConfigUnreadable`, AND THAT IS A DECISION (#3458). The four
    unattended seams refuse on an unverifiable ceiling; this one is the named exemption,
    because it is consulted *inside* a loop whose every model call already passes through
    ``ModelCallGuard``. Nothing here is silent about it: ``budget_from_config`` logs the
    failed read at WARNING before raising, so the fact reaches the log even though this seam
    declines to act on it.
    """
    try:
        from personalclaw.guardrails.budgets import (
            budget_from_config,
            current_run_budget,
            current_run_key,
            get_meter,
        )

        meter = get_meter()
        # The token ceilings only: each of the loop's model calls is weighed by the guard, which
        # refuses the ones that cost money past a spent dollar ceiling.
        verdict, reason = meter.check_day_before_work(budget_from_config())
        if verdict.value == "exceeded":
            return "exceeded", reason
        run_key = current_run_key()
        if run_key:
            verdict, reason = meter.check_run_before_work(run_key, current_run_budget())
            if verdict.value == "exceeded":
                return "exceeded", reason
        return "ok", ""
    except Exception:
        logger.debug("browse: budget verdict unavailable", exc_info=True)
        return "ok", ""


def _kill_check() -> tuple[bool, str]:
    """The browse kill-switch verdict, consulted before every model call in the loop.

    Never raises — an unreadable flag answers "not killed" (the switch is opt-in; see
    :func:`personalclaw.browse.killswitch.get_kill`), so a bookkeeping hiccup cannot halt browse
    on its own. The flag itself is the deliberate control.
    """
    try:
        from personalclaw.browse.killswitch import get_kill

        st = get_kill()
        return st.active, st.reason
    except Exception:
        logger.debug("browse: kill verdict unavailable", exc_info=True)
        return False, ""


def _revoke_reason(result: BrowseLoopResult | None) -> str:
    """Why a granted user_browser run's authorization ended, for the ``browser_revoked`` row.

    One task, one grant: the grant is spent when the task stops, and the reason distinguishes a
    normal finish from the user closing the run's tab, taking it over, or a kill-switch stop."""
    park = getattr(result, "park_reason", "") if result is not None else ""
    if park == PARK_TAB_CLOSED:
        return "tab_closed"
    if park == PARK_TAKEN_OVER:
        return "taken_over"
    if park == PARK_KILLED:
        return "kill_switch"
    if result is None:
        return "run_ended"
    return "run_complete"


async def _decide(prompt: str) -> str:
    """One model call through the standard one-shot seam.

    ``one_shot_completion`` resolves the provider through the use-case bridge, which wraps it
    in the model-call guard (breaker + hard timeout + attempt audit + spend metering). So the
    loop's per-step charge lands on the same meter :func:`_budget_check` reads — one number,
    not two that drift.
    """
    from personalclaw.llm_helpers import one_shot_completion

    return await one_shot_completion(prompt, use_case=USE_CASE)


def config_problem(config: dict[str, Any]) -> str:
    """Why an automation's browse action can't be saved, as each fire refuses it: a start page
    that names a secret where the address browse shows keeps it
    (``browse.credentials.start_page_refusal``); "" when it can."""
    from personalclaw.browse.credentials import start_page_refusal

    refused = start_page_refusal(config.get("start_url"))
    return f"{refused[0]}: {refused[1]}" if refused else ""


#: The parks that hand the tab to a person, who needs the page it is on: a sign-in, a challenge
#: only they may answer, and a tab they brought to the front.
HAND_OVER_PARKS = frozenset({PARK_LOGIN_REQUIRED, PARK_HUMAN_CHALLENGE, PARK_TAKEN_OVER})


async def forget_where_it_went(session: Any, result: Any = None) -> None:
    """After a run whose work held a stored secret's value (``filled_secrets.held_here``), its tab
    is left blank with its history reset (``CdpSession.leave_blank``), so no address it went to
    stays behind in it, however the run ended. Nothing for a run that held none, nor for one whose
    *result* parks handing the tab to a person (:data:`HAND_OVER_PARKS`): the run after the
    hand-over leaves it blank when it ends."""
    handed_over = bool(getattr(result, "parked", False)) and (
        getattr(result, "park_reason", "") in HAND_OVER_PARKS
    )
    if filled_secrets.held_here() and not handed_over:
        await session.leave_blank()


def _holds_a_secret(result: Any) -> bool:
    """Whether a run's vision park is the one a held secret's value makes, not a missing model."""
    from personalclaw.browse.vision import REASON_HOLDS_A_SECRET

    return REASON_HOLDS_A_SECRET in str(getattr(result, "park_detail", "") or "")


#: A ``{{secret:…}}`` however it is written, a pipe on it included.
_NAMES_A_SECRET = re.compile(r"\{\{\s*secret\s*:", re.IGNORECASE)

#: What refuses a goal that names a secret, as (what, why, fix): at a step's dispatch, however the
#: goal reads it (``model_text_refusal``), and here, as an automation's fire hands it over.
GOAL_REFUSAL = (
    "browse's goal can't name a secret",
    "the goal is what browse's model reads, and a secret's value never reaches a model",
    "take the {{secret:…}} out of the goal: to sign in, let the run pause and sign in yourself",
)


def _config_refusal(goal: str, start_url: str) -> tuple[str, str, str] | None:
    """What refuses a browse config before anything opens, as (what, why, fix): a goal or a start
    page missing, or a goal holding a secret's reference. The goal is what browse's model reads,
    and browse never types a credential: a site's sign-in is the owner's, through the handoff
    (``browse.loop``'s credential fields)."""
    if not goal or not start_url:
        return (
            "browse needs both `goal` and `start_url`",
            "the action config named neither a task nor a page to start from",
            'set config to {"goal": "…", "start_url": "https://…"}',
        )
    if _NAMES_A_SECRET.search(goal):
        return GOAL_REFUSAL
    return None


_Execute = TypeVar("_Execute", bound=Callable[..., Awaitable[ActionResult]])


def _knowing_its_sites(execute: _Execute) -> _Execute:
    """*execute*, one browse step, run knowing the sites it was set to reach before the browser is
    touched (``browse.credentials.known_sites``): its start page's, and each host the BROWSE
    egress allow-list names (:func:`_listed_hosts`). The browser's transport starts its tasks
    inside that, so what they judge and record knows them too."""

    @functools.wraps(execute)
    async def run(
        self: Any, action_config: dict[str, Any], ctx: ActionContext, timeout: int = 30
    ) -> ActionResult:
        from personalclaw.browse.credentials import known_sites

        start_url = str((action_config or {}).get("start_url") or "").strip()
        with known_sites(start_url, _listed_hosts()):
            return await execute(self, action_config, ctx, timeout)

    return cast(_Execute, run)


def _grant_scope(start_url: str) -> tuple[str, ...]:
    """The sites a grant names for a step starting at *start_url* (``browse.grant.scope_for_url``):
    while the step holds a stored secret's value, ``[withheld]`` when browse withholds its start
    site (``credentials.origin_of``), since the grant's pending list and its audit rows reach no
    held-value mask."""
    from personalclaw.browse.credentials import WITHHELD, origin_of
    from personalclaw.browse.grant import scope_for_url

    if filled_secrets.held_here() and origin_of(start_url) == WITHHELD:
        return (WITHHELD,)
    return scope_for_url(start_url)


def _listed_hosts() -> tuple[str, ...]:
    """The hosts the BROWSE egress allow-list names, the operator's ``security.egress`` layered on
    (``net.policy.egress_policy_for``); none when it can't be read."""
    try:
        from personalclaw.net.policy import BROWSE, egress_policy_for

        return tuple(egress_policy_for(BROWSE).allow_hosts)
    except Exception:  # no profile is no site known: what browse shows is withheld, not widened
        logger.debug("browse: the BROWSE allow-list could not be read", exc_info=True)
        return ()


class BrowseActionProvider(ActionProvider):
    """Drive a real browser toward a goal, bounded by steps, budget and the egress policy.

    Every page the agent reads is fenced as untrusted data before it reaches the model, every
    navigation is pre-flighted through the BROWSE egress policy, and a run that exhausts its
    steps or its budget parks with its notes intact instead of failing.
    """

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def display_name(self) -> str:
        return "Browse the web"

    #: The config keys browse's model reads: its goal. A ``{{secret:KEY}}`` there stays a name, and
    #: a goal that names one is refused (:func:`_config_refusal`). Its start page is filled, to be
    #: opened, and the model-call guard masks the value out of every prompt the page reaches.
    model_text_keys = frozenset({"goal"})
    #: Its model may be handed no reference there: no tool of browse's fills one.
    model_text_refusal = GOAL_REFUSAL
    #: The address it opens first, filled: refused at its save, its dispatch and a fire when it
    #: names a secret where its origin would show it (``browse.credentials.start_page_refusal``).
    start_page_key = "start_url"

    @property
    def hands_config_to_a_model(self) -> bool:
        """Browse's goal is what its model reads (:attr:`model_text_keys`)."""
        return True

    @_knowing_its_sites
    async def execute(
        self,
        action_config: dict[str, Any],
        ctx: ActionContext,
        timeout: int = 30,
    ) -> ActionResult:
        started = time.monotonic()
        goal = str(action_config.get("goal") or "").strip()
        start_url = str(action_config.get("start_url") or "").strip()
        if (unfit := _config_refusal(goal, start_url)) is not None:
            return self._error(unfit[0], why=unfit[1], fix=unfit[2], started=started)

        from personalclaw.browse.target import (
            TARGET_USER_BROWSER,
            UnknownBrowseTarget,
            connector_status,
            disconnected_skip,
            permits_unattended,
            resolve_cdp_url,
            resolve_target,
            unattended_origin,
            unattended_refusal,
            unknown_target_error,
        )

        try:
            target = resolve_target(action_config)
        except UnknownBrowseTarget as exc:
            typed = unknown_target_error(exc.raw)
            return ActionResult(
                success=False,
                error=typed.what,
                duration_ms=int((time.monotonic() - started) * 1000),
                agent_error=typed,
            )

        from personalclaw.guardrails.incident import incident_active

        if incident_active():
            # Refused, not failed: the kill switch is on, and a retry loop against it would
            # be a storm against a control someone deliberately pulled.
            return ActionResult(
                success=False,
                error="incident mode is active — unattended browsing is suspended",
                duration_ms=int((time.monotonic() - started) * 1000),
                agent_error=AgentError(
                    code="ERR_BROWSE_INCIDENT_ACTIVE",
                    what="browse refused to start because incident mode is active",
                    why="incident mode suspends all unattended work",
                    fix="clear incident mode in Settings → Security → Guardrails, then re-run",
                ),
            )

        from personalclaw.browse.killswitch import browse_killed, get_kill

        if browse_killed():
            # Refused, not failed — the same posture as the incident check above: a human pulled
            # the browse kill switch, and a retry loop against it would be a storm against a control
            # they deliberately engaged. Distinct from incident: this stops ONLY browse.
            kill = get_kill()
            return ActionResult(
                success=False,
                error="the browse kill switch is engaged — unattended browsing is stopped",
                duration_ms=int((time.monotonic() - started) * 1000),
                agent_error=AgentError(
                    code="ERR_BROWSE_KILLED",
                    what="browse refused to start because the kill switch is engaged",
                    why=kill.reason or "a human stopped unattended browsing from the mirror panel",
                    fix="release the kill switch (the browse mirror's Resume) then re-run",
                ),
            )

        # ── The two gates the `user_browser` target carries, at the call site ──
        #
        # Here and not only at registration, because a registration check protects rows in the
        # trigger store and NOTHING else: a workflow action node, an app route and a lifecycle
        # hook all reach this method without passing through `triggers.tools`. A gate one level
        # away from the work is bypassed by the next caller that brings its own plumbing.
        if not permits_unattended(target):
            origin = unattended_origin()
            if origin:
                typed = unattended_refusal(target, origin=origin)
                return ActionResult(
                    success=False,
                    error=typed.what,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    agent_error=typed,
                )

        grant = None
        close_check = None
        takeover_check = None
        cdp_url = resolve_cdp_url(target, action_config)
        if target == TARGET_USER_BROWSER:
            status = connector_status()
            if not status.connected:
                # SKIPPED, not failed, and above all NOT re-pointed at `action_config["cdp_url"]`:
                # `resolve_cdp_url` never reads that key on this branch, so the gateway profile is
                # unreachable from here rather than merely unused.
                typed = disconnected_skip(status)
                said = f"{typed.what}. {status.fix}."
                return ActionResult(
                    success=True,
                    outcome=OUTCOME_SKIP,
                    stdout=json.dumps({"skipped": True, "target": target, "reason": status.reason}),
                    stderr=said,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    agent_error=typed,
                    summary=said,
                )
            # ── The per-task grant, requested BEFORE the browser is touched ──
            #
            # A user_browser task drives the operator's already-logged-in browser, so it cannot
            # start on the rung ladder's say-so: it needs a fresh, explicit human grant naming the
            # sites it will touch, routed through the SHIPPED fail-closed ApprovalGate (300s ->
            # REJECT). A denied / timed-out / channel-less grant REFUSES the run — it never falls
            # open — and it is requested HERE, ahead of `_open`, so an unauthorized task never
            # reaches the browser. The grant binds to THIS browser, and below to the tab the
            # browser opens for this run, so close-to-kill can tell that tab from any other.
            from personalclaw.browse.grant import grant_denied_error, grant_gate, request_grant

            grant = await request_grant(
                task=goal,
                scope=_grant_scope(start_url),
                gate=grant_gate(),
                bound_device_id=status.device_id,
            )
            if not grant.granted:
                typed = grant_denied_error(grant)
                return ActionResult(
                    success=False,
                    error=typed.what,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    agent_error=typed,
                )

        # ── The pre-run session check, before a browser or a token is spent ──
        from personalclaw.browse.handoff import (
            REASON_NO_SESSION,
            REASON_SESSION_EXPIRED,
            SESSION_ABSENT,
            SESSION_EXPIRED,
            SESSION_FRESH,
            ensure_profile,
            looks_like_login_url,
            session_state,
        )

        # ── One task, one grant — and the authorization is spent on EVERY exit ──
        #
        # The revoke used to sit in the browse-loop's own `finally`, which three return paths below
        # never reach: the login park, and both `_open` failures. Measured on a live gateway — an
        # approved grant whose CDP open failed left a `browser_grant granted` row with NO
        # `browser_revoked` beside it, so the audit trail said the operator's browser was authorized
        # and never said the authorization ended. This `finally` spans from the grant to the return,
        # so the trail closes however the task exits.
        result = None
        revoked_because = ""
        try:
            state_before = session_state(start_url)
            # On the dispatch a person's answer started (`ActionContext.answer`: "I have signed
            # in"), the pre-run check does not park again. It reads the profile's `.meta.json`,
            # which a person signing in never writes, so re-running it parked on the same check
            # by construction and the handoff could not be left. On the user's confirmation
            # the run resumes. The session is still OBSERVED, not assumed — a completed run
            # records it (`_to_result`), and a page still asking for a password parks mid-run.
            if getattr(ctx, "answer", None) is None and (
                state_before != SESSION_FRESH
                and (state_before != SESSION_ABSENT or looks_like_login_url(start_url))
            ):
                reason = (
                    REASON_SESSION_EXPIRED if state_before == SESSION_EXPIRED else REASON_NO_SESSION
                )
                return self._login_park(start_url, reason=reason, ctx=ctx, started=started)
            # Create the profile directory before the run rather than after, so a run that
            # authenticates mid-flight has somewhere to persist the session it just earned.
            ensure_profile(start_url)

            try:
                max_steps = int(action_config.get("max_steps") or MAX_STEPS_DEFAULT)
            except (TypeError, ValueError):
                max_steps = MAX_STEPS_DEFAULT
            max_steps = max(1, max_steps)

            if grant is not None:
                # ── The run's own tab, opened right before it is driven ──
                #
                # A run in the operator's browser works only in a tab it opened for itself, never
                # in a page the operator has open, whichever has focus. The browser opens a new
                # background tab in a group named after the task, and the grant is bound to that
                # tab's page target, the only one `resolve_cdp_url` will hand to `_open`. No tab of
                # the run's own is a refusal, never a fall back to some other page.
                from personalclaw.browse.grant import (
                    make_close_check,
                    make_takeover_check,
                    no_run_tab_error,
                    open_run_tab,
                )

                grant = await open_run_tab(grant)
                if not grant.bound_cdp_url:
                    revoked_because = "no_run_tab"
                    typed = no_run_tab_error(grant)
                    return ActionResult(
                        success=False,
                        error=typed.what,
                        duration_ms=int((time.monotonic() - started) * 1000),
                        agent_error=typed,
                    )
                cdp_url = resolve_cdp_url(target, action_config, grant=grant)
                # Closing that tab's group stops the run, and bringing the tab to the front pauses
                # it — each observed before the loop's next model call.
                close_check = make_close_check(grant)
                takeover_check = make_takeover_check(grant)

            session, page, closer, result = None, None, None, None
            try:
                session, page, closer = await self._open(action_config, ctx, cdp_url=cdp_url)
            except BrowseUnavailable as exc:
                return self._error(
                    str(exc),
                    why="browse needs a Chrome DevTools page target to drive",
                    fix=(
                        "set `cdp_url` on the action config to a page target "
                        "(ws://127.0.0.1:9222/devtools/page/…)"
                    ),
                    started=started,
                    code="ERR_BROWSE_NO_TARGET",
                )
            except Exception as exc:
                return self._error(
                    f"the browse session could not be opened: {exc}",
                    why="connecting to the CDP page target failed",
                    fix="check that the browser is running and the `cdp_url` is current",
                    started=started,
                    code="ERR_BROWSE_CONNECT_FAILED",
                )

            try:
                result = await run_browse_loop(
                    goal=goal,
                    start_url=start_url,
                    session=session,
                    page=page,
                    decide=_decide,
                    max_steps=max_steps,
                    budget_check=_budget_check,
                    on_step=self._mirror_sink(ctx),
                    kill_check=_kill_check,
                    close_check=close_check,
                    takeover_check=takeover_check,
                    # Truthy-only, so an absent key, `false`, `0` and `""` all mean OFF.
                    # The located path is never enabled by the ABSENCE of a decision.
                    vision_grounding=bool(action_config.get("vision_grounding")),
                )
            finally:
                if closer is not None:
                    try:
                        await closer(result)
                    except Exception:
                        logger.debug("browse: session close failed", exc_info=True)

            return self._to_result(
                result, started=started, ctx=ctx, start_url=start_url, session_before=state_before
            )
        finally:
            if grant is not None and grant.granted:
                # The reason distinguishes a normal finish from the user closing the tab, taking it
                # over or a kill-switch stop; a task that never reached the loop reads `run_ended`,
                # and one whose browser opened it no tab, `no_run_tab`. Best-effort so an audit
                # hiccup never masks the run's own result.
                from personalclaw.browse.grant import revoke_grant
                from personalclaw.browse.target import release_run_tab

                try:
                    revoke_grant(grant, reason=revoked_because or _revoke_reason(result))
                except Exception:
                    logger.debug("browse: grant revoke failed", exc_info=True)
                # The run is over: its tab stays in the browser, as the operator's, and nothing
                # here reaches it any more.
                if grant.bound_tab:
                    release_run_tab(grant.bound_tab)

    # ── plumbing ─────────────────────────────────────────────────────────────

    def _mirror_sink(self, ctx: ActionContext) -> Callable[[BrowseStep, str], None]:
        """A per-step sink that relays each completed step to the live mirror.

        Bound to this step's run (``base.run_identity``; a fire's is none) so a watcher can tell
        concurrent browse runs apart. It only RELAYS what the loop already produced — the SCREENED
        URL, the rendered action line (a credential ``TYPE`` is already ``[withheld]`` by the loop),
        and the screenshot PATH — so the mirror exposes nothing the run did not already record, and
        the seam swallows a relay failure so watching a run can never break it.
        """
        run_id = run_identity(ctx, "run_id")

        def _sink(step: BrowseStep, screenshot: str) -> None:
            from personalclaw.browse.mirror import broadcast_browse_step

            broadcast_browse_step(
                {
                    "run_id": run_id,
                    "step_n": step.index,
                    "url": step.url,
                    "action": step.action,
                    "screenshot": screenshot,
                    "note": step.note,
                }
            )

        return _sink

    async def _open(
        self, action_config: dict[str, Any], ctx: ActionContext, *, cdp_url: str
    ) -> tuple[Any, Any, Any]:
        """Connect to the RESOLVED page target and wrap it in the gated session + driver.

        ``cdp_url`` arrives resolved (``browse.target.resolve_cdp_url``) rather than being read
        from ``action_config`` here: which browser a task drives is the ONE decision
        :mod:`personalclaw.browse.target` owns,
        and a second read of the config key at the connect site is how a `user_browser` task
        would end up on the gateway's profile after all.
        """
        if not cdp_url:
            raise BrowseUnavailable("no `cdp_url` is configured, so there is no browser to drive")

        from personalclaw.browse.cdp import GatedCdpSession
        from personalclaw.browse.page import CdpPageDriver
        from personalclaw.browse.transport import WebSocketCdpTransport

        transport = await WebSocketCdpTransport.connect(cdp_url)
        raw_dir = str(action_config.get("screenshot_dir") or "").strip()
        session = GatedCdpSession(
            transport,
            caller_identity=f"action:{PROVIDER_NAME}",
            source=str(getattr(ctx, "event", "") or "background"),
        )
        # The page is read and acted on through the session, so a quarantined session (one that
        # could not tear a denied document down) reads and does nothing more on that page.
        driver = CdpPageDriver(
            session.page_transport, screenshot_dir=Path(raw_dir) if raw_dir else None
        )

        async def close(result: Any = None) -> None:
            # The session's own work ends first, so nothing it still runs for a frame fails on
            # the closed socket and records a denial after the run; the socket closes however
            # that ends.
            try:
                await forget_where_it_went(session, result)
                await session.close()
            finally:
                await transport.close()

        return session, driver, close

    # ── The credential handoff ───────────────────────────────────────────────

    def _login_park(
        self, url: str, *, reason: str, ctx: ActionContext, started: float, met: bool = False
    ) -> ActionResult:
        """Park on the needs-input gate because a HUMAN must authenticate.

        ``success=True`` with ``outcome="needs_input"``, exactly like every other park: a login wall
        is not a failure, and reporting one would invite the retry machinery to re-run the task
        against a wall that will still be there.

        *met* is whether a run really met the site's sign-in page. That is noted in the profile's
        ``.meta.json`` (``sign_in_page_met``), so the next run asks before it starts. A stop before
        a run met nothing, so it never writes that word: a start page that is a sign-in page says so
        by its address, each time.

        A saved sign-in that is no longer good is ``auth_state=expired``: that is the state the
        persistent banner renders from, and writing it at the moment the wall is OBSERVED is what
        makes the banner a rendering job rather than a re-derivation.
        """
        from personalclaw.browse.handoff import (
            AUTH_STATE_EXPIRED,
            REASON_SESSION_EXPIRED,
            mark_expired,
            note_sign_in_page,
            request_login,
        )

        # The run this step is of, as its dispatch stamps it (`base.run_identity`), and empty for
        # any other dispatch, whatever its payload says. The needs-input card tolerates empty: an
        # unbound card is answerable from any surface, the correct posture for a run the user
        # started themselves.
        run_id = run_identity(ctx, "run_id")
        handoff = request_login(url, reason=reason, run_id=run_id, node_id=PROVIDER_NAME)
        if met:
            record = note_sign_in_page(url)
        elif reason == REASON_SESSION_EXPIRED:
            record = mark_expired(url, met=False)
        else:
            record = None
        if record is not None and record.auth_state == AUTH_STATE_EXPIRED:
            # The moment auth_state=expired is written, SURFACE it as a persistent
            # banner. The question itself is asked by what the park belongs to — the workflow run's
            # row, or the trigger's (`triggers.parks`) — where answering it runs this step again.
            from personalclaw.browse.mirror import surface_auth_expired

            surface_auth_expired(url)
        return ActionResult(
            success=True,
            outcome=OUTCOME_NEEDS_INPUT,
            stdout=json.dumps(handoff.to_payload()),
            stderr=handoff.sentence,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    @staticmethod
    def _read_only_sign_in_pages(result: BrowseLoopResult, start_url: str) -> bool:
        """Whether every page a run read was a sign-in page, where its start is none: the site asks
        for a sign-in, and nothing of the task was done, whatever the run says of itself.

        By the pages of its steps, not by ``visited_urls``: that begins with the start as it was
        asked for, also when the browser was sent on at once. Two steps carry the page after them,
        not the one they read: a form that was sent, and a NAVIGATE. A run with either is not
        judged. A run stopped for anything but its step limit or being stuck keeps its own
        question."""
        from personalclaw.browse.handoff import looks_like_login_url

        if not result.ok or not start_url or looks_like_login_url(start_url):
            return False
        if result.parked and result.park_reason not in (PARK_STEP_EXHAUSTED, PARK_STUCK):
            return False
        if result.submissions or any(s.action.startswith("NAVIGATE") for s in result.steps):
            return False
        return bool(result.steps) and all(looks_like_login_url(s.url) for s in result.steps)

    @staticmethod
    def _proves_a_sign_in(result: BrowseLoopResult, start_url: str) -> bool:
        """Whether a run that finished shows that the site's sign-in works: a run met its sign-in
        page, and this one did not end on one. A start page that is one says so by its address."""
        from personalclaw.browse.handoff import looks_like_login_url, sign_in_page_met

        if looks_like_login_url(start_url):
            return True
        return sign_in_page_met(start_url) and not looks_like_login_url(result.final_url)

    def _to_result(
        self,
        result: BrowseLoopResult,
        *,
        started: float,
        ctx: ActionContext,
        start_url: str = "",
        session_before: str = "",
    ) -> ActionResult:
        """Project the loop's account into the provider-agnostic ActionResult.

        A PARK is ``success=True`` with ``outcome="needs_input"``, not a failure. The run did
        real work and its notes are on stdout; reporting it failed would bury the notes under
        a red error and invite the retry machinery to start over from step 1 — paying for the
        whole task again to reach the same ceiling.
        """
        from personalclaw.browse.handoff import (
            REASON_CREDENTIAL_FIELD,
            SESSION_FRESH,
            record_login,
        )

        if result.parked and result.park_reason == PARK_LOGIN_REQUIRED:
            # The loop hit the wall MID-RUN (the agent tried to type into a credential field). Same
            # card, same gate, same sentence as the pre-run park: one handoff, two triggers.
            return self._login_park(
                start_url or result.final_url,
                reason=REASON_CREDENTIAL_FIELD,
                ctx=ctx,
                started=started,
                met=True,
            )
        if self._read_only_sign_in_pages(result, start_url):
            from personalclaw.browse.handoff import (
                REASON_NO_SESSION,
                REASON_SESSION_EXPIRED,
                load_meta,
            )

            kept = load_meta(start_url)
            ended = kept is not None and kept.last_login_at > 0
            reason = REASON_SESSION_EXPIRED if ended else REASON_NO_SESSION
            return self._login_park(start_url, reason=reason, ctx=ctx, started=started, met=True)
        if (
            result.ok
            and not result.parked
            and start_url
            and session_before != SESSION_FRESH
            and self._proves_a_sign_in(result, start_url)
        ):
            # 🔴 its own definition of "authenticated": a run met this site's sign-in page, and
            # this one completed against the site, so the session on disk WORKS. Recorded here and
            # only here, and never where no run met such a page: a `record_login` for every finished
            # run claimed a session for every public page, and one nobody called at all would leave
            # the profile permanently stale and re-prompt the user on every run.
            try:
                record_login(start_url)
            except Exception:
                logger.debug("browse: could not record the login", exc_info=True)
        duration = int((time.monotonic() - started) * 1000)
        payload = json.dumps(result.to_payload())
        if not result.ok:
            return ActionResult(
                success=False,
                stdout=payload,
                error=result.error or result.park_detail or "the browse run failed",
                duration_ms=duration,
                agent_error=AgentError(
                    code="ERR_BROWSE_FAILED",
                    what=f"browse could not pursue {result.goal!r}",
                    why=result.error or result.park_detail or "the run ended without a result",
                    fix=(
                        "check the start URL against the BROWSE egress policy, then re-run"
                        if result.park_reason == PARK_NAVIGATION_BLOCKED
                        else "check that the start URL serves a page and the run's browser can "
                        "reach it, then re-run"
                    ),
                ),
            )
        if result.parked:
            return ActionResult(
                success=True,
                stdout=payload,
                outcome=OUTCOME_NEEDS_INPUT,
                stderr=self._park_sentence(result),
                duration_ms=duration,
            )
        return ActionResult(
            success=True,
            stdout=payload,
            duration_ms=duration,
            summary=self._done_sentence(result),
        )

    @staticmethod
    def _done_sentence(result: BrowseLoopResult) -> str:
        """What a person reads on a run that finished: how far it went, where, and what it noted.

        A finished run's history row used to be its `stdout` — the loop's whole account as JSON,
        which is the right trace and not a line anyone reads. The notes are what the
        run was sent for, so they are the sentence; the JSON on `stdout` keeps everything else.

        A run that went on from its start to a sign-in page and ended there says that too, after the
        notes and past their cut: it is the one thing in it that may need a person.
        """
        from personalclaw.browse.handoff import looks_like_login_url

        start = result.visited_urls[0] if result.visited_urls else ""
        ends = looks_like_login_url(result.final_url) and not looks_like_login_url(start)
        last = " Its last page was a sign-in page." if ends else ""
        count = result.step_count
        head = f"Browse finished in {count} step{'' if count == 1 else 's'}"
        site = site_of(result.final_url)
        if site:
            head += f" at {site}"
        noted = [" ".join(n.split()).rstrip(" .;") for n in result.notes]
        noted = [n for n in noted if n]
        if not noted:
            return f"{head}, and noted nothing.{last}"
        said = filled_secrets.masked_here("; ".join(noted))  # before its cut
        if len(said) > _SUMMARY_NOTES_MAX:
            return f"{head}. Noted: {said[: _SUMMARY_NOTES_MAX - 1].rstrip(' .;')}…{last}"
        return f"{head}. Noted: {said}.{last}"

    @staticmethod
    def _park_sentence(result: BrowseLoopResult) -> str:
        """What the user reads on the parked run. A sentence, because this IS a UI surface.

        Exhaustive over the park vocabulary, and now actually so: a rail
        (``test_every_park_reason_renders_as_a_sentence_not_a_reason_code``) walks the module's own
        ``PARK_*`` constants, and it found that ``stuck`` and ``navigation_blocked`` had NEVER had a
        sentence — a parked run had been showing users "Browse stopped early (stuck)" ever since.
        That is the leak this method's own comment warns about, two reasons older than the rail, so
        the sentences are added here rather than left for the rail to keep reporting.
        """
        then = ""
        if result.park_reason == PARK_STEP_EXHAUSTED:
            head = f"Browse stopped after {result.step_count} steps without finishing"
        elif result.park_reason == PARK_BUDGET_EXHAUSTED:
            head = "Browse stopped because the model budget is spent"
        elif result.park_reason == PARK_KILLED:
            head = "Browse was stopped by the kill switch"
        elif result.park_reason == PARK_TAB_CLOSED:
            # The close check's reason is the clause: the owner closing the tab is one of several
            # ways a run loses it (the browser disconnecting is another), and each says which.
            detail = result.park_detail or "the task's tab closed"
            head = f"Browse stopped because {detail}"
        elif result.park_reason == PARK_TAKEN_OVER:
            head = "Browse paused because you brought its tab to the front to take over"
        elif result.park_reason == PARK_STUCK:
            head = "Browse stopped because it kept repeating the same action without progress"
        elif result.park_reason == PARK_NAVIGATION_BLOCKED:
            # The one park that is NOT `ok` (see `loop._park`): the first navigation never left, so
            # the run produced nothing. Worth saying plainly — the cause is a policy decision about
            # the URL, which is actionable, unlike a model that gave up.
            head = "Browse could not start because the egress policy refused the starting URL"
        elif result.park_reason == PARK_VISION_UNAVAILABLE and _holds_a_secret(result):
            head = (
                "Browse stopped: vision grounding is off while this step holds a stored secret's "
                "value, since a screenshot could show it"
            )
            then = (
                " Take the {{secret:…}} out of the start page, or turn vision grounding off for "
                "this step."
            )
        elif result.park_reason == PARK_VISION_UNAVAILABLE:
            # The honest refusal, as a sentence. `park_detail` carries the actionable half (the
            # model to pull and its licence) and is surfaced beside this; the head says WHY the run
            # could not proceed without making the user decode `vision_unavailable`.
            head = (
                "Browse needs a vision model to click this page's drawn controls (a canvas or "
                "image map), and none is bound to the image_modality use case"
            )
        elif result.park_reason == PARK_HUMAN_CHALLENGE:
            head = "Browse stopped because this page asks you to prove you are human"
        elif result.park_reason == PARK_LOGIN_REQUIRED:
            # Unreachable via this method today — a login park is answered by `_login_park`, whose
            # sentence names the site and the handoff. Kept because `_park_sentence` is the
            # exhaustive projection of the park vocabulary, and the `else` branch below would print
            # the raw reason code ("Browse stopped early (login_required)") to a user if a later
            # caller reached here first. A park reason with no sentence is a leaked identifier on a
            # product surface.
            head = "Browse stopped because the site needs you to sign in"
        else:
            head = f"Browse stopped early ({result.park_reason})"
        kept = f"{len(result.notes)} note(s) kept" if result.notes else "no notes recorded"
        return f"{head}; {kept}. Last page: {result.final_url or 'unknown'}.{then}"

    def _error(
        self,
        message: str,
        *,
        why: str,
        fix: str,
        started: float,
        code: str = "ERR_BROWSE_CONFIG",
    ) -> ActionResult:
        return ActionResult(
            success=False,
            error=message,
            duration_ms=int((time.monotonic() - started) * 1000),
            agent_error=AgentError(code=code, what=message, why=why, fix=fix),
        )


class BrowseUnavailable(RuntimeError):
    """There is no browser target to drive — a config gap, not a run failure."""


def create_provider(config: dict[str, Any] | None = None) -> BrowseActionProvider:
    """Factory the app manifest's ``implementation`` names.

    ``config`` is the extension's own provider config, handed over by
    ``providers.registry.ActionProviderHandler.create``. Accepted and ignored: browse takes its
    arguments per invocation (a goal is not a setting), and a factory that refused the argument
    would leave the manifest permanently disabled — the shape the generated provider reference
    caught the first time this signature was wrong.
    """
    return BrowseActionProvider()
