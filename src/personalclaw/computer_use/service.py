"""In-gateway dispatch for desktop computer use — the chain, in order.

This module is the only place a computer-use decision is made, and
:func:`computer_dispatch` is the only dispatchable entry point in the package. Everything
else is a step it calls, in this order:

===== ============================================ ==================================
step   what                                          owner
===== ============================================ ==================================
1      keystone enable (out-of-band document)        ``enable_state.require_enabled``
2      target-app allowlist                          ``policy.check_app``
3      index freshness (TTL) + fingerprint re-walk    :func:`_require_fresh_element`
4      secure-field / sensitive-text screen           ``policy.check_input_target``
5      SEL audit — records, never decides             ``gate.require_computer_use``
6      platform driver, as a ceilinged subprocess     :func:`_run_driver`
7      re-snapshot + redact the result                :func:`_redact_result`
===== ============================================ ==================================

**Composition is this module's job, and the ORDER is the substance of it.** Steps 2/4/5
first shipped as three correct, tested, and provably inert functions — an audit
censused the production callers and found zero, which is why
``tests/rails/test_computer_use_call_sites.py`` exists. Wiring them is therefore not "add three
calls": a screen that runs after the driver has already pressed the button is not a screen, so
``test_the_chain_runs_every_screen_before_the_acting_driver_call`` records the actual sequence
at runtime and asserts it, rather than asserting that each step happened somewhere.

**Why the re-walk (step 3) is allowed to touch the driver before step 4 runs.** It is a READ,
and ``policy.check_input_target``'s own docstring requires it: the screen must see *"the
element that will be typed into, not a stale row describing something the user has since
replaced"*. So the element handed to step 4 comes from the re-walk, never from the stored
snapshot. The ordering rail states this precisely — every screen precedes the **acting** driver
call, and the only driver interaction before them is the re-walk.

**Exactly one SEL row per attempt, and the allowed path writes one too.** This was left
open by design: ``policy`` raises without recording, because ``gate`` is a separate step *a
caller must remember* — and this module is that caller. Every exit from the chain passes
through :func:`_audit` exactly once: a refusal records ``outcome="denied"`` with the refusal's
stable code, and an approved attempt records ``outcome="approved"`` **before** the driver runs.
Before, not after, for the reason the audit is step 5: a driver that wedges, is
killed by its ceiling, or crashes the machine must still have left evidence that the attempt
was made and permitted. The consequence is deliberate — the row records the *verdict*, not the
outcome of the action, and a driver failure is reported to the caller rather than written as a
second row. One attempt, one row, so "every attempt is audited" stays countable.

**The driver is a subprocess, not an import.** The driver runs as a ceilinged
spawn so *a wedged/looping driver is bounded by the kernel, not just a userspace timeout*.
The macOS accessibility FFI runs inside a harness —
:mod:`personalclaw.computer_use.driver_host`, spawned through
``sandbox.create_subprocess_limited`` (the one seam that carries the resource ceiling) with a
userspace timeout on top. Today that child answers every operation with a typed
"no accessibility driver for this platform" refusal, which is an honest refusal reached through
the real spawn — not a stub the dispatch fakes on the driver's behalf.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass
from typing import Any, NoReturn

from personalclaw.cancellation import kill_timed_out
from personalclaw.computer_use import enable_state, gate, overlay, policy
from personalclaw.computer_use.tools import TOOLS_BY_NAME, ToolSpec
from personalclaw.errors import AgentError

logger = logging.getLogger(__name__)

ERR_UNKNOWN_TOOL = "ERR_COMPUTER_USE_UNKNOWN_TOOL"
ERR_BAD_ARGUMENT = "ERR_COMPUTER_USE_BAD_ARGUMENT"
ERR_STALE_INDEX = "ERR_COMPUTER_USE_STALE_INDEX"
ERR_DRIVER_UNAVAILABLE = "ERR_COMPUTER_USE_DRIVER_UNAVAILABLE"
ERR_DRIVER_FAILED = "ERR_COMPUTER_USE_DRIVER_FAILED"
ERR_AX_PERMISSION = "ERR_COMPUTER_USE_AX_PERMISSION"
ERR_PLATFORM_UNSUPPORTED = "ERR_COMPUTER_USE_PLATFORM_UNSUPPORTED"
ERR_REAL_POINTER_REFUSED = "ERR_COMPUTER_USE_REAL_POINTER_REFUSED"

#: The codes the driver child may name for itself. An allowlist, still — the reasoning in
#: :func:`_run_driver` is that a child able to pick any code could dress a failure up as a
#: verdict the policy never reached. Every member is a REFUSAL the child is the only party able
#: to determine: it alone re-walked the tree at the moment of acting (stale index), it alone
#: asked the OS whether input access is granted (accessibility permission), and it alone resolved
#: which platform driver this machine actually has (the Windows/Linux refusal — the parent
#: never imports a driver, so it cannot know). A child naming one of these can only cause a
#: refusal, never an approval, and the "approved" audit row is already written before the child
#: runs — so honouring them cannot alter a decision, only explain it.
#:
#: the ``ERR_COMPUTER_USE_UNATTENDED_NOT_GRANTED`` is deliberately ABSENT, and the absence
#: is the rule working rather than an oversight: that refusal is decided in the parent, at step
#: 4b, before any child exists. A child able to name it could dress a driver crash up as a
#: policy verdict the parent never reached — the exact substitution this allowlist exists to
#: prevent — so it stays out, and a child that names it anyway is flattened to
#: ``ERR_COMPUTER_USE_DRIVER_FAILED`` like any other code it has no standing to claim.
_CHILD_CODES = (
    ERR_DRIVER_UNAVAILABLE,
    ERR_DRIVER_FAILED,
    ERR_AX_PERMISSION,
    ERR_STALE_INDEX,
    ERR_PLATFORM_UNSUPPORTED,
)

#: How long a snapshot's element indices stay actable, in seconds.
#:
#: A bound, so it is tested from both sides: at exactly this age the call proceeds, one tick
#: past it refuses (``test_an_index_at_the_ttl_boundary_still_acts`` /
#: ``test_an_index_one_tick_past_the_ttl_refuses``). Thirty seconds is short enough that a
#: human who has moved on has almost certainly invalidated the tree, and long enough for a
#: model to read a snapshot and decide. The comparison is ``<=``: the boundary belongs to the
#: side that still works, because a bound that refuses *at* its documented value teaches
#: operators the documented value is wrong.
SNAPSHOT_TTL_SECS = 30.0

#: How many snapshots stay actable at once. A ceiling on memory a model can grow by looping on
#: ``computer_snapshot``; the oldest is evicted, and acting on an evicted id refuses visibly
#: (as a stale index) rather than silently acting on the wrong tree.
MAX_LIVE_SNAPSHOTS = 16

#: Userspace bound on one driver operation. The kernel ceiling on the spawn is the real
#: containment; this is what turns a wedged child into a legible refusal instead of a
#: gateway request that never answers.
DRIVER_TIMEOUT_SECS = 20.0

#: The child module the driver runs in. Named here rather than in :func:`_driver_argv` so the
#: spawn-ceiling census and the tests can name the same string this module executes.
DRIVER_CHILD_MODULE = "personalclaw.computer_use.driver_host"

#: Click methods, and which of them touch a pointer. ``auto`` is the default and the only
#: value that resolves to a pure accessibility press — coordinate/global paths
#: must be explicitly named by the model, and ``auto`` never resolves onto them.
_CLICK_METHODS = ("auto", "located", "global")
_POINTER_METHODS = ("located", "global")

#: The click methods that move the operator's real pointer, refused in the dispatch before
#: anything is screened or posted (:func:`_refuse_the_real_pointer`), and again in the driver:
#: such input cannot yet be held to the application the call names.
_REAL_POINTER_METHODS = ("global",)

#: The click methods that run: the ones a refusal suggests, and the ones the tool's schema offers.
_WORKING_CLICK_METHODS = tuple(m for m in _CLICK_METHODS if m not in _REAL_POINTER_METHODS)


class ComputerUseRefusal(Exception):
    """The dispatch refused. Carries an :class:`AgentError`, like the other two refusals.

    A third exception class beside ``ComputerUseDisabled`` and ``ComputerUsePolicyRefusal``
    rather than a reuse of either: those two mean "the keystone says no" and "the policy says
    no", and this one means "the request is not one this chain can run" (unknown tool, missing
    argument, expired index, absent driver). Collapsing them would make the handler unable to
    tell an operator-fixable refusal from a model-fixable one — and they carry different FIX
    lines for exactly that reason. All three are discriminated by
    :attr:`AgentError.code`, and the dispatch catches all three in one place.

    ``app`` is the target the refusal already knows about, for the SEL row (#2570). Some
    refusals are raised *inside* a helper that has resolved the target the dispatch has not yet
    assigned — ``_resolve_snapshot``'s past-TTL branch holds the snapshot it just read the app
    off — and the audit is written by the handler, which has only what the chain got as far as
    setting. Carrying it on the exception is what lets the row name its target without the
    dispatch having to guess or the helper having to return through a raise. Left ``""`` where
    there genuinely is no target: an unknown snapshot id points at nothing, and inventing an app
    for it would be a worse record than the empty one.
    """

    def __init__(self, error: AgentError, *, app: str = "") -> None:
        super().__init__(error.render())
        self.error = error
        self.app = app


@dataclass(frozen=True)
class Snapshot:
    """One accessibility walk, as the dispatch remembers it between calls.

    ``fingerprint`` is the driver's own summary of the tree it walked. It is stored and
    compared, never recomputed here: the dispatch has no accessibility API and a fingerprint it
    derived from the *stored* elements would compare a value against itself and always agree —
    a check that cannot fail, which is the defect shape this codebase keeps finding.
    """

    snapshot_id: str
    app: str
    fingerprint: str
    taken_at: float
    elements: tuple[dict[str, Any], ...]


#: Live snapshots, newest last. Process-local: an index is a handle on a window the *gateway*
#: walked, so it cannot outlive the process that walked it, and persisting one would let a
#: restart resurrect indices pointing at a desktop that has since changed completely.
_SNAPSHOTS: dict[str, Snapshot] = {}


def reset_snapshots() -> None:
    """Drop every live snapshot. For tests, and for a keystone re-read after a restart."""
    _SNAPSHOTS.clear()


def live_snapshots() -> tuple[Snapshot, ...]:
    """The live snapshots, oldest first — a READ-ONLY handle for the live view.

    Exists so :mod:`personalclaw.computer_use.render` can mirror what the model already read
    without reaching into ``_SNAPSHOTS`` — a private a view module holding would be a view
    module that can also mutate the store an acting index resolves against. Returns an
    immutable tuple of frozen dataclasses: the caller can render everything and change
    nothing, which is "the human-facing views grant nothing" stated as a type.
    """
    return tuple(_SNAPSHOTS.values())


def _refuse(
    code: str,
    *,
    what: str,
    why: str,
    fix: str,
    suggestions: tuple[str, ...] = (),
    app: str = "",
) -> NoReturn:
    """Raise one refusal with the three lines a model can act on.

    Typed ``NoReturn`` so every call site is a real terminator to the type checker as well as
    at runtime — otherwise each one needs a dead ``raise`` after it to convince mypy, and a
    dead raise is indistinguishable from a guard someone forgot to finish.

    ``app`` is for the refusals raised where the target is already known but the dispatch has
    not recorded it yet — see :class:`ComputerUseRefusal`. It changes no decision; it only
    reaches the SEL row.
    """
    raise ComputerUseRefusal(
        AgentError(code=code, what=what, why=why, fix=fix, suggestions=suggestions), app=app
    )


def _audit(
    *,
    tool: str,
    app: str,
    outcome: str,
    error: str,
    source: str,
    identity: str,
    point: dict[str, float] | None = None,
) -> None:
    """Step 5. Write exactly one SEL row for this attempt. Never decides, never raises.

    Every exit from the chain reaches here once — the refusal paths with ``outcome="denied"``
    and the approved path with ``outcome="approved"``. ``metadata`` carries only the point a
    click was aimed at (:func:`_point`), never the tool's other arguments: ``gate`` would reduce
    any string to a shape summary anyway (window titles and typed text are personal data the
    SEL does not redact), so passing them would buy nothing and read as though it did.
    """
    gate.require_computer_use(
        tool=tool,
        app=app,
        outcome=outcome,
        error=error,
        source=source or "background",
        caller_identity=identity,
        metadata=point or None,
    )


def _point(tool: str, params: dict[str, Any]) -> dict[str, float]:
    """The point a coordinate click was aimed at, for its audit row: each of ``x`` and ``y`` the
    call gave as a finite number. A click names its method in the row's ``operation``
    (:func:`_operation`) and its point here, allowed or refused; an element press, or a method
    that does not exist, carries none. Total, like the audit it feeds: no value raises."""
    if _operation(tool, params) == tool:
        return {}
    point: dict[str, float] = {}
    for key in ("x", "y"):
        value = params.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and _finite(value):
            point[key] = value
    return point


def _finite(value: float) -> bool:
    """Whether *value* is a finite number. An integer past the float range is not one, and
    ``math.isfinite`` raises on it rather than say so."""
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def _refuse_the_real_pointer(params: dict[str, Any]) -> None:
    """Refuse a click method that moves the operator's real pointer (:data:`_REAL_POINTER_METHODS`).

    Before the allowlist, the snapshot and the driver, so nothing is screened, walked or posted
    for it. The method is still a known one, so the refusal says what to use instead rather than
    that it does not exist.
    """
    if _click_method(params) not in _REAL_POINTER_METHODS:
        return
    app = params.get("app")
    _refuse(
        ERR_REAL_POINTER_REFUSED,
        what="The 'global' click method is refused: it moves your real pointer.",
        why="Input through the real pointer cannot yet be held to the application the call names.",
        fix=(
            "Use 'auto' to press the element by index, or 'located' to click a point in the "
            "named application without moving the pointer."
        ),
        suggestions=_WORKING_CLICK_METHODS,
        app=app if isinstance(app, str) else "",
    )


def _refusal_app(exc: Exception) -> str:
    """The target a refusal knows about, when the dispatch had not recorded one yet (#2570).

    Only :class:`ComputerUseRefusal` carries this — the keystone and the policy are both handed
    the app by the dispatch, so they never know one it does not. Narrowed by type rather than by
    ``getattr`` so a future exception growing an unrelated ``app`` attribute cannot start
    supplying audit rows by accident.
    """
    return exc.app if isinstance(exc, ComputerUseRefusal) else ""


def _spec(tool: str) -> ToolSpec:
    """The tool's declaration, or a refusal naming the seven that exist."""
    spec = TOOLS_BY_NAME.get(tool)
    if spec is None:
        _refuse(
            ERR_UNKNOWN_TOOL,
            what=f"{tool!r} is not a computer-use tool.",
            why=(
                "The dispatch accepts exactly the seven tools the surface declares; a name it "
                "does not know cannot be given a safe meaning by guessing."
            ),
            fix="Call one of the tools listed below.",
            suggestions=tuple(sorted(TOOLS_BY_NAME)),
        )
    return spec


def _string_arg(params: dict[str, Any], key: str, *, tool: str) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value.strip():
        _refuse(
            ERR_BAD_ARGUMENT,
            what=f"{tool} needs a non-empty string {key!r}.",
            why=f"Got {type(value).__name__}, which names no target.",
            fix=f"Pass {key!r} as a string.",
        )
    return str(value).strip()


def _int_arg(params: dict[str, Any], key: str, *, tool: str) -> int:
    value = params.get(key)
    # bool is an int in Python and True would read as index 1 — a caller that passed a flag
    # where an index goes has made a mistake worth reporting, not one worth silently honouring.
    if isinstance(value, bool) or not isinstance(value, int):
        _refuse(
            ERR_BAD_ARGUMENT,
            what=f"{tool} needs an integer {key!r}.",
            why=f"Got {type(value).__name__}.",
            fix=f"Pass {key!r} as a zero-based integer index.",
        )
    return int(value)


def _now() -> float:
    """The clock the TTL reads. A named seam so a test can move time without sleeping."""
    return time.monotonic()


def _remember(app: str, fingerprint: str, elements: list[dict[str, Any]]) -> Snapshot:
    """Store one walk and return its handle, evicting the oldest past the ceiling."""
    snap = Snapshot(
        snapshot_id=uuid.uuid4().hex[:16],
        app=app,
        fingerprint=str(fingerprint),
        taken_at=_now(),
        elements=tuple(elements),
    )
    _SNAPSHOTS[snap.snapshot_id] = snap
    while len(_SNAPSHOTS) > MAX_LIVE_SNAPSHOTS:
        _SNAPSHOTS.pop(next(iter(_SNAPSHOTS)))
    # A walk is the desktop in use: the dashboard's live view is shown while it is.
    overlay.announce_activity()
    return snap


def _stale(snapshot_id: str, *, tool: str, detail: str, app: str = "") -> NoReturn:
    """One code, three causes — and only two of the three have a target to name.

    ``app`` is passed by the callers that hold the snapshot (the past-TTL branch and the
    changed-fingerprint re-walk), so the SEL row records *which app* the refused index was
    about. The unknown/evicted-id branch leaves it empty on purpose: an id that was never live
    in this gateway names no window, and filling that row in with a guess would make the audit
    less true rather than more complete (#2570).
    """
    _refuse(
        ERR_STALE_INDEX,
        what=f"Snapshot {snapshot_id!r} can no longer be acted on: {detail}.",
        why=(
            "An element index only means anything against the tree it came from. Acting on a "
            "stale index would press whatever now sits at that position, which is how an "
            "automation clicks the wrong button."
        ),
        fix=f"Call computer_snapshot again and use the new index for {tool}.",
        app=app,
    )


def _resolve_snapshot(tool: str, params: dict[str, Any]) -> Snapshot:
    """Step 3a — the half of index freshness that needs no driver: which tree, and how old.

    Split out and run BEFORE ``policy.check_app`` on purpose. The app an acting call targets is
    a property of the snapshot, not of the arguments — a caller able to re-assert it could pass
    an allowlisted name beside an index taken from a window that was never allowlisted. So the
    id resolves first, and the *stored* app is what step 2 screens. Nothing here touches the
    desktop, so an off-limits app is still learned before any window is walked, which is the
    ordering ``policy.check_app``'s docstring asks for.
    """
    snapshot_id = _string_arg(params, "snapshot_id", tool=tool)
    snap = _SNAPSHOTS.get(snapshot_id)
    if snap is None:
        _stale(snapshot_id, tool=tool, detail="no such snapshot is live in this gateway")
    age = _now() - snap.taken_at
    if age > SNAPSHOT_TTL_SECS:
        # ``app=snap.app`` is what stops this refusal writing an anonymous audit row (#2570).
        # This branch raises before the dispatch's ``app = snap.app`` runs, so without it the
        # SEL row for a past-TTL refusal carried ``resources=''`` while a changed-fingerprint
        # refusal — same code, same tool, one step later — carried the app. The row was present
        # either way, so every count-based check stayed green over a record that had lost the
        # thing it was about.
        _stale(
            snapshot_id,
            tool=tool,
            detail=f"it is {age:.1f}s old and indices expire after {SNAPSHOT_TTL_SECS:.0f}s",
            app=snap.app,
        )
    return snap


async def _require_fresh_element(
    tool: str, snap: Snapshot, params: dict[str, Any]
) -> dict[str, Any]:
    """Step 3b. Re-walk *snap*'s app, confirm the fingerprint, and return the CURRENT element.

    Two refusals, both fail-closed: a fingerprint the re-walk no longer matches, and an index
    outside the tree that came back. Returns the element from the **re-walked** tree, never the
    stored one, so step 4 screens exactly what step 6 will touch — which is the ordering
    ``policy.check_input_target``'s docstring requires (*"the element screened is the element
    that will be typed into, not a stale row"*).
    """
    index = _int_arg(params, "element_index", tool=tool)
    fresh = await _run_driver("snapshot", {"app": snap.app}, tool=tool)
    if str(fresh.get("fingerprint") or "") != snap.fingerprint:
        _stale(
            snap.snapshot_id,
            tool=tool,
            detail="the window has changed since it was walked",
            app=snap.app,
        )
    raw = fresh.get("elements")
    elements = list(raw) if isinstance(raw, list) else []
    if not 0 <= index < len(elements):
        _refuse(
            ERR_BAD_ARGUMENT,
            what=f"element_index {index} is outside snapshot {snap.snapshot_id!r}.",
            why=f"That window exposes {len(elements)} element(s), indexed 0..{len(elements) - 1}.",
            fix="Use an index from the snapshot's own element list.",
        )
    element = elements[index]
    if not isinstance(element, dict):
        _refuse(
            ERR_BAD_ARGUMENT,
            what=f"element {index} of snapshot {snap.snapshot_id!r} is not an element object.",
            why=f"The driver described it as {type(element).__name__}.",
            fix="Re-snapshot; if it persists the driver is producing malformed elements.",
        )
    return element


def _driver_argv() -> list[str]:
    """The child's argv. The ceiling is prepended by ``create_subprocess_limited``, not here.

    ``sys.executable -m <module>`` rather than a console script: the gateway may be running
    from a venv whose ``bin`` is not on ``PATH``, and a driver that silently resolved to a
    *different* interpreter's PersonalClaw would read the wrong home — the wrong keystone.
    """
    from personalclaw.self_update import python_child_argv

    return python_child_argv(DRIVER_CHILD_MODULE)


async def _run_driver(op: str, payload: dict[str, Any], *, tool: str) -> dict[str, Any]:
    """Step 6 (and step 3's read). Run one operation in a ceilinged child process.

    ``sandbox.create_subprocess_limited`` is the repo's single seam for an agent-influenced
    spawn — it prepends the post-exec ceiling shim and never uses ``preexec_fn``, so
    the gateway's event loop is not forked. ``tests/test_spawn_ceiling_audit.py`` classifies
    this call site as ceiling-wrapped, which is what keeps the ceiling from being quietly
    dropped later.

    Every failure mode becomes a typed refusal, never a silent empty result: a timeout, a
    non-zero exit, unparseable output, and the child's own "no driver for this platform" all
    reach the model as WHAT/WHY/FIX. An unsupported platform
    reports a typed refusal, *never a silent no-op or a simulated success*.
    """
    from personalclaw.sandbox import PROFILE_TOOL, create_subprocess_limited

    # The operation is the dispatch's, written last.
    request = json.dumps({**payload, "op": op}).encode()
    proc = None
    try:
        proc = await create_subprocess_limited(
            *_driver_argv(),
            profile=PROFILE_TOOL,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(request), timeout=DRIVER_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        # The refusal below PROMISED "the child was killed rather than left running" and
        # nothing killed it: the driver — the one child in this tree that holds the
        # operator's physical input layer — stayed alive, still able to move the mouse,
        # after the tool call had already reported failure. kill_timed_out makes the
        # sentence true. No start_new_session: the driver is a single process that does
        # not fork, so the owner's single-pid fallback is the right signal.
        if proc is not None:
            await kill_timed_out(proc)
        _refuse(
            ERR_DRIVER_FAILED,
            what=f"The desktop driver did not answer {tool} within " f"{DRIVER_TIMEOUT_SECS:.0f}s.",
            why=(
                "The child was killed rather than left running. A driver that stops answering "
                "must not turn into a request that never returns."
            ),
            fix="Retry once; if it repeats, the target application is not responding to the "
            "accessibility API.",
        )
    except Exception as exc:  # noqa: BLE001 - a failed spawn is a reported refusal
        logger.debug("computer-use driver spawn failed for %s", tool, exc_info=True)
        _refuse(
            ERR_DRIVER_FAILED,
            what=f"The desktop driver could not be started for {tool}.",
            why=f"{type(exc).__name__}: {exc}",
            fix="Check the gateway log; the driver runs as a separate ceilinged process.",
        )

    try:
        answer = json.loads(stdout.decode() or "{}")
    except Exception:
        answer = None
    from personalclaw.sandbox import open_file_limit_words

    if not isinstance(answer, dict):
        limit = open_file_limit_words(
            stderr.decode(errors="replace"), child="the desktop computer-use driver"
        )
        _refuse(
            ERR_DRIVER_FAILED,
            what=f"The desktop driver returned no usable answer for {tool}.",
            why=f"exit={proc.returncode} stderr={stderr.decode()[:200]!r}",
            fix=limit or "Check the gateway log; this is a driver defect, not a policy refusal.",
        )
    err = answer.get("error")
    if err:
        # The child's code is honoured only when it is one of the refusals in _CHILD_CODES.
        # Anything else is reported as a driver failure rather than forwarded: a child able to
        # name an arbitrary code could dress a failure up as, say, a policy refusal, and the
        # audit row would then record a verdict the policy never reached.
        detail = str(err.get("message") or err) if isinstance(err, dict) else str(err)
        raw_code = str(err.get("code") or "") if isinstance(err, dict) else ""
        limit = open_file_limit_words(detail, child="the desktop computer-use driver")
        _refuse(
            raw_code if raw_code in _CHILD_CODES else ERR_DRIVER_FAILED,
            what=f"{tool} could not run: {detail}",
            why=str(err.get("why") or "") if isinstance(err, dict) else "",
            fix=limit
            or (str(err.get("fix") or "See the gateway log.") if isinstance(err, dict) else ""),
        )
    return answer


def _redact_result(spec: ToolSpec, result: dict[str, Any]) -> dict[str, Any]:
    """Step 7. Narrow and redact what goes back to the model.

    Two jobs, both fail-closed:

    * ``computer_list_apps`` is narrowed to the operator's allowlist, and reports how many
      applications were withheld. An armed machine granting "drive TextEdit" should not
      thereby disclose the full list of what the operator has open; the count keeps the
      narrowing honest instead of pretending nothing was hidden.
    * every string a driver produced is passed through
      :func:`personalclaw.security.redact_credentials`, this codebase's one definition of
      credential-shaped text. A field value the system redacts on the way out of a log is one
      it must not hand to a model out of a window.
    """
    from personalclaw.security import redact_credentials

    def scrub(value: Any) -> Any:
        if isinstance(value, str):
            cleaned, _warnings = redact_credentials(value)
            return cleaned
        if isinstance(value, dict):
            return {key: scrub(item) for key, item in value.items()}
        if isinstance(value, list):
            return [scrub(item) for item in value]
        return value

    out = dict(result)
    if spec.name == "computer_list_apps":
        allowed = {name.strip() for name in enable_state.allowed_apps()}
        apps = out.get("apps")
        apps = apps if isinstance(apps, list) else []
        kept = [app for app in apps if isinstance(app, str) and app.strip() in allowed]
        out["apps"] = kept
        out["withheld"] = len(apps) - len(kept)
    return dict(scrub(out))


def _click_method(params: dict[str, Any]) -> str:
    """Resolve the click method. ``auto`` NEVER becomes a pointer method.

    That rule in one function: an absent or empty method is ``auto`` (an accessibility press,
    no pointer involved), and a coordinate method is reachable only by a model naming it. The
    method that moves the real pointer is refused in the dispatch and again in the driver, until
    such input can be held to the named application. Resolution never *widens* — there is no
    fallback from ``auto`` to a coordinate click when an element press is unavailable, because
    that fallback is how a cursor moves by accident.
    """
    raw = params.get("click_method")
    method = raw.strip() if isinstance(raw, str) and raw.strip() else "auto"
    if method not in _CLICK_METHODS:
        _refuse(
            ERR_BAD_ARGUMENT,
            what=f"{method!r} is not a click method.",
            why="Only the declared methods exist, and an unknown one cannot be resolved safely.",
            fix="Use 'auto' unless you specifically need a coordinate click.",
            suggestions=_WORKING_CLICK_METHODS,
        )
    return method


def _operation(tool: str, params: dict[str, Any]) -> str:
    """The SEL ``operation`` for this attempt — per-tool, and per pointer method.

    The pointer paths must be distinguishable in the audit, and ``SecurityEvent``
    documents ``tool_kind`` as a *category*, so the
    distinctness lives in ``operation``, which is the field documented to hold the tool name.
    A coordinate click is therefore one filter away from every other click, on the allowed row
    and on a refused one alike.
    """
    if tool == "computer_click":
        method = params.get("click_method")
        method = method.strip() if isinstance(method, str) and method.strip() else "auto"
        if method in _POINTER_METHODS:
            return f"{tool}:{method}"
    return tool


async def computer_dispatch(
    tool: str,
    params: dict[str, Any] | None = None,
    *,
    source: str = "",
    caller_identity: str = "",
) -> dict[str, Any]:
    """Run one computer-use call through the whole chain. The ONLY entry point.

    Raises :class:`~personalclaw.computer_use.enable_state.ComputerUseDisabled`,
    :class:`~personalclaw.computer_use.policy.ComputerUsePolicyRefusal` or
    :class:`ComputerUseRefusal` — all three carrying an :class:`AgentError` — so the HTTP
    handler renders one envelope and the model reads one voice. Returns the driver's result,
    narrowed and redacted, on success.

    The keystone is the first statement executed, which is what
    ``test_every_computer_use_entry_point_guards_first`` requires of every ``computer_*``
    function in this package. It is wrapped only so a refusal is *audited* before it
    propagates: the guarantee is "every attempt, allowed or refused, produces a SEL record",
    and an unaudited keystone refusal would leave the most interesting attempt of all — one
    made against a machine the operator never armed — with no trace.
    """
    try:
        enable_state.require_enabled(tool)
    except enable_state.ComputerUseDisabled as exc:
        asked = params if isinstance(params, dict) else {}
        _audit(
            tool=_operation(tool, asked),
            app="",
            outcome="denied",
            error=exc.error.code,
            source=source,
            identity=caller_identity,
            point=_point(tool, asked),
        )
        raise

    args = dict(params or {})
    app = ""
    snap: Snapshot | None = None
    try:
        spec = _spec(tool)
        if spec.name == "computer_click":
            _refuse_the_real_pointer(args)  # step 1b — before anything is screened
        # A coordinate click carries no element index — the coordinate path is reserved for
        # canvas/custom-drawn UI that exposes no addressable element, so there is nothing to
        # index. It is NOT a bypass of the chain: the method must be named by the model, the
        # app must be named and allowlisted, and the attempt is audited under its own
        # ``operation`` so a coordinate click is one filter away from every ordinary click.
        by_index = spec.screen_index
        if spec.name == "computer_click" and _click_method(args) in _POINTER_METHODS:
            by_index = False
        if by_index:
            snap = _resolve_snapshot(tool, args)  # step 3a — which tree, and how old
            app = snap.app
        elif spec.screen_app:
            app = _string_arg(args, "app", tool=tool)
        if spec.screen_app:
            policy.check_app(app, tool=tool)  # step 2 — before any window is walked
        element: dict[str, Any] = {}
        if by_index and snap is not None:
            element = await _require_fresh_element(tool, snap, args)  # step 3b — re-walk
        if spec.screen_input_target:
            policy.check_input_target(element, tool=tool)  # step 4
        # Step 4b — the approval ladder. LAST screen before the approved row, and
        # unconditional: it is the only screen that is about the CALLER rather than the target,
        # so there is no tool for which it does not apply. `computer_list_apps` is deliberately
        # included — enumerating somebody's open windows is the reconnaissance half of driving
        # them, and it is the one call an unattended run would make first.
        policy.check_autonomy(tool, caller_identity=caller_identity)
    except (
        enable_state.ComputerUseDisabled,
        policy.ComputerUsePolicyRefusal,
        ComputerUseRefusal,
    ) as exc:
        # ``app`` is whatever the chain got as far as assigning; a refusal raised before that
        # assignment may still know the target (#2570) and carries it, so the denied row names
        # what it was about rather than nothing. Local first: once the dispatch has resolved the
        # app, that is the value every other row in this attempt used.
        _audit(
            tool=_operation(tool, args),
            app=app or _refusal_app(exc),
            outcome="denied",
            error=exc.error.code,
            source=source,
            identity=caller_identity,
            point=_point(tool, args),
        )
        raise

    _audit(  # step 5 — the ALLOWED row, written before the driver runs
        tool=_operation(tool, args),
        app=app,
        outcome="approved",
        error="",
        source=source,
        identity=caller_identity,
        point=_point(tool, args),
    )

    if spec.acts:
        # Feed the cursor-motion overlay. Observation ONLY, after every screen and
        # the approved audit row, BEFORE the driver acts (so "where a click WILL land" is the
        # true tense even for a driver that then wedges). `observe_action` never raises and
        # never returns a value this chain reads, so it cannot become a step of the decision;
        # it is deliberately absent from the ordering rails' watched sets because it is not
        # part of the chain — remove it and every screen still runs identically.
        overlay.observe_action(tool=spec.name, app=app, element=element, params=args)

    # Only what the tool declares, and the app and fingerprint the dispatch resolved.
    driver_payload = {key: value for key, value in args.items() if key in spec.parameters}
    if snap is not None:
        driver_payload["app"] = snap.app
        driver_payload["fingerprint"] = snap.fingerprint
    result = await _run_driver(_driver_op(spec), driver_payload, tool=tool)  # step 6
    if spec.name == "computer_snapshot":
        elements = result.get("elements")
        stored = _remember(
            app,
            str(result.get("fingerprint") or ""),
            list(elements) if isinstance(elements, list) else [],
        )
        result = {**result, "snapshot_id": stored.snapshot_id, "app": stored.app}
    return _redact_result(spec, result)  # step 7


def _driver_op(spec: ToolSpec) -> str:
    """The driver-side operation name: the tool name without its ``computer_`` prefix.

    Derived rather than tabulated. A second table mapping seven tools to seven ops is a second
    place to add a tool and forget, and the failure would be silent — a missing entry would
    read as "no operation" rather than as an error.
    """
    return spec.name[len("computer_") :]
