"""The confirmation-gate emission call site.

The `ConfirmationRequest` record and its verbs existed, and the events had a channel.
Neither was
emitted by a running gate — a run could park on an approval and the ledger would show
`workflow_needs_input` and nothing typed, so "how long did this gate wait" and "who answered it" had
no answer in the run's own history.

Both halves now fire from the controller, and the placement is the whole design:

* **PENDING rides `gate_answers.ensure_continuation`**, which already dedups on `(path, epoch)`.
  The watchdog polls a waiting run repeatedly; a second emission site would put one "awaiting
  approval" row per poll into the ledger for a single question. Measured below: a re-poll leaves the
  count at 1.
* **RESOLVED fires AFTER the claim is won and the epoch checked.** Emitting earlier would log an
  approval for a race the caller LOST, and the audit would show two people approving one gate.

The id is derived from `(run, step, epoch)` — the step being its instance path, which names a loop's
cycle — and which ask of that step it is, via the shipped `confirmation.request_id`, never from the
resume token — and minted ONCE, with the ask, and carried
on its continuation, so the resolving half cites the id the pending half was written with rather
than deriving one again (`test_workflows_each_ask_keeps_its_own_record` drives the second ask).
"""

import asyncio

import live_runs
import pytest

from personalclaw.approval_answer import YOU
from personalclaw.ledger import outcomes
from personalclaw.workflows import gate_answers
from personalclaw.workflows.confirmation import ConfirmationType, request_id
from personalclaw.workflows.journal import CONFIRMATION_PENDING, CONFIRMATION_RESOLVED, ledger

pytestmark = pytest.mark.deep


def _spec(gate_config: dict) -> dict:
    return {
        "name": "t",
        "root": {
            "kind": "sequence",
            "id": "s",
            "children": [
                {"kind": "gate", "id": "approve", "config": gate_config},
                {
                    "kind": "action",
                    "id": "after",
                    "config": {"provider": "bash", "with": {"command": "true"}},
                },
            ],
        },
    }


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    from personalclaw.workflows import store as wstore

    monkeypatch.setattr(wstore, "config_dir", lambda: tmp_path)
    from personalclaw.action_providers import registry as apreg

    apreg._ensure_default_providers_registered()
    yield


async def _park_on_gate(gate_config: dict, run_id: str = "r-1"):
    """Start a run and let it park on its gate. Returns `(controller, continuations)`."""
    from personalclaw.workflows import store as wstore
    from personalclaw.workflows.controller import EngineServices, RunController
    from personalclaw.workflows.human_input import list_continuations
    from personalclaw.workflows.models import WorkflowRun

    run = WorkflowRun(id=run_id, workflow_name="t")
    wstore.create(run)
    controller = live_runs.started(
        RunController(run, _spec(gate_config), services=EngineServices())
    )
    await controller.start()
    for _ in range(80):
        await asyncio.sleep(0.05)
        if run.status.value in ("needs_input", "paused"):
            break
    return controller, list_continuations(run_id)


def _rows(kind: str, run_id: str = "r-1") -> list[dict]:
    return [r for r in ledger(run_id) if r["kind"] == kind]


APPROVAL = {"kind": "approval", "prompt": "ok to ship?"}


# ── the pending half ──


def test_a_parked_gate_EMITS_a_pending_confirmation():
    """Before this, a run could park on an approval and its own history said nothing typed about
    it — so "how long did this gate wait" had no answer."""

    async def go():
        await _park_on_gate(APPROVAL)

    live_runs.run(go())
    rows = _rows(CONFIRMATION_PENDING)
    assert len(rows) == 1
    assert rows[0]["node_id"] == "approve"
    assert rows[0]["confirmation_id"].startswith("cr-")


