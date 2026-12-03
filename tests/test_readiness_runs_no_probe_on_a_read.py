"""A readiness read answers from what is already measured: it starts no probe and sends no frame.

Every surface and every agent asks readiness, often for many subjects at once, so a read that probed
would start servers, CLIs or network checks on a page load. A read calls each subject's producer
once, loads each file a producer reads once per call however many subjects it asks (``per_read``),
and never measures, schedules or sends anything. The fixture board counts all three.

``since`` is when the subject entered its state: the producer's measurement time on first sight when
it gives one, kept while the state holds, and new when it changes. It lives in memory, so a restart
starts it again. A restart holds no readiness work to continue, repeat or review either: the next
read answers again from the boards, the owner sees the same words for the same facts, and nothing is
sent until a producer touches a subject.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from readiness_rows import Board, display_mask, fresh_module, readiness, register_every_kind

pytestmark = pytest.mark.quick


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A registry, a frame sender and a memory of this test's own."""
    yield from fresh_module(monkeypatch)


class _Frames:
    """A frame sender that records what it was asked to send."""

    _ws_loop = None

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    def broadcast_ws(self, msg_type: str, data: Any) -> None:
        self.sent.append((msg_type, data))


def _board() -> Board:
    rd = readiness()
    return Board(
        facts={
            "notes": ("notes", [rd.Fact(state="needs_sign_in", reason="It is signed out.")]),
            "wiki": ("Team wiki", []),
            "mail": ("Mail", [rd.Fact(state="switched_off", reason="The owner turned it off.")]),
        }
    )


def test_a_read_calls_the_producer_and_never_measures_schedules_or_sends():
    rd = readiness()
    board = _board()
    register_every_kind(board)
    frames = _Frames()
    rd.send_frames_through(frames)
    one = rd.capability_readiness("mcp:notes")
    known, unknown = rd.readiness_of(["mcp:notes", "mcp:wiki", "app:mail", "mcp:gone", "nope"])
    assert one.state == "needs_sign_in"
    assert [r.subject for r in known] == ["mcp:notes", "mcp:wiki", "app:mail"]
    assert unknown == ["mcp:gone", "nope"]
    assert (board.reads, board.measured) == (5, 0)
    assert frames.sent == [] and rd._due == {}


def test_a_file_a_producer_reads_is_loaded_once_per_read_however_many_subjects():
    rd = readiness()
    board = _board()
    register_every_kind(board)
    rd.readiness_of([f"mcp:notes/tool-{n}" for n in range(100)] + ["app:mail", "mcp:wiki"])
    assert (board.reads, board.loads) == (102, 1)
    rd.capability_readiness("mcp:notes")
    rd.capability_readiness("mcp:wiki")
    assert board.loads == 3, "each call is its own read: a later one loads afresh"
    assert rd.per_read("outside-a-read", lambda: "loaded") == "loaded"


def test_a_subject_asked_twice_in_one_read_is_answered_once():
    rd = readiness()
    board = _board()
    register_every_kind(board)
    known, unknown = rd.readiness_of(["mcp:notes", "mcp:notes", "mcp:gone", "mcp:gone"])
    assert [r.subject for r in known] == ["mcp:notes"] and unknown == ["mcp:gone"]
    assert board.reads == 2


def test_a_producer_that_fails_reads_as_could_not_check():
    rd = readiness()

    def failing(name: str, part: str) -> Any:
        raise OSError("the server list could not be read")

    rd.register_producer("provider", failing, mask=display_mask())
    answer = rd.capability_readiness("provider:bedrock")
    assert (answer.state, answer.action.kind, answer.label) == ("unknown", "check_again", "bedrock")
    assert answer.reason == "PersonalClaw couldn't read whether it can be used."
    assert answer.action.where == "#/settings/providers/bedrock"


def test_since_is_when_the_subject_entered_its_state():
    rd = readiness()
    measured = datetime(2026, 11, 20, 9, 30).timestamp()
    board = Board(facts={"notes": ("notes", [rd.Fact(state="failed", measured_at=measured)])})
    register_every_kind(board)
    first = rd.capability_readiness("mcp:notes")
    assert first.since == rd.instants.utc_iso(measured)
    board.facts["notes"] = ("notes", [rd.Fact(state="failed", reason="Again.")])
    assert rd.capability_readiness("mcp:notes").since == first.since, "the state held"
    board.facts["notes"] = ("notes", [])
    changed = rd.capability_readiness("mcp:notes")
    assert changed.state == "ready" and changed.since > first.since


def test_after_a_restart_readiness_answers_again_from_the_boards_and_sends_nothing(monkeypatch):
    """The restart scenario: nothing is continued, repeated, held or left for review. The owner
    reads the same state in the same words for the same facts, and ``since`` starts again."""
    rd = readiness()
    board = _board()
    register_every_kind(board)
    frames = _Frames()
    rd.send_frames_through(frames)
    before = rd.capability_readiness("app:mail")
    monkeypatch.setattr(rd, "_SINCE", {})  # what a restart forgets: readiness keeps it in memory
    monkeypatch.setattr(rd, "_last_sent", {})
    after = rd.capability_readiness("app:mail")
    assert (after.state, after.reason, after.action) == (before.state, before.reason, before.action)
    assert after.since >= before.since
    assert rd.STATE_WORDS[after.state].words == "Switched off"
    assert after.to_dict()["state"] == "switched_off"
    assert frames.sent == [] and board.measured == 0


def test_a_subject_nothing_answers_to_is_unknown_and_forgotten():
    rd = readiness()
    board = _board()
    register_every_kind(board)
    rd.capability_readiness("mcp:notes")
    assert "mcp:notes" in rd._SINCE
    del board.facts["notes"]
    with pytest.raises(rd.SubjectUnknown):
        rd.capability_readiness("mcp:notes")
    assert "mcp:notes" not in rd._SINCE
    with pytest.raises(rd.SubjectUnknown):
        rd.capability_readiness("skill:notes")


#: Characters no subject holds: a null, a line break, and a mark that reverses how text reads.
CONTROLS = ("\x00", "\n", "\u202e")


@pytest.mark.parametrize("char", CONTROLS, ids=["null", "newline", "right-to-left override"])
def test_a_subject_holding_a_control_character_is_refused_and_nothing_is_read(char):
    """A subject that would otherwise parse, with the character in its name, at its end, or in its
    part: refused by the grammar, unknown to every read, and no app may read it, its own
    included. Its producer is never asked, so the text never comes back as a label."""
    rd = readiness()
    board = Board(facts={"reader:inbox": ("Inbox", []), "reader": ("Reader", [])})
    for name in (f"no{char}tes", f"notes{char}"):
        board.facts[name] = (name, [])
    register_every_kind(board)
    subjects = (
        f"mcp:no{char}tes",
        f"mcp:notes{char}",
        f"mcp:reader:in{char}box",
        f"app:reader/cal{char}endar",
    )
    for subject in subjects:
        with pytest.raises(ValueError, match="control character"):
            rd.parse_subject(subject)
        with pytest.raises(rd.SubjectUnknown):
            rd.capability_readiness(subject)
        assert rd.app_may_read("reader", subject, ["mcp:notes"]) is False, repr(subject)
    known, unknown = rd.readiness_of(subjects)
    assert known == [] and unknown == list(subjects)
    assert board.reads == 0, "no producer is asked about a refused subject"
