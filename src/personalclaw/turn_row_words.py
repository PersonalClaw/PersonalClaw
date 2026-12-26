"""The words a chat's rows are written with, in one place below the dashboard that writes them.

The chat runner, the step notes, the approval card and the session map write a chat's rows, and
the typed turn (``turn_rows``) reads them back. Each word is defined here once: the writers in
``dashboard/`` import it from here (and still answer to its old name), and the reader, which is
core, never imports the dashboard to know it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: Why the gateway is stopping (``restart_request.stopping_for``): to start again, or to stay
#: down. Defined here, below the gateway that stops, because a row read later says which it was.
RESTARTING = "restart"
SHUTTING_DOWN = "shutdown"
#: How the gateway ended when it said nothing: its process was killed, crashed or lost its machine.
#: ``stopping_for`` never answers it; the next start reads it off a turn that has no ending
#: (``dashboard.chat_phase.say_if_cut``).
KILLED = "killed"

# ── where a chat's attached files are saved (``chat_traces``) ────────────────────────────────

#: The folders of a home a chat's attached files are saved in. Two, because a screen capture takes
#: one of two routes to the same chip: the browser snip uploads a PNG like any other file
#: (``uploads/``), while the native ``screencapture -i`` writes to ``screenshots/`` and threads the
#: path straight in.
ATTACHMENT_FOLDERS = ("uploads", "screenshots")


def attachment_roots_in(home: Path) -> tuple[str, ...]:
    """The attachment folders of the home *home*, each resolved and ending in the separator."""
    return tuple(str((home / name).resolve()) + os.sep for name in ATTACHMENT_FOLDERS)


# ── how a question the owner was asked ends (``owner_questions``) ──────────────────────────

#: How a question ends. The first two are her answer; the last two end it with none.
ANSWERED = "answered"
SKIPPED = "skipped"
EXPIRED = "expired"
CANCELLED = "cancelled"
UNANSWERED = frozenset({EXPIRED, CANCELLED})
#: Shown, with no way to send an answer back (``OwnerQuestions.show_unanswerable``).
UNANSWERABLE = "unanswerable"

# ── what a message's row keeps of its own words (``own_words``) ───────────────────────────────

#: The ``meta`` key of a message whose text holds more than its sender typed: the words they did
#: type, ``""`` when none. Written only by the code that composed the row; a send's own meta never
#: carries it (``dashboard.chat_handlers`` drops it), because a key a client could set would let a
#: message teach something other than what it says.
OWN_WORDS = "own_words"

#: The ``meta`` key of a message a saved prompt ran in place of: ``{"name", "text"}``, the prompt
#: and the text the agent was sent for it. The chat shows that text under the message, folded and
#: labelled as the prompt's, and it is never part of ``own_words.own_words``.
RAN_PROMPT = "ran_prompt"

#: The ``meta`` key of the blocks a person pasted into a message: ``[{"seq", "lines", "content"}]``.
#: The composer sends each block in the message's text where its ``[Paste #N]`` marker stood in the
#: draft, and the blocks beside it, whichever way the message is sent: a send, a steer, a queued
#: send, an edit or a rewind. The message's row keeps them, so the chat shows each block as its
#: chip again, and learning reads them as material, never as her words.
PASTES = "pastes"

# ── what the chat runner says where a turn ended short ──────────────────────────────────────

#: Said where a conversation is when its turn stopped before it finished, nobody asked for the
#: stop, and nothing said why: its runtime was reset under it, a queued turn ran out of time. A
#: stop that says why (the loop breaker's) is that turn's error instead, and a turn the gateway
#: ended says it did (below).
TURN_CUT_SHORT_NOTICE = "The reply stopped before it finished. Send your message again to retry."
#: Said where a conversation is when the gateway ended its turn to restart, or to shut down —
#: persisted, so the chat still says it after the restart, and on the channel it is linked to. A
#: gateway that was killed says nothing as it goes: the chat says it when it comes back.
TURN_INTERRUPTED_NOTICES = {
    RESTARTING: (
        "The gateway restarted before this reply finished. Send your message again to retry."
    ),
    SHUTTING_DOWN: (
        "The gateway shut down before this reply finished. Send your message again to retry."
    ),
    KILLED: "PersonalClaw stopped in the middle of this answer. Some of its work may be done.",
}
#: The ``meta`` key of a line that is for the person alone, an error line without saying so: the
#: chat shows it, and neither a model, the chat search nor the memory reads it
#: (:func:`is_for_the_person`).
FOR_THE_PERSON = "for_the_person"


def is_for_the_person(row: Mapping[str, Any]) -> bool:
    """Whether *row* is a line for the person alone: an error PersonalClaw says where a turn ended
    on one, or a line marked as such (:data:`FOR_THE_PERSON`). What it tells is what to do now, a
    model to check or a message to send again, and nothing anyone said."""
    if row.get("role") == "error":
        return True
    meta = row.get("meta")
    return isinstance(meta, Mapping) and meta.get(FOR_THE_PERSON) is True


# ── a line about one call of a turn (``dashboard.step_notes``) ──────────────────────────────

#: The ``meta`` key naming the call a line is about. Never ``tool_call_id``: that names a call's own
#: row, the one its result, its refined details and its mark on the session map are found by.
ABOUT_CALL = "about_call"

#: The ``meta`` key holding the line's sentence, as the call's card shows it.
NOTE = "note"

#: How the line about a call a gate refused before it ran begins
#: (``dashboard.step_notes.note_refusal``): what a reader of the transcript knows a refused call
#: by, as a Retry does (``repeated_steps``).
NOT_RUN = "Not run: "

#: The ``meta`` keys of that line naming the gate that refused the call, in the gates' own words
#: (``llm.events.REFUSED_BY_WORDS``, or a tool's own control), and the rule it refused it by: what
#: the call's part in the turn says (``turns.ToolPart.refused_by``, ``refused_rule``).
REFUSED_BY = "refused_by"
REFUSED_RULE = "refused_rule"

# ── an approval's answers, and its endings with none (``dashboard.approval_state``) ─────────

#: The in-chat card's closed decision vocabulary — must stay in step with the frontend's
#: ApproveAction union (web/src/pages/ChatPage.tsx). Past tense throughout: "approved"/"rejected",
#: NOT the "approve"/"reject" pair ``/api/approvals/{id}/{action}`` takes. Anything outside this
#: set is a 400 at the route, never a silent denial.
SESSION_APPROVAL_ACTIONS = frozenset(
    {"approved", "rejected", "trust", "trust_agent", "trust_reads", "yolo"}
)

#: The two ways an approval ends without an answer. Also the two values a chat transcript's
#: permission row records for them, so a reload renders what happened instead of a live card.
UNANSWERED_OUTCOMES = frozenset({"expired", "cancelled"})

# ── what a turn's last answer row is stamped with (``dashboard.chat_session_map``) ─────────

#: The ``meta`` key the per-turn telemetry record is persisted under, on the LAST
#: assistant message of the turn. Absent = this turn reported no telemetry (an old
#: message, or a turn whose provider supplied nothing) — never "zero cost".
TURN_TELEMETRY_KEY = "turn_telemetry"

#: The ``meta`` key the per-turn summary LABEL is persisted under, on the turn's last
#: assistant message — the same seam and the same reason as :data:`TURN_TELEMETRY_KEY`
#: (one turn, one record, on the message the turn ends with). Absent = this turn had
#: nothing to say that its own opening words do not already say, and the mark falls back
#: to ``dashboard.chat_session_map.preview_text``. Absence is therefore a real answer, never an
#: empty label.
TURN_SUMMARY_KEY = "summary"

#: The ``meta`` key that says HOW the turn's reply ended, on the same last assistant message —
#: present only when it did not finish: ``"length"``, the reply reached the model's output cap and
#: stopped mid-sentence, or ``"incomplete"``, the model's answer was cut off (its stream ended
#: before its provider said it was finished) and the reply is the part that arrived. Named after
#: OpenAI's ``finish_reason`` because that is the vocabulary a reader of the transcript already
#: knows. Absent = the reply finished on its own, the common case, so a consumer never has to
#: special-case an ``"end_turn"`` it would only ignore.
FINISH_REASON_KEY = "finish_reason"

#: The ``meta`` key that says the turn's reply came from a model OTHER than the one chosen for it:
#: the sentence (``ModelSubstitution.sentence``, "Ran on X instead of Researcher's model Y: …"),
#: on the same last assistant message. Absent = the chosen model answered.
MODEL_SUBSTITUTION_KEY = "model_substitution"

#: The ``meta`` key that records what the turn LEARNED — ``[{origin, text, ref?}]``, one entry per
#: learned-chip the after-turn review announced (a preference, or a lesson), on the same last
#: assistant message. The live chip is an ``activity_event``; this is the copy a reload reads.
#: Absent = the turn learned nothing.
LEARNED_KEY = "learned"

#: The ``meta`` key holding what fed the turn — its line's ``kind`` and the sentence saying how much
#: context it was handed ("Injected 1,204 chars of context …", or that none of it was your memory)
#: — on the same last assistant message. The live line is an ``activity_event`` the turn's footer
#: shows; this is the copy a reload reads. Absent = the turn said nothing about its context, as a
#: follow-up turn on the same runtime does not.
CONTEXT_FED_KEY = "context_fed"

# ── a status mark an older release wrote at the head of a row ────────────────────────────────

# Tool/status turns once persisted their content with a leading status emoji
# (a wrench for a call, a prohibition sign for blocked/rejected, a check for
# approved). That violated the no-emoji rule and made the emoji a load-bearing
# sentinel, so new writes carry the bare title/text. This strips a leading
# pictographic sentinel + following space from ALREADY-PERSISTED sessions on read,
# so historical turns still render a clean tool name. No-op for new content.
_LEADING_STATUS_EMOJI_RE = re.compile(r"^[\U0001F000-\U0001FAFF☀-➿️⬀-⯿]+\s*")


def strip_status_sentinel(content: str) -> str:
    """Remove a legacy leading status-emoji sentinel from persisted turn content."""
    return _LEADING_STATUS_EMOJI_RE.sub("", content).strip() if content else content