def test_a_RE_POLL_does_not_emit_a_second_pending_row():
    """The watchdog polls a waiting run repeatedly. Riding `gate_answers.ensure_continuation`'s
    existing `(path, epoch)` dedup means one row per QUESTION, not one per poll — a separate
    emission site
    would have had to re-derive that, and would have got it wrong."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        before = len(_rows(CONFIRMATION_PENDING))
        gate_answers.ensure_continuation(controller, conts[0].instance_path)
        return before, len(_rows(CONFIRMATION_PENDING))

    before, after = live_runs.run(go())
    assert (before, after) == (1, 1)


def test_the_pending_row_classifies_an_ORDINARY_approval():
    async def go():
        await _park_on_gate(APPROVAL)

    live_runs.run(go())
    assert _rows(CONFIRMATION_PENDING)[0]["confirmation_kind"] == ConfirmationType.APPROVAL.value


def test_a_DESTRUCTIVE_gate_is_a_different_confirmation_TYPE():
    """They have different expiry policies (auto-reject vs hold) and only the ordinary one may
    be muted — so classifying a deletion as a plain approval would make it auto-APPROVE on timeout,
    the single worst behaviour available."""

    async def go():
        await _park_on_gate({**APPROVAL, "risk_category": "destructive"})

    live_runs.run(go())
    assert (
        _rows(CONFIRMATION_PENDING)[0]["confirmation_kind"]
        == ConfirmationType.DESTRUCTIVE_CONFIRM.value
    )


def test_the_classification_reads_the_AUTHOR_s_declaration():
    """Kept with the author who made it rather than inferred from prompt text at render time — a
    heuristic on the wording would reclassify a gate when someone edited its prose."""
    from personalclaw.workflows.gate_answers import _confirmation_kind

    assert _confirmation_kind({"risk_category": "irreversible"}) == "destructive_confirm"
    assert _confirmation_kind({"kind": "question"}) == "needs_input"
    assert _confirmation_kind({}) == "approval"


def test_an_UNKNOWN_risk_word_falls_back_to_approval():
    """APPROVAL's expiry policy is HOLD — the run waits for a human rather than auto-resolving
    something this build could not classify."""
    from personalclaw.workflows.gate_answers import _confirmation_kind

    assert _confirmation_kind({"risk_category": "vibes"}) == "approval"


# ── the resolution half ──


def test_answering_a_gate_emits_a_PAIRED_resolution():
    """Same `confirmation_id` on both halves, or the ledger cannot answer "how long did this wait"
    and "who answered" as one question."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        controller.resume(conts[0].token, True, by=YOU)

    live_runs.run(go())
    pending = _rows(CONFIRMATION_PENDING)[0]
    resolved = _rows(CONFIRMATION_RESOLVED)[0]
    assert resolved["confirmation_id"] == pending["confirmation_id"]


def test_an_APPROVAL_records_the_verb_the_boolean_and_the_RESOLVER():
    """ "Who approved this" is the question an audit exists to answer."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        controller.resume(conts[0].token, True, by=YOU)

    live_runs.run(go())
    row = _rows(CONFIRMATION_RESOLVED)[0]
    assert row["verb"] == "approve"
    assert row["approved"] is True
    assert row["resolved_by"] == "you"


def test_a_DENIAL_records_reject_and_false():
    """Both, not just the boolean: recording only `approved` would leave an audit unable to tell a
    deliberate reject from an expiry auto-reject."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        controller.resume(conts[0].token, False, by=YOU)

    live_runs.run(go())
    row = _rows(CONFIRMATION_RESOLVED)[0]
    assert row["verb"] == "reject"
    assert row["approved"] is False


def test_a_resolution_on_a_channel_names_the_channel():
    """Every answer names who gave it (`approval_answer`): you, or you on a named channel. An
    empty resolver would read as "no resolver", indistinguishable from an unrecorded one."""
    from personalclaw.approval_answer import on_channel

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        controller.resume(conts[0].token, True, by=on_channel("telegram"))

    live_runs.run(go())
    assert _rows(CONFIRMATION_RESOLVED)[0]["resolved_by"] == "channel:telegram"


