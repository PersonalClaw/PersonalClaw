"""The bundled optimize-harness search runs as it ships, and holds to what it promises.

Driven as it ships: every step, binding and loop as written, its bash steps running this install's
``personalclaw optimize-harness <step>`` in their own processes, its scoring step running in this
process as the gateway runs it, and its two model-calling halves answered by stand-ins with a known
price: the proposer (a stand-in subagent manager, which books what each spawn cost the way the real
one does) and the scorer's model (a scripted provider behind the real resolution seam and the real
model-call guard, priced through Settings' own price table at exactly $0.05 a call).

Two journeys run here, each as it ships, and they are deep: a search within its budget that
files its winner from the gateway and raises it in the Inbox, and a search with no budget that its
preflight ends before any model call. The rules each journey rests on are held at their seams, in
quick tests that read them directly:

* the budget stops a search before the cycle or the scoring that would pass it:
  ``test_evals_optimize.py::TestHalts::test_budget_usd_HALTS_before_the_cycle_that_would_pass_it``,
  ``TestTheBudgetCheck::test_it_stops_before_the_step_that_would_pass_it`` and
  ``TestCli::test_adjudicate_measures_the_runs_spend_and_halts_before_the_cycle_that_would_pass_it``;
* the bar rises only with admitted candidates, and a later, lower one is not admitted:
  ``TestDualGate``, and
  ``TestCli::test_adjudicate_admits_only_a_candidate_that_beats_the_best_so_far``;
* a candidate's score comes only from the scoring step, never the proposer's claim:
  ``TestTemplateCallSites::test_a_candidates_score_reaches_adjudicate_ONLY_from_the_scoring_step``;
* the template's loop runs as many cycles as ``max_iterations`` asks, up to the ceiling:
  ``TestTemplateCallSites::test_the_loop_runs_no_more_cycles_than_the_ceiling_preflight_holds_it_to``;
* a target with too few runs that ended is refused before the first model call:
  ``TestCli::test_preflight_REFUSES_a_target_no_candidate_of_which_could_be_scored`` and
  ``test_evals_candidate_score.py::test_a_target_with_too_few_finished_runs_cannot_be_scored``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import live_runs
import pytest

from personalclaw.agents.defaults import TEMPLATE_REFINER_AGENT_NAME, TEMPLATE_REFINER_TOOLS
from personalclaw.evals import optimize
from personalclaw.llm.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from personalclaw.llm.capabilities import Capability, ProviderCapability
from personalclaw.llm.registry import ProviderEntry, ProviderRegistry
from personalclaw.workflows import command_inputs
from personalclaw.workflows import journal as journal_mod
from personalclaw.workflows import store
from personalclaw.workflows.bundled_defs import read_template
from personalclaw.workflows.controller import EngineServices, RunController
from personalclaw.workflows.models import InstanceState, RunStatus, WorkflowRun, spec_path, walk

TARGET = "code-project"

#: The scorer's model: one entry, priced in Settings' own table at nothing per prompt token and
#: $500 per million answer tokens. Every call answers 100 tokens, so every call costs $0.05 and
#: what the guard sets aside for a call is what it then costs.
ENTRY, MODEL = "eval-scripted", "scripted-judge-1"
CALL_USD = 0.05
ANSWER_TOKENS = 100

#: What the proposer's subagent costs per spawn, booked as the real manager books it.
PROPOSE_USD = 0.10

#: The recorded runs of the target every candidate is scored against.
CASES = ("case-1", "case-2", "case-3")

#: The statuses a run waits in for a person: a test reads where the run stopped rather than wait
#: out its deadline on a run nobody will answer.
_WAITING = (RunStatus.NEEDS_INPUT, RunStatus.PAUSED)


@pytest.fixture(autouse=True)
async def _stopped_runs(anyio_backend):
    """Each run a test started, stopped before its loop closes (``live_runs``)."""
    yield
    await live_runs.stop_started()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# ── the scorer's model ───────────────────────────────────────────────────────


class _ScriptedEval:
    """Answers an arm with what its prompt asks for, and judges an answer by what it says.

    A candidate's edit writes ``PASSES=<n>`` into a prompt of the target, and the target's own
    prompts carry the recorded run's task (``case-<i>``), so an arm answers
    ``ANSWER passes=<n> case=<i>`` and the judge passes the case when ``i <= n``: a candidate that
    asks for more passes scores higher, deterministically.
    """

    supports_tools = False

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    @staticmethod
    def _reply(prompt: str) -> str:
        answered = re.search(r"ANSWER passes=(\d+) case=(\d+)", prompt)
        if answered:
            passes, case = int(answered.group(1)), int(answered.group(2))
            score = 4 if case <= passes else 1
            return json.dumps({"score": score, "reason": f"case {case} against {passes}"})
        passes_m = re.search(r"PASSES=(\d+)", prompt)
        case_m = re.search(r"case-(\d+)", prompt)
        passes = int(passes_m.group(1)) if passes_m else 0
        case = int(case_m.group(1)) if case_m else 0
        return f"ANSWER passes={passes} case={case}"

    async def _answer(self, prompt: str):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=self._reply(prompt))
        yield LLMEvent(kind=EVENT_COMPLETE, input_tokens=40, output_tokens=ANSWER_TOKENS)

    def stream(self, message: str):
        return self._answer(message)

    def complete(self, messages: list[dict], **kw: Any):
        text = "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
        return self._answer(text)


def _bind_scripted_eval(monkeypatch) -> None:
    """The scorer's model behind the real resolution seam, with its price set as Settings sets
    it, in this test's own home (so after the home is set)."""
    registry = ProviderRegistry()
    registry.register_type(
        ProviderCapability(
            type="scripted-eval",
            capabilities=frozenset({Capability.CHAT}),
            supports_streaming=True,
            supports_tools=False,
            supports_embeddings=False,
            supports_vision=False,
            max_context_tokens=200_000,
        ),
        lambda **_kw: _ScriptedEval(),
    )
    registry.register_entry(ProviderEntry(name=ENTRY, type="scripted-eval", model=MODEL))
    monkeypatch.setattr("personalclaw.llm.registry.get_default_registry", lambda: registry)
    ref = f"{ENTRY}:{MODEL}"
    monkeypatch.setattr(
        "personalclaw.providers.use_cases.load_active_models",
        lambda: {"chat": [ref], "background": [ref], "reasoning": [ref]},
    )
    from personalclaw.routing.rates import set_rate

    set_rate(ref, {"in_per_mtok": 0.0, "out_per_mtok": CALL_USD / ANSWER_TOKENS * 1_000_000})


