"""The registry of ``WF_UPPER_SNAKE`` codes — the workflows service-result vocabulary.

**The third vocabulary, and until #3499 the only one without a registry.** This repo has
three error-code vocabularies and the case of a code says which surface you are on:

============================================  ====================  =================
vocabulary                                    registry              rail
============================================  ====================  =================
:data:`personalclaw.errors.ERROR_CODES`       yes                   append-only
:data:`personalclaw.http_errors.HTTP_ERROR_CODES`  yes              append-only + emitter
``WF_UPPER_SNAKE`` (here)                     **this module**       both-directions
============================================  ====================  =================

``http_errors`` already stated the relationship: the WF codes are "a third,
transport-independent vocabulary … translated into [the wire one] by
``workflows/handlers.py``'s ``_STATUS_MAP``; it is not a wire vocabulary and does not
belong here." True — and it left the WF codes with no home at all. A third party authoring
a workflow template is exactly the audience these codes exist for: they hit
``WF_SUPERVISOR_UNKNOWN_CONVERGENCE_FIELD`` or ``WF_UNORDERED_DEP`` with nothing to look
it up in, no statement of meaning beyond whichever message happened to accompany it that
day, and no guarantee the name survives. A code is a *contract identifier* — something a
caller is invited to branch on — and an unregistered one is a contract nobody can depend
on. Before this module, exactly ONE of them was documented anywhere in the repository
(``WF_MISSING_EXPR``, in ``docs/architecture/workflows.md``).

The vocabulary is **162 codes across ten modules**. #3499 measured 159; ``WF_INPUT_BAD_LOOP_FIELD``,
``WF_INPUT_DUPLICATE_LOOP_FIELD`` and ``WF_LOOP_KIND_NO_TASK_INPUT`` arrived on ``main``
while this registry was being written, and the rail below is what caught their absence.

**Every meaning below is derived from the code that raises it** — the guard that fires plus
the message it emits — never from the name. A registry of plausible-sounding guesses would
be worse than none, because it reads as authoritative: an author would believe a meaning
the engine never implemented. Where a raise site could not be read, the row's meaning is
left EMPTY rather than invented; the rail permits that and the emptiness is the honest
signal. (As shipped, every row is derived; none is empty.)

**The rail is BOTH directions** (``tests/test_wf_error_codes_registry.py``):

1. every code a core module raises has a row here, and
2. every row here is still raised by a core module.

Direction 2 is the half that usually gets skipped, and it is what keeps the registry from
rotting into a list of codes that no longer exist. It is also why this module is EXCLUDED
from the scan that answers it: these 162 keys are string literals in core, so counting them
as raise sites would make direction 2 true by construction — a rail that proves itself.

**Not a message fallback, unlike HTTP_ERROR_CODES.** ``json_error`` has one emitter, so its
registry row can double as the default response text. The WF codes have many emitters
(``workflows/service.py``'s ``_service_failure``, ``validator.py``'s ``_add``,
``mutations.py``'s ``Issue``, ``preflight.py``'s ``Finding``, ``controller.py``'s inline
result dicts, ``mcp_*.py``'s ``tool_failure``) and every one already carries a
per-instance message naming the offending node, key or run. So the meaning here is the
*stable contract* — what the code will always mean — and the message stays the concrete
detail. Rewording a meaning is allowed where rewording a wire code is not: the meaning
describes the code, it is not itself a shipped string a client reads.

**Severity is not in this table, deliberately.** The same code can arrive as an error or a
warning depending on where it fires (``validator.py``'s ``_add`` takes a severity), and
``preflight.py``'s ``WF_PRE_*`` findings are a mix of blocking gaps and honest
"could-not-check" admissions. Folding severity in would make the registry claim something
the emitters decide per call.
"""

from __future__ import annotations