def test_a_LOST_race_emits_NO_resolution():
    """The second caller's claim fails, and the ledger must not show two approvals for one gate —
    which is exactly what emitting before the claim would produce."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        first = controller.resume(conts[0].token, True, by=YOU)
        second = controller.resume(conts[0].token, True, by=YOU)
        return first, second

    first, second = live_runs.run(go())
    assert first.get("ok") is True
    assert second.get("ok") is False
    assert len(_rows(CONFIRMATION_RESOLVED)) == 1


def test_an_unanswered_gate_has_pending_but_NO_resolution():
    async def go():
        await _park_on_gate(APPROVAL)

    live_runs.run(go())
    assert _rows(CONFIRMATION_PENDING)
    assert _rows(CONFIRMATION_RESOLVED) == []


# ── the escalation's OUTCOME: was interrupting the user worth it? ──


def test_a_parked_gate_OPENS_an_escalation_OUTCOME():
    """`confirmation_pending` records that we ASKED. This records the BET — that asking was worth
    it — on the general outcome facility, keyed to the same `confirmation_id` so the answer grades
    it. Without it the platform records what it did to the user and never whether it landed.

    Emitted at the pending half's site, so it inherits that site's `(path, epoch)` dedup.
    """

    async def go():
        await _park_on_gate(APPROVAL)

    live_runs.run(go())
    (question,) = outcomes.open_questions(ledger("r-1"))
    assert question.producer == outcomes.PRODUCER_ESCALATION
    # ledger-sourced: the ground truth is an event this run writes itself, so it grades on a box
    # with no vector store at all
    assert question.metric_source == outcomes.SOURCE_LEDGER
    assert question.metric == CONFIRMATION_RESOLVED
    # Graded by an ANSWER only: a withdrawn ask (the run ended under it) is not the person's no.
    assert question.match == {
        "confirmation_id": _rows(CONFIRMATION_PENDING)[0]["confirmation_id"],
        "answered": True,
    }
    assert question.horizon_secs > 0.0


def test_a_RE_POLL_does_not_open_a_SECOND_escalation_outcome():
    """One question per gate, not one per watchdog poll — the reason it is emitted beside the
    pending half rather than at a site of its own."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        gate_answers.ensure_continuation(controller, conts[0].instance_path)
        return ledger("r-1")

    assert len(outcomes.open_questions(live_runs.run(go()))) == 1


def test_ANSWERING_the_gate_MEASURES_the_escalation_outcome():
    """The pair closing end to end: the user approves, the controller writes the
    `confirmation_resolved` the question named, and that event's `approved` boolean IS the
    measurement (1.0 against a baseline of 1.0 — the interruption landed)."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        controller.resume(conts[0].token, True, by=YOU)
        return ledger("r-1")

    events = live_runs.run(go())
    (question,) = outcomes.open_questions(events)
    assert outcomes.measure_from_events(question, events) == 1.0


def test_a_DENIED_gate_measures_as_a_LOST_bet_not_an_unreadable_one():
    """A rejection is a MEASUREMENT (0.0 against a baseline of 1.0 → score −1), not an
    inconclusive. Collapsing the two would make "we interrupted the user and they said no"
    indistinguishable from "nobody ever looked", which are opposite facts about the same gate."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        controller.resume(conts[0].token, False, by=YOU)
        return ledger("r-1")

    events = live_runs.run(go())
    (question,) = outcomes.open_questions(events)
    measured = outcomes.measure_from_events(question, events)
    assert measured == 0.0
    assert outcomes.resolution_for(measured) == outcomes.MEASURED
    assert outcomes.score(measured, question.baseline) == pytest.approx(-1.0)


# ── the id contract ──


def test_the_id_comes_from_the_SHIPPED_request_id():
    """Two id schemes for one record is the failure where the halves never pair up, and nobody
    notices until someone asks how long a gate waited."""
    from personalclaw.workflows.gate_answers import stable_confirmation_id

    assert stable_confirmation_id("r", "g", 1) == request_id("r", "g", 1)


def test_the_id_is_STABLE_across_polls():
    from personalclaw.workflows.gate_answers import stable_confirmation_id

    assert stable_confirmation_id("r", "g", 1) == stable_confirmation_id("r", "g", 1)