# ── the target's recorded runs, and the space the search runs in ─────────────


def _seed_target_runs() -> None:
    """Three runs of the target that ended, journaled the way the controller journals them."""
    for task in CASES:
        run = store.create(WorkflowRun(id="", workflow_name=TARGET, inputs={"task": task}))
        run.status = RunStatus.COMPLETE
        store.save(run)
        journal = journal_mod.Journal(run.id)
        journal.run_started(TARGET, inputs={"task": task}, spec_version=1)
        journal.step_completed(
            "root.children[0]", "init", epoch=1, cache_key=f"ck-{task}", state=InstanceState.DONE
        )
        journal.run_finished(RunStatus.COMPLETE.value, elapsed_secs=1.0, tokens=10)


@pytest.fixture
def space(tmp_path, monkeypatch) -> Path:
    """This test's homes, set in the environment for the steps' own processes, the scorer's
    priced model, the target's recorded runs, and a work area apart from them, so a stage's
    write-scope check watches only the run's own folders."""
    home = tmp_path / "homes" / "pc-home"
    home.mkdir(parents=True)
    user = tmp_path / "homes" / "user-home"
    user.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setattr("personalclaw.workflows.leases.config_dir", lambda: tmp_path / "homes")
    _bind_scripted_eval(monkeypatch)
    work = tmp_path / "space"
    (work / "workspace").mkdir(parents=True)
    live = work / "live" / TARGET
    live.mkdir(parents=True)
    (live / "workflow.json").write_text(json.dumps({"name": TARGET}), encoding="utf-8")
    (live / optimize.LOCK_NAME).write_text(json.dumps({"hashes": {}}), encoding="utf-8")
    _seed_target_runs()
    return work


def _proposal(passes: int, *, fingerprint: str = "", claimed: float | None = None) -> dict:
    """A proposer's answer: an edit asking the target's handoff for *passes* passes.

    It also claims a score, as a proposer asked for one would: by default the score the candidate
    then measures, so a search that read its scores off the proposer climbs the same way as one
    that measures them, and the two differ only where the claim does. Nothing may read it.
    """
    return {
        "fix_fingerprint": fingerprint or f"passes-{passes}",
        "diff_text": f"--- a/workflow.json\n+++ b/workflow.json\n@@ PASSES={passes} @@\n",
        "rationale": f"the handoff should hold {passes} of the runs to their request",
        "ops": [
            {
                "op": "update_node",
                "node_id": "handoff",
                "fields": {"prompt": f"Summarize {{{{inputs.task}}}} for review. PASSES={passes}"},
            }
        ],
        "score": round(min(passes, len(CASES)) / len(CASES), 2) if claimed is None else claimed,
    }


class _Done:
    def __init__(self, agent_id: str, result: str) -> None:
        self.id = agent_id
        self.done = True
        self.error = ""
        self.result = result
        self.reaped = False
        self.agent = ""
        # What the spawn cost, where `step_usage.subagent_usage` reads it.
        self.input_tokens = 40
        self.output_tokens = 60
        self.cost_usd = PROPOSE_USD
        self.model = MODEL