# ── The WF code registry ───────────────────────────────────────────────────
#
# code → one-line meaning, derived from the raise site. Grouped by the module that owns
# the failure, because that is where the derivation can be re-checked.
#
# ADD a row in the same change that ships a new code; the rail fails otherwise. REMOVE a
# row when its last raise site goes, for the same reason — a code nothing raises is a
# contract that silently stopped existing, and that is what direction 2 catches.
WF_ERROR_CODES: dict[str, str] = {
    # ── workflows/service.py — the switch over every start ─────────────────
    "WF_OFF": (
        "No run starts: the workflow engine is switched off in Settings, or the settings that say "
        "whether it is on can't be read. The message says which."
    ),
    # ── workflows/validator.py — template-author authoring errors ──────────
    # The codes a workflow-template author can hit while validating a spec. Every one
    # is produced by `_add(res, code, message, path, severity)`, so the message quoted in
    # each meaning below is that call's second argument.
    "WF_NOT_AN_OBJECT": "The spec is not a JSON object, so nothing about it can be validated.",
    "WF_BAD_NAME": (
        "The spec's `name` is not lowercase alphanumeric with hyphens, 1-63 characters."
    ),
    "WF_MISSING_ROOT": "The spec has no `root` node, so there is no tree to run.",
    "WF_BAD_BUDGET": (
        "The spec's `defaults.budget`, the caps its runs start with and pause at, is not an "
        "object, or one of its caps (`max_tokens`, `max_cost`) is not a number of 0 or more "
        "(`max_tokens` a whole one): a run could not be held to it."
    ),
    "WF_BUDGET_UNKNOWN_CAP": (
        "The spec's `defaults.budget` has a key that names no cap, so it holds nothing: its caps "
        "are `max_tokens` and `max_cost`."
    ),
    "WF_UNKNOWN_NODE_KIND": (
        "A node declares a `kind` the node model does not know, so the tree cannot be built."
    ),
    "WF_BAD_BINDING": (
        "A binding expression in the spec could not be parsed while building the node tree."
    ),
    "WF_SPEC_TOO_LARGE": "The spec declares more nodes than the per-spec node cap allows.",
    "WF_SPEC_TOO_DEEP": "The spec's node nesting is deeper than the per-spec depth cap allows.",
    "WF_DUPLICATE_NODE_ID": (
        "Two nodes in the spec share one node id; the message names where it was first used."
    ),
    "WF_EMPTY_CONTAINER": "A container node (sequence/parallel/…) has no children.",
    "WF_BAD_JOIN": "A parallel node declares a `join` mode that is not one the engine has.",
    "WF_BAD_QUORUM": (
        "A parallel node's `quorum` is not an integer within 1..<number of children>."
    ),
    "WF_MISSING_BODY": "A foreach or loop node has no `body` to execute per iteration.",
    "WF_MISSING_ITEMS": "A foreach node has no `items` binding, so there is nothing to iterate.",
    "WF_BAD_ITEM_ERROR": (
        "A foreach node's `on_item_error` is not one of the per-item failure policies."
    ),
    "WF_BAD_ON_ERROR": (
        "A step's `on_error` is neither `null_continue` (the steps after it still run) nor "
        "`fail_run` (its failure ends the run); any other value would have behaved as the first."
    ),
    "WF_BAD_LOOP_MODE": "A loop node declares a `mode` the engine does not implement.",
    "WF_BAD_LOOP_COUNT": "A counted loop's `n` is absent or not a positive integer.",
    "WF_MISSING_CONDITION": "An `until` loop has no `condition`, so it has no exit test.",
    "WF_BAD_STREAK": "An `until_dry` loop's `streak` is absent or not a positive integer.",
    "WF_UNREAPABLE_WATCHER": (
        "An `until_cancelled` loop has neither a `join: any`/`quorum` parallel sibling that "
        "can reap it nor a `max_iterations` cap, so the run would never end."
    ),
    "WF_WATCHER_NO_WAIT": (
        "An `until_cancelled` body contains no `wait`, so it would cycle as fast as the model "
        "answers and exhaust the run budget."
    ),
    "WF_MISSING_ON": "A branch node has no `on` binding, so there is no value to switch on.",
    "WF_EMPTY_BRANCH": "A branch node declares no cases.",
    "WF_BRANCH_COVERAGE": (
        "A branch's `on` value can take a case the spec does not handle and there is no "
        "`default`, so that value would fall through unhandled."
    ),
    "WF_MISSING_PROMPT": (
        "A node that drives a model — or a judge gate — has no `prompt`, so there is nothing "
        "to send."
    ),
    "WF_BAD_MODEL_TIER": "A node's `model_tier` is not one of reasoning|standard|fast.",
    "WF_MISSING_EXPR": (
        "A transform node has no `expr` binding (and no `skeleton` artifact to render), or an "
        "expression gate has no `expr`."
    ),
    "WF_MISSING_DATA": "A visualize node has no `data` binding to chart.",
    "WF_MISSING_PROVIDER": "An action node names no `provider` to dispatch to.",
    "WF_ACTION_ARGS_NOT_NESTED": (
        "An action node writes its arguments FLAT beside `provider` instead of under "
        "`config.with`, where the engine reads them; the message names the keys to move. The "
        "run would reach the provider with an empty config and the provider would report its "
        "own field missing for a value visibly present in the spec."
    ),
    "WF_ACTION_NO_ARGS": (
        "An action node declares no `config.with` at all — legitimate for a provider that "
        "needs no arguments, so this is a warning rather than a refusal."
    ),
    "WF_PAYLOAD_RUN_IDENTITY": (
        "An action node's `payload` writes a key that says whose work the step is "
        "(`engine.RUN_IDENTITY_KEYS`: the run, the step's node and instance, the run's project "
        "and folder, the attempt's idempotency key), which only the engine sets, from the run "
        "that executes the step; the message names the keys to remove."
    ),
    "WF_ARGUMENT_RUN_IDENTITY": (
        "An action node's arguments (`config.with`) name an argument only an automation may give "
        "its provider (`step_arguments.RUN_SCOPED_ARGUMENTS`): the project a run it starts belongs "
        "to, the session an agent it starts answers to, or the session and folders of a handoff, "
        "each of which a workflow step takes from its own run; the message names the keys."
    ),
    "WF_ARGUMENT_NAME_BOUND": (
        "An action node's arguments, written as pairs under `config.with` or `config`, name one "
        "with a binding (`{{…}}`): each check reads an argument by its name as written, so what a "
        "binding makes of it would pass them all unread; the message says to write each name as "
        "text."
    ),
    "WF_ASK_FIELD_SECRET": (
        "An approval, event or judge gate's field names a {{secret:…}}, piped or not, in its "
        "`name` or `type`: those are what the form is, so they would hold the filled value where "
        "the run keeps and shows its question; the message says to take the reference out."
    ),
    "WF_ASK_PIPED_SECRET": (
        "An approval, event or judge gate pipes a {{secret:…}} in what its ask shows (its `prompt` "
        "or `message`, its `choices`, a field's `label`, `choices` or `default`), and no mask "
        "follows what the pipe makes of a value; the message says to take the reference out of the "
        "pipe."
    ),
    "WF_BROWSE_START_PAGE_SECRET": (
        "A browse action node's start page (`start_url`, under `config.with` or `config`) names a "
        "{{secret:…}} in its scheme, host or port, which the address browse shows keeps, or pipes "
        "one, which no mask follows; the message says which, and to take the reference out of the "
        "host or the pipe."
    ),
    "WF_BAD_SEAL": (
        "A wait node's `seal` is not an object, or a buffer seal has neither a positive "
        "`threshold` (items) nor `tokens`."
    ),
    "WF_SEAL_NO_FLUSH": (
        "A buffer seal has no `flush_stale_after_secs`, so a trickle of items would never "
        "reach the threshold and never synthesize."
    ),
    "WF_MISSING_WAIT": "A wait node declares none of `duration_secs`, `until_ts` or `seal`.",
    "WF_BAD_GATE_KIND": "A gate node declares a `kind` the gate vocabulary does not contain.",
    "WF_MISSING_VERIFY": "A gate that verifies something has no `verify` block.",
    "WF_MISSING_CRITERIA": "A ladder gate has an absent or empty `criteria` list.",
    "WF_GATE_TEXT_UNSHOWN": (
        "A gate carries a `prompt` or `message` its kind never shows anyone: an expression gate "
        "asks nobody, a judge sends its model only its `prompt`, a verifier or ladder reads no "
        "words, and an approval or event shows its `message` only when it has no `prompt`."
    ),
    "WF_MISSING_REF": "A subworkflow node has no `ref` naming the definition to run.",
    "WF_BAD_REF": "A subworkflow node's `ref` is not a valid workflow definition name.",
    "WF_SUPERVISOR_NOT_OBJECT": "The spec's `supervisor` is present but not an object.",
    "WF_SUPERVISOR_UNKNOWN_FIELD": (
        "`supervisor` carries a field that is not in the closed supervisor field set."
    ),
    "WF_SUPERVISOR_BAD_TIER": (
        "`supervisor.judge_model_tier` is not one of reasoning|standard|fast."
    ),
    "WF_SUPERVISOR_BAD_RUNG": (
        "`supervisor` names an escalation rung that is not in the escalation ladder."
    ),
    "WF_SUPERVISOR_BAD_FAILURE_CLASS": (
        "`supervisor` names a failure class the supervisor policy does not define."
    ),
    "WF_SUPERVISOR_BAD_HITL": "`supervisor.hitl_posture` is not one of afk|hitl.",
    "WF_SUPERVISOR_CONVERGENCE_NOT_OBJECT": (
        "`supervisor.convergence` is present but not an object."
    ),
    "WF_SUPERVISOR_UNKNOWN_CONVERGENCE_FIELD": (
        "`supervisor.convergence` carries a field that is not in the closed convergence "
        "field set."
    ),
    "WF_SUPERVISOR_BAD_DONE_SIGNAL": (
        "`supervisor.convergence`'s done signal is not one of the recognised signals."
    ),
    "WF_UNKNOWN_PIPE": "A binding applies a pipe name the template language does not define.",
    "WF_BAD_PIPE": (
        "A binding calls a known pipe in a way resolution can never evaluate — not "
        "`name(...)` syntax, an argument that is not a literal (quoted string, number, "
        "true/false, null), or more arguments than the pipe takes — so every resolution of it "
        "fails."
    ),
    "WF_HANDROLLED_FENCE": (
        "A binding writes the `<untrusted_content>` fence as literal text. A hand-written "
        "fence neutralises neither an embedded close marker nor a chat-template role token — "
        "the value must go through `| fenced(...)` or `| fenced_sources` instead."
    ),
    "WF_UNFENCED_UNTRUSTED": (
        "Untrusted input flows into a node unsanitized: no `fenced`/`fenced_sources`/"
        "`xml_escape`/`truncate`/`json` pipe stands between the source and the consumer."
    ),
    "WF_UNRESOLVED_BLOCK": (
        "A shared-block reference was not substituted — the block does not exist, or this "
        "spec bypassed the authoring path that resolves blocks."
    ),
    "WF_UNKNOWN_BINDING_ROOT": (
        "A binding's root segment is not one of the known binding sources."
    ),
    "WF_INLINE_SECRET": (
        "A binding's literal value looks like a credential; it must be `{{secret:KEY}}` " "instead."
    ),
    "WF_UNKNOWN_NODE_REF": "A binding references a node id that no node in this spec declares.",
    "WF_UNKNOWN_NEEDS": "A node's `needs` names a node id that no node in this spec declares.",
    "WF_CYCLE": (
        "The dependency graph contains a cycle, so no admission order exists; the message "
        "names the nodes involved."
    ),
    "WF_UNORDERED_DEP": (
        "A node reads `{{nodes.<other>...}}` but nothing guarantees `<other>` has finished "
        "when it is admitted — neither a `needs` edge nor sequence sibling order."
    ),
    "WF_UNSATISFIABLE_NEEDS": (
        "A node declares a `needs` edge that can never be honoured (the named node cannot "
        "have completed by the time this one is admitted)."
    ),
    "WF_REDUNDANT_NEEDS": (
        "A node declares `needs` on a node it also binds `{{nodes.<id>...}}` from — the "
        "binding already orders it. Kept as a distinct code because `needs` is still the "
        "right tool for ordering that is not dataflow."
    ),
    "WF_UNSATISFIABLE_OUTPUT_REF": (
        "A node reads `{{nodes.<id>...}}` that cannot resolve: `<id>` is a sequence or parallel, "
        "which records no output of its own, or a foreach read by a field of its list, or the "
        "key read under `{{nodes.<id>.output.<key>}}` is not one the producer's "
        "`output_contract.required_keys` guarantees, or `<id>` is a branch and the read names a "
        "field beside its `case` and `produced`, or one under `produced` that a case it can take "
        "does not produce, so the read fails whenever that case is taken."
    ),
    "WF_FAN_OUT_STEP_READ_FROM_OUTSIDE": (
        "A node outside a foreach reads `{{nodes.<step>...}}` of a step inside it. Every item "
        "runs that step, so the read names no item; `{{nodes.<foreach>.output}}` is the list of "
        "what each item produced, in item order."
    ),
    "WF_UNCONTRACTED_OUTPUT_REF": (
        "A node whose output is read declares no `output_contract`, so nothing checks the "
        "paths read from it."
    ),
    "WF_WIP_CONTRADICTION": (
        "`single_active_feature` declares WIP=1 while a foreach declares a higher "
        "`max_concurrency`; the engine runs one item at a time, so one of the two "
        "declarations is false."
    ),
    "WF_INPUT_BAD_LOOP_FIELD": (
        "An input declaration's `loop_field` marker is not one of the closed "
        "`loop_aliases.LOOP_INTAKE_FIELDS` (`task`|`success_criteria`). Closed deliberately, so a "
        "typo surfaces as this named authoring error rather than as a marker that parses to "
        "nothing and silently leaves the input unfilled at launch."
    ),
    "WF_INPUT_DUPLICATE_LOOP_FIELD": (
        "Two input declarations claim the same `loop_field`, and only one input can receive it."
    ),
    "WF_INPUT_BAD_ENUM": (
        "An input declaration's `enum` (the values it may take) lists no value, holds one its "
        "declared type does not take as written, or does not hold its default; a start is refused "
        "a value outside it, so the declaration would refuse every start that leaves it out."
    ),
    # ── workflows/service.py — definition authoring + run lifecycle ────────
    # Emitted by `_service_failure(code, message, **detail)`; the codes handlers.py's
    # `_STATUS_MAP` translates into the wire vocabulary.
    "WF_DEF_NAME_REQUIRED": "The request named no workflow definition.",
    "WF_DEF_NAME_INVALID": (
        "The definition name is not lowercase letters, digits and hyphens (it becomes a "
        "directory name)."
    ),
    "WF_DEF_NAME_RESERVED": (
        "The name belongs to a read-only bundled template. A copy saved under the author's "
        "own name survives upgrades; a shadow of a bundled name would be ignored at run time."
    ),
    "WF_DEF_ROOT_REQUIRED": "The authoring request carried no `root` node object.",
    "WF_DEF_NOT_FOUND": (
        "No workflow definition by that name exists — or, on a write path, none that is "
        "writable."
    ),
    "WF_DEF_MACRO_INVALID": (
        "Macro expansion or shared-block resolution of the submitted spec raised: a macro or "
        "block reference in it could not be expanded."
    ),
    "WF_DEF_INLINE_SECRET": (
        "The submitted spec contains literal credentials. Refused rather than warned: once "
        "saved the value is on disk. Use `{{secret:KEY}}`."
    ),
    "WF_DEF_MASK_CONFLICT": (
        "The submitted spec carries a `[REDACTED: …]` marker — how a masked read stands in for a "
        "value it hides — that cannot be put back: the definition it was edited from no longer "
        "lines up with the read. Refused rather than writing the marker over the value."
    ),
    "WF_DEF_INVALID": "The submitted spec did not pass validation, so it was not saved.",
    "WF_HIDDEN_VALUE_UNMATCHED": (
        "A `_has_<key>` presence flag — how a read stands in for a value it hides — has nothing "
        "to restore it from: the definition the save was edited from holds no value at that "
        "step and place. Reported as a validation issue at the step, so the save is refused "
        "rather than writing the flag to disk as a field."
    ),
    "WF_DEF_NO_WRITABLE_PROVIDER": (
        "No writable workflow-definition provider is registered, so there is nowhere to save."
    ),
    "WF_DEF_SAVE_FAILED": "Writing the definition failed; the message carries the cause.",
    "WF_DEF_NEEDS_OWNER_YES": (
        "The save would let a step do more than the same step of the stored definition does "
        "(approve its own tool calls, or change things where it only read) and carried no "
        "owner's yes for it, so nothing was written; the failure names each such step and what "
        "it would then do."
    ),
    "WF_DEF_WORKSPACE_REFUSED": (
        "The definition's `workspace:` block names a workspace whose folder would not be its "
        "own (`..`, `.` or a name starting with `.`), so nothing was written."
    ),
    "WF_DEF_DELETE_FAILED": "Deleting the definition failed; the message carries the cause.",
    "WF_LOOP_KIND_UNKNOWN": "No workflow template replaces the named loop kind.",
    "WF_LOOP_KIND_NOT_PORTED": (
        "The named loop kind resolves to a template, but its behaviour has not been ported to "
        "that template yet, so it still runs on the loop path."
    ),
    "WF_LOOP_KIND_NO_TASK_INPUT": (
        "The template a loop kind resolves to declares no input marked `loop_field: task`, so "
        "there is nowhere to put the loop's task. A DIFFERENT fact from "
        "`WF_DEF_NOT_FOUND` — the template is present and is missing the marker — and refused "
        "rather than guessed at, because starting a run whose worker was handed nothing is "
        "harder to debug than not starting one and saying why."
    ),
    "WF_RUN_MISSING_INPUTS": "The run request omits inputs the definition declares as required.",
    "WF_RUN_INPUT_TYPE": "One or more supplied inputs do not match their declared type.",
    "WF_RUN_COMMAND_INPUT": (
        "A start by someone other than the owner (an agent, an app, an A2A client) gives a value "
        "to an input the workflow runs as a command or uses as a folder."
    ),
    "WF_RUN_CONTINUATION_INVALID": (
        "The run says it continues another (its `continue_from` input) and cannot: no such run, a "
        "run of another workflow, a workflow that keeps no document, or a run that kept none."
    ),
    "WF_RUN_PREFLIGHT_FAILED": (
        "Preflight found a blocking gap, so the run was refused before it started; the "
        "message carries the findings."
    ),
    "WF_NO_SUPERVISOR": (
        "The workflow supervisor is unavailable. On start the run is created but not started; "
        "on a draft launch it cannot start at all."
    ),
    "WF_RUN_LAUNCH_FAILED": "Starting the run raised; the message carries the cause.",
    "WF_IDEMPOTENCY_KEY_REUSED": (
        "A start under a caller key that already started a run for a different request "
        "(another workflow or other inputs); refused rather than answered with that run."
    ),
    "WF_RUN_START_RACED": (
        "Two starts under one caller key raced: the other stored its run first and had ended by "
        "the time this one looked it up, so there is no run to answer with; retrying is safe."
    ),
    "WF_LOOP_DOCUMENT_INVALID": (
        "The document a loop was started with is not one plain file name ending in .md, "
        ".markdown or .txt."
    ),
    "WF_RUN_NOT_FOUND": "No run with that id exists.",
    "WF_RUN_NO_SPEC": "The run exists but its stored spec cannot be read.",
    "WF_RUN_BAD_SPEC": "The run's stored spec was read but does not parse.",
    "WF_NODE_NOT_FOUND": "The named node id is not in this run's spec.",
    "WF_NODE_NOT_RUN": "The named node exists but has produced no output yet.",
    "WF_POLICY_KEY_UNKNOWN": (
        "A policy-override key is not in the overridable set; the message names both."
    ),
    "WF_RUN_NOT_ALLOWED": (
        "The start is made for the work of a run an automation its owner allowed started (an agent "
        "a step of that run started, a subagent of its, a run it started), and it names a workflow "
        "that automation was not allowed with, a version of one that is no longer kept, or a draft "
        "run, or the run that work is done for cannot be read. Nothing was started; the message "
        "says which and what to do."
    ),
    "WF_RUN_NOT_PRELAUNCH": (
        "The run has already launched, so the operation is refused: its policy overlay is "
        "frozen (the engine's own saves would revert a live edit), and there is nothing left "
        "to start."
    ),
    "WF_RUN_ALREADY_TERMINAL": (
        "The run has already finished, so it cannot be cancelled, paused, steered, resumed or "
        "edited; a finished run is forked to be run again."
    ),
    "WF_RUN_NOT_TERMINAL": (
        "The run is still live, so it cannot be deleted; cancel it and delete once it reports "
        "a terminal status."
    ),
    "WF_RUN_DELETE_REFUSED": (
        "The resolved run path lies outside the runs root, so the delete was refused."
    ),
    "WF_RUN_NOT_LIVE": (
        "The run has no live controller, so there is nothing to apply the request to — it has "
        "not started, or it is no longer running."
    ),
    "WF_STEER_EMPTY": "A steering instruction carried no text.",
    "WF_NO_PENDING_GATE": "The run has no gate awaiting an answer.",
    "WF_AMBIGUOUS_GATE": (
        "More than one gate is awaiting an answer, so a bare answer cannot be routed; answer "
        "one by its resume token from the `pending` list."
    ),
    "WF_CONFIRM_VERB_INVALID": (
        "The confirmation verb is not one the resolution vocabulary admits. Refused rather "
        "than treated as a reject, because a typo silently declining an approval would "
        "decline work the user meant to allow."
    ),
    "WF_FORK_FAILED": "Forking the run raised; the message carries the cause.",
    "WF_WORKSPACE_UNREADABLE": "The run's workspace could not be read.",
    "WF_DROP_DISABLED": (
        "This run does not accept dropped files; the message carries the policy's own reason."
    ),
    "WF_DROP_APPROVAL_REQUIRED": (
        "The dropped file needs explicit approval before it is accepted (its type or the "
        "run's policy requires it); the pending detail names the file."
    ),
    "WF_DROP_LIMIT": "The run already holds the maximum number of dropped files.",
    "WF_DROP_WRITE_FAILED": "Storing the dropped file failed; the message carries the cause.",
    # ── workflows/run_budget.py — the caps a run is held to ────────────────
    "WF_RUN_AT_BUDGET": (
        "A resume would leave the run at a cap of its budget, so it would pause again at once: "
        "refused with what it has spent, and the run stays paused. Resume it with that cap "
        "raised above its spend, or set to 0 for none."
    ),
    "WF_RUN_BUDGET_INVALID": (
        "The caps a run would be held to cannot be applied: one a resume asks for, or one its "
        "definition declares (`defaults.budget`) for a start, is not a number of 0 or more, a key "
        "a resume names is no cap (`max_tokens`, `max_cost`), or caps came with a gate's answer "
        "rather than with a resume that clears a pause. Nothing is started or resumed."
    ),
    # ── workflows/mid_flight.py — an edit's posture and skip screens ───────
    "WF_MUT_NEEDS_OWNER_YES": (
        "The edit of a running workflow would let a step do more than it does (approve its own "
        "tool calls, or change things where it only read) and carried no owner's yes for it, so "
        "nothing was queued; the failure names each such step."
    ),
    "WF_SKIP_REACHES_NOTHING": (
        "A skip named a step or group that has already run or is under way wherever the run runs "
        "it, so it reaches nothing; nothing in the edit is applied."
    ),
    # ── workflows/mutations.py — mid-flight spec edits ─────────────────────
    # Emitted as `Issue(code=..., message=...)` from op parsing and application.
    "WF_MUT_UNKNOWN_OP": "A mutation op could not be parsed into a typed op.",
    "WF_MUT_REWOUND_UNDER_A_SKIP": (
        "A rewind named a step inside a group, loop or foreach that a skip asked for: the rewind "
        "is applied, and the step stays skipped until that group is rewound."
    ),
    "WF_MUT_NO_OPS": "The mutation request carried no ops.",
    "WF_MUT_MIXED_ADDRESSING": (
        "One batch mixes `node_id` addressing with `parent_id`+index addressing. One scheme "
        "per batch, so indices cannot shift under an anchor."
    ),
    "WF_MUT_OVERLAPPING_EDITS": (
        "Two or more ops in one batch target the same node; combine them into one."
    ),
    "WF_MUT_NO_TARGET": "An op that edits a node names no `node_id`.",
    "WF_MUT_EMPTY_OVERRIDES": "A `set_input` op carries no overrides.",
    "WF_MUT_START_ONLY_INPUT": (
        "A `set_input` op changes `continue_from`, which a run reads only when it starts; start a "
        "new run that continues the one meant instead."
    ),
    "WF_MUT_INSERT_NO_NODE": "An `insert` op carries no `node` payload.",
    "WF_MUT_INSERT_BAD_NODE": "An `insert` op's `node` payload is not a valid node spec.",
    "WF_MUT_EMPTY_UPDATE": "An `update_node` op names no fields to change.",
    "WF_MUT_NOTHING_TO_RERUN": (
        "A `rewind` or `run_from` would reset nothing: the step, or every step that reads it, "
        "has not run in this run yet."
    ),
    "WF_MUT_FROZEN_NODE": (
        "The target node's state does not permit editing; rewind it first to change it."
    ),
    "WF_MUT_MOVE_NO_PARENT": "A `move` op names no new parent.",
    "WF_MUT_MOVE_INTO_SELF": (
        "A `move` op would place a node inside its own subtree, detaching the graph."
    ),
    "WF_MUT_NO_ROOT": "The spec being mutated has no root node.",
    "WF_MUT_BAD_SPEC": "The spec being mutated could not be read; the message carries why.",
    "WF_MUT_UNKNOWN_NODE": "The op's target node is not in the spec being mutated.",
    "WF_MUT_UNKNOWN_PARENT": "The op's target parent node is not in the spec being mutated.",
    "WF_MUT_BAD_CONFIG": "The target node's `config` is not an object, so it cannot be patched.",
    "WF_MUT_MASK_CONFLICT": (
        "An op's value carries a `[REDACTED: …]` marker — how a masked read of the run stands in "
        "for a value it hides — that the value it replaces cannot put back."
    ),
    "WF_MUT_IMMUTABLE_FIELD": (
        "The op would change a field that is the node's identity on a live node, which is not "
        "permitted."
    ),
    "WF_MUT_NOT_A_CONTAINER": "The op would give children to a node kind that cannot hold them.",
    "WF_MUT_DELETE_FAILED": "Removing the node from the tree failed.",
    "WF_MUT_MOVE_FAILED": "Detaching the node from its current parent failed.",
    "WF_MUT_UNSUPPORTED": "The op names a mutation the engine does not implement yet.",
    "WF_MUT_INVALID_RESULT": (
        "Applying the batch would produce a spec that does not validate. The fallback code "
        "for such a failure: the validator's own code is used when it has one, and this "
        "stands in when it does not."
    ),
    "WF_MUT_VERSION_MISMATCH": (
        "The submitted `expect_version` does not match the run's current spec version — "
        "another edit landed first, so refetch and reapply."
    ),
    "WF_MUT_CONFIRM_REQUIRED": (
        "The batch would re-run already-completed nodes, so it needs an explicit "
        "`confirm_cascade`; the message names the nodes that would re-run."
    ),
    "WF_MUT_UNKNOWN_CHECKPOINT": (
        "A fork op names a checkpoint the run does not have; journaled as a rejected mutation."
    ),
    # ── workflows/controller.py — gate resume, revise, replan ──────────────
    # Returned as inline result dicts from
    # `resume`/`gate_answers.resume_revise`/`loop_convergence.converge_loop`.
    "WF_RESUME_NOT_OWNER": (
        "Only the owner answers a gate: an agent's tool, a trigger, an app or the run itself "
        "cannot, and a remote reply must come from the run's owner (`approval_answer`). Checked "
        "before the token is touched, and deliberately terse — echoing the gate's content to a "
        "shared channel would leak it to everyone in it. The same holds for a resume that raises "
        "a run's caps or lets it go on past a step its dollar cap could not count."
    ),
    "WF_RESUME_UNKNOWN_TOKEN": "No continuation exists for that resume token on this run.",
    "WF_RESUME_EXPIRED": (
        "The continuation behind the resume token has expired; the token is consumed and the "
        "ask is re-published."
    ),
    "WF_RESUME_INVALID_ANSWER": (
        "The answer failed the ask's own validation. Checked BEFORE the token is consumed, so "
        "the token survives and the user can correct it."
    ),
    "WF_RESUME_ALREADY_USED": (
        "Another resume claimed the continuation first; exactly one answer applies to a gate."
    ),
    "WF_RESUME_STALE_EPOCH": (
        "The node was rewound while the token was outstanding, so applying the answer would "
        "land it in the wrong epoch."
    ),
    "WF_REVISE_NOT_ALLOWED": (
        "This run's state or policy does not permit a `revise` answer; the message carries why."
    ),
    "WF_REVISE_NO_SPEC": "The run has no readable spec to revise.",
    "WF_REVISE_NO_STEP_REF": "A `revise` answer did not name the step to change (`step_ref`).",
    "WF_REVISE_UNKNOWN_STEP": (
        "A `revise` answer's `step_ref` names no step in this run; the message lists the "
        "steps that exist."
    ),
    "WF_REVISE_AMBIGUOUS_STEP": (
        "A `revise` answer's `step_ref` matches more than one step; it must name exactly one."
    ),
    "WF_REVISE_NO_COMMENT": "A `revise` answer carried no `comment` saying what to change.",
    "WF_REVISE_NOT_APPLICABLE": "The named step's kind cannot carry a revision comment.",
    "WF_REVISE_REJECTED": (
        "The revision patch did not apply to the spec; the message carries the rejections."
    ),
    "WF_REPLAN_NO_TARGET": (
        "Convergence decided to replan but produced no mutation ops, so there is no replan to "
        "queue and the loop is surfaced instead of retried."
    ),
    # ── workflows/preflight.py — pre-launch readiness findings ─────────────
    # Emitted as `Finding(code=..., detail=...)`. Two classes, deliberately distinct: a
    # `_MISSING`/`_UNRESOLVED`/`_UNKNOWN` names a real gap, while an `_UNVERIFIABLE`/
    # `_UNCHECKED` admits preflight could not establish the fact at all. Collapsing them
    # would let "we did not look" read as "we looked and it was fine".
    "WF_PRE_CREDENTIAL_MISSING": "A credential the spec requires is not set.",
    "WF_PRE_CREDENTIAL_REFUSED": (
        "The spec names a key a provider's or an app's own setting keeps its secret under, which "
        "no workflow can read by name."
    ),
    "WF_PRE_CREDENTIALS_UNVERIFIABLE": (
        "Preflight could not check the required credentials because the credential store is "
        "unavailable — not a claim that they are absent."
    ),
    "WF_PRE_BINARY_MISSING": "A binary the spec requires is not on PATH.",
    "WF_PRE_MODEL_UNRESOLVED": "No model resolves for a use case the spec needs.",
    "WF_PRE_MODEL_NO_TOOLS": (
        "A step works with tools, and the model it would run on can't use them; the message "
        "names the step and the model."
    ),
    "WF_PRE_MODELS_UNVERIFIABLE": (
        "Preflight could not check model availability at all — not a claim that a model is "
        "missing."
    ),
    "WF_PRE_PROVIDER_UNKNOWN": "An action provider the spec names is not registered.",
    "WF_PRE_PROVIDERS_UNVERIFIABLE": (
        "Preflight could not check action providers at all — not a claim that one is missing."
    ),
    "WF_PRE_PROVIDER_BOUND_UNCHECKED": (
        "An action provider is named by a binding, so which provider runs resolves at "
        "dispatch and preflight cannot check it in advance."
    ),
    "WF_PRE_PROVIDER_REQUIREMENTS_UNCHECKED": (
        "Preflight did not check what the named action providers themselves require, because "
        "the action-provider contract declares no requirements."
    ),
    # ── workflows/batch_start.py — a subagent batch's one Allow ───────────
    "WF_BATCH_NOBODY_TO_ASK": (
        "A batch starts only once its owner allows it, or a grant lets it start without asking, "
        "and the session that started it has nobody to ask (it acts on its own, or nowhere can "
        "ask); the message names what its tasks may do and why."
    ),
    "WF_BATCH_NOT_FOUND": "No batch with that name is waiting, started or recorded as ended.",
    "WF_BATCH_BEYOND_APP_TIER": (
        "An app's batch asks for more than the agent tier the app holds now allows, so none of "
        "its tasks started; the message names the app, the tier and the tasks that may change "
        "things."
    ),
    # ── workflows/definition_ask.py — an agent's save that needs the owner's Allow ──
    "WF_DEF_NOBODY_TO_ASK": (
        "An agent's save would let a step do more, which only its owner's own Allow saves, and "
        "the session it came from has nobody to ask (it acts on its own, or nowhere can ask); "
        "the message names those steps and why."
    ),
    "WF_DEF_CHANGED_WHILE_ASKED": (
        "The owner allowed an agent's save, but the stored definition changed while they were "
        "asked and the save would now let a step do more than their Allow named, so it was not "
        "saved."
    ),
    # ── workflows/review_service.py — workspace review triage ─────────────
    "WF_TRIAGE_BAD_DECISIONS": (
        "The triage request's decisions payload could not be parsed; the message carries the "
        "problem."
    ),
    # ── mcp_workflows.py / mcp_core.py — the MCP tool surface ─────────────
    # Emitted as `tool_failure(message, code=...)`, i.e. argument-shape refusals raised
    # before any service call, plus the render-time fallback.
    "WF_NO_NODE_IDS": "The tool call's `node_ids` argument is absent or an empty array.",
    "WF_REFINE_NO_OPS": (
        "The refine tool call's `ops` argument is absent or not a non-empty array of typed ops."
    ),
    "WF_PLAN_GOAL_REQUIRED": "The plan tool call carried no `goal`.",
    "WF_PLAN_SESSION_NOT_MINEABLE": (
        "The named session has no transcript with usable turns to mine a goal from, so `goal` "
        "must be passed explicitly."
    ),
    "WF_PLAN_TEMPLATE_NOT_FOUND": (
        "The plan tool call names a workflow definition that does not exist; the message "
        "lists the available ones."
    ),
    "WF_GATEWAY_UNANSWERED": (
        "The tool server an agent CLI runs makes every workflow call on the gateway, and this "
        "one went unanswered: it could not be sent (no credential, no gateway at the address), "
        "so nothing was done, or no answer came in time, so it may have been. The message says "
        "which, and the call."
    ),
    "WF_ERROR": (
        "The fallback code when a service result reports failure but carries no code of its "
        "own, so the model always has something to branch on rather than parsing prose."
    ),
}