def test_the_EPOCH_is_in_the_id_so_a_rewind_asks_a_NEW_question():
    """A rewound gate is being asked about different work. Deriving from the resume token instead
    would break this: a token rotates per poll, so the two halves would disagree."""
    from personalclaw.workflows.gate_answers import stable_confirmation_id

    assert stable_confirmation_id("r", "g", 1) != stable_confirmation_id("r", "g", 2)


def test_the_ASK_is_in_the_id_so_asking_again_in_one_epoch_is_a_NEW_question():
    """A step can ask twice in one epoch (approved, run again, stopped again). The first ask keeps
    the id it always had; each later one is a new record."""
    from personalclaw.workflows.gate_answers import stable_confirmation_id

    first = stable_confirmation_id("r", "g", 1)
    assert stable_confirmation_id("r", "g", 1, ask=0) == first == request_id("r", "g", 1)
    assert len({first, stable_confirmation_id("r", "g", 1, ask=1)}) == 2
    assert stable_confirmation_id("r", "g", 1, ask=1) != stable_confirmation_id("r", "g", 2, ask=1)


def test_the_resolution_cites_the_id_the_ask_was_minted_with():
    """Paired by construction: the continuation carries the pending half's id, and the answer
    writes that id back."""

    async def go():
        controller, conts = await _park_on_gate(APPROVAL)
        minted = conts[0].confirmation_id
        controller.resume(conts[0].token, True, by=YOU)
        return minted

    minted = live_runs.run(go())
    assert minted == _rows(CONFIRMATION_PENDING)[0]["confirmation_id"]
    assert _rows(CONFIRMATION_RESOLVED)[0]["confirmation_id"] == minted


def test_the_id_is_NOT_the_resume_token():
    """Structural: a token-derived id changes when the token rotates, and pending/resolved would
    never match."""
    import inspect

    from personalclaw.workflows import gate_answers

    source = inspect.getsource(gate_answers.ensure_continuation)
    assert "stable_confirmation_id(" in source
    assert "confirmation_id=cont.token" not in source


# ── both channels ──


def test_the_pending_event_also_reaches_the_LIVE_stream():
    """The ledger is what a rebuild reads; the stream is what an open view folds. A gate that
    appeared in only one would show on the board and vanish on reload, or the reverse."""

    async def go():
        from personalclaw.workflows import store as wstore
        from personalclaw.workflows.controller import EngineServices, RunController
        from personalclaw.workflows.models import WorkflowRun

        published: list = []
        run = WorkflowRun(id="r-1", workflow_name="t")
        wstore.create(run)
        controller = live_runs.started(
            RunController(
                run,
                _spec(APPROVAL),
                services=EngineServices(publish=lambda e, b: published.append((e, b))),
            )
        )
        await controller.start()
        for _ in range(80):
            await asyncio.sleep(0.05)
            if run.status.value in ("needs_input", "paused"):
                break
        return [e for e, _b in published]

    events = live_runs.run(go())
    assert "workflow_confirmation_pending" in events


def test_the_needs_input_event_is_STILL_emitted():
    """The typed record is additive. The existing `workflow_needs_input` frame is what the inbox and
    the resume affordance already bind to, and replacing it would break both."""

    async def go():
        from personalclaw.workflows import store as wstore
        from personalclaw.workflows.controller import EngineServices, RunController
        from personalclaw.workflows.models import WorkflowRun

        published: list = []
        run = WorkflowRun(id="r-1", workflow_name="t")
        wstore.create(run)
        controller = live_runs.started(
            RunController(
                run,
                _spec(APPROVAL),
                services=EngineServices(publish=lambda e, b: published.append((e, b))),
            )
        )
        await controller.start()
        for _ in range(80):
            await asyncio.sleep(0.05)
            if run.status.value in ("needs_input", "paused"):
                break
        return [e for e, _b in published]

    events = live_runs.run(go())
    assert "workflow_needs_input" in events