class _Proposer:
    """Stands in for the subagent manager: each spawn finishes at once, and books what it cost to
    the usage ledger under the spawn's parent session, as ``SubagentManager._record_subagent_usage``
    books a real one.

    The proposer's spawns answer with the next proposal (the last one again once they run out).
    Any other model step is answered with an object that does nothing, so a template with a model
    step this one does not have still runs to its end, and the test reads what it did there."""

    def __init__(self, answers: list[dict[str, Any]]) -> None:
        self.answers = answers
        self.prompts: dict[str, list[str]] = {}
        self.spawns: list[dict[str, Any]] = []
        self._done: dict[str, _Done] = {}

    @property
    def proposals(self) -> list[str]:
        return self.prompts.get("propose", [])

    def spawn(self, **kw: Any) -> _Done:
        from personalclaw.usage_ledger import TurnUsage, record_turn

        node_id = str(kw["parent_session_key"]).rsplit(":", 1)[-1]
        asked = self.prompts.setdefault(node_id, [])
        asked.append(str(kw["task"]))
        self.spawns.append(kw)
        answer: dict[str, Any] = {}
        if node_id == "propose" and self.answers:
            answer = self.answers[min(len(asked), len(self.answers)) - 1]
        record_turn(
            TurnUsage(
                ts=datetime.now(timezone.utc).isoformat(),
                session_key=str(kw["parent_session_key"]),
                source="subagent",
                agent=str(kw.get("agent") or ""),
                provider=ENTRY,
                model=MODEL,
                input_tokens=40,
                output_tokens=60,
                cost_usd=PROPOSE_USD,
                priced=True,
            )
        )
        done = _Done(f"sub{len(self.spawns)}", json.dumps(answer))
        self._done[done.id] = done
        return done

    def get(self, agent_id: str) -> _Done | None:
        return self._done.get(agent_id)


def _inputs(space: Path, **overrides: Any) -> dict[str, Any]:
    return {
        "target_template": TARGET,
        "live_target": str(space / "live" / TARGET),
        "sandbox": str(space / "sandbox"),
        "budget_usd": 10.0,
        "suite_threshold": 0.3,
        "hypothesis_abandon_after": 5,
        "no_improvement_halt": 50,
        "max_iterations": 12,
        **overrides,
    }


async def _run(
    space: Path, inputs: dict[str, Any], answers: list[dict[str, Any]]
) -> tuple[RunController, _Proposer]:
    from personalclaw.action_providers.registry import _ensure_default_providers_registered

    _ensure_default_providers_registered()
    template = read_template("optimize-harness")
    assert template is not None
    spec = template.to_dict()
    # Started as its owner starts it, so it holds her values as hers (`command_inputs.stamped`).
    run = store.create(
        WorkflowRun(
            id="",
            workflow_name=spec["name"],
            mode="background",
            inputs=inputs,
            extra=command_inputs.stamped({}, inputs, ""),
        )
    )
    store.write_spec(run.id, spec)
    proposer = _Proposer(answers)
    ctl = live_runs.started(
        RunController(
            run, spec, services=EngineServices(subagents=proposer, cwd=str(space / "workspace"))
        )
    )
    await ctl.start()
    deadline = asyncio.get_running_loop().time() + 240
    while not ctl.run.is_terminal and ctl.run.status not in _WAITING:
        assert asyncio.get_running_loop().time() < deadline, ctl.run.status
        await asyncio.sleep(0.2)
    return ctl, proposer


def _steps(ctl: RunController) -> dict[str, tuple[str, str]]:
    """node id → (its last instance's state, why it failed), for a red that names the step."""
    nodes = dict(walk(ctl.root))
    out: dict[str, tuple[str, str]] = {}
    for path, inst in sorted(ctl.instances.items()):
        node = nodes.get(spec_path(path))
        if node is not None and node.id:
            out[node.id] = (inst.state.value, inst.failure.cause_plain if inst.failure else "")
    return out


def _filed(ctl: RunController) -> dict[str, Any]:
    """What the run's last step reported filing, ``{}`` when no step did."""
    return dict(ctl._outputs.get("file") or {})


def _ledger(space: Path) -> list[dict[str, Any]]:
    path = space / "sandbox" / optimize.EXPERIENCE_DIR / "index.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _pending() -> list[Any]:
    from personalclaw.learning import proposals

    return list(proposals.list_pending(kind=proposals.Kind.TEMPLATE_DIFF.value))


# ── the positive control: a search within its budget files its winner ────────


@pytest.mark.timeout(60)
@pytest.mark.anyio
async def test_a_search_within_its_budget_whose_candidates_improve_files_its_winner(
    space: Path, monkeypatch
) -> None:
    """The control for the budget: a search its budget never stops climbs on measured scores and
    files its best candidate as a proposal, citing what it scored on the target's own runs.

    🔴 Red before as well: a model step filed the winner, so nothing was filed unless the model
    called its proposal tool, and the runs that tool must cite were never handed to it.

    The run's filing step files the winner in the gateway itself: the proposal, the Inbox row that
    raises it, and the study it pre-registers, in a home that has none of them yet. 🔴 Red before:
    a command the run's bash step started filed it, in the sandbox, and on Linux the sandbox can
    neither add an entry at the top of the home nor replace a file there, so a home with no
    ``learning`` folder yet filed nothing and the proposal reached no Inbox row and pre-registered
    no study. The filing is watched here where the gateway makes it, so this reds on every host."""
    from personalclaw.inbox import InboxStore
    from personalclaw.learning import proposals

    filed_here: list[str] = []
    enqueue = proposals.enqueue

    def watched(**kw: Any):
        verdict, prop = enqueue(**kw)
        filed_here.append(getattr(prop, "id", ""))
        return verdict, prop

    monkeypatch.setattr(proposals, "enqueue", watched)
    home = Path(os.environ["PERSONALCLAW_HOME"])
    assert not (home / "learning").exists() and not (home / "evals").exists()

    answers = [_proposal(1), _proposal(2), _proposal(3)]
    ctl, proposer = await _run(space, _inputs(space, max_iterations=3), answers)

    failed = {at: inst.failure.cause_plain for at, inst in ctl.instances.items() if inst.failure}
    assert failed == {}, "a step failed"
    assert [(r["outcome"], round(r["score"], 2)) for r in _ledger(space)] == [
        ("admitted", 0.33),
        ("admitted", 0.67),
        ("admitted", 1.0),
    ], _steps(ctl)
    filed = _filed(ctl)
    assert filed.get("filed") is True, (filed, _steps(ctl))
    assert filed_here == [filed["proposal_id"]], "the winner was not filed by the gateway"
    assert filed.get("study_id"), filed
    inbox = InboxStore()
    inbox.load()
    rows = [i for i in inbox.pending() if i.refs.get("learning_proposal") == filed["proposal_id"]]
    assert len(rows) == 1, [i.refs for i in inbox.pending()]
    pending = _pending()
    assert len(pending) == 1, pending
    (proposal,) = pending
    assert proposal.id == filed["proposal_id"] and proposal.target == TARGET
    manifest = proposal.change_manifest
    fix = manifest.get("targeted_fix") if isinstance(manifest, dict) else manifest.targeted_fix
    assert fix == _proposal(3)["ops"]
    assert "Candidate 3 scored 1.00" in proposal.body, proposal.body
    assert sorted(proposal.evidence_refs) == sorted(
        r.id for r in store.list_runs(workflow_name=TARGET)[0]
    )
    assert f"It filed candidate 3 as proposal {proposal.id}" in filed["summary"]
    assert ctl.run.status == RunStatus.COMPLETE, (ctl.run.error_message, _steps(ctl))

    # The proposer is handed what earlier candidates tried, each one's ledger row and raw diff,
    # by the template's own step: the refiner's tools read evidence and file proposals, and
    # cannot open a file, and nothing widened them.
    first, second, _third = proposer.proposals
    assert ".experience/index.json" not in first + second, "a prompt still asks for a file read"
    assert "@@ PASSES=1 @@" not in first
    assert "@@ PASSES=1 @@" in second, "the raw prior diff did not reach the proposer"
    assert "passes-1" in second
    assert {kw["agent"] for kw in proposer.spawns} == {TEMPLATE_REFINER_AGENT_NAME}
    assert TEMPLATE_REFINER_TOOLS == ["refiner_evidence", "propose_template_diff"]


# ── the preflight refuses a search it cannot run honestly ────────────────────


@pytest.mark.anyio
async def test_a_search_started_with_no_budget_stops_at_its_preflight_and_says_why(
    space: Path,
) -> None:
    """A preflight that refuses ends the run with its reason, and nothing after it runs."""
    ctl, proposer = await _run(space, _inputs(space, budget_usd=0), [])

    assert ctl.run.status == RunStatus.FAILED
    reason = (
        "optimize-harness refuses to search without a positive `budget_usd`: an unbudgeted "
        "search over model calls has no ceiling at all, and 0 means UNLIMITED to the guardrails "
        "Budget it would be handed"
    )
    preflight_label = "Refuse or report, before the first model call"
    assert ctl.run.error_message == (
        f"“{preflight_label}” failed: {reason}, so nothing after it ran."
    )
    preflight = ctl.instances["root.children[0]"]
    assert preflight.failure is not None and preflight.failure.cause_plain == reason
    assert proposer.spawns == [], "a model step ran after the refusal"
    assert not (space / "sandbox").exists(), "a step after the refusal ran"
