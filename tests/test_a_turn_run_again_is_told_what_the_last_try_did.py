"""A turn that runs again is told which steps the try it replaces had made.

Retry, Regenerate and a message sent again replace the attempt a turn made. When it had finished a
step that may have changed something, they ask first and name those steps. After the yes the agent
began anew without a word of them, so it wrote the file again or sent the message again.

It is told of them now, ahead of the message, with the sentence by which Regenerate asks for another
answer. Each case here reads what the model was sent, through the real routes and the real turn
engine (``chat_send_world``).
"""

from __future__ import annotations

import json

import pytest
from chat_send_world import World

from personalclaw.dashboard.repeated_steps import FinishedStep, RunAgain

pytestmark = pytest.mark.quick

ASKED = "Save the plan to notes/plan.md and tell the team."
REPLACED = "An earlier try at this message was replaced."
ANOTHER = "The user regenerated the previous response."
WROTE = ("write_file", {"path": "notes/plan.md", "content": "Ship on Friday."})
READ = ("read_file", {"path": "notes/plan.md"})
FAILED = ("error", "The reply stopped before it finished.")
ANSWERED = ("assistant", "Saved it and told the team.")


def _chat(world: World, call: tuple[str, dict], ends: tuple[str, str]) -> None:
    """A chat whose one turn made *call* and ended on *ends*."""
    session = world.state.get_or_create_session("s1")
    session.append("user", ASKED)
    tool, args = call
    made = {"tool_call_id": "c1", "input": json.dumps(args), "done": True, "output": "ok"}
    session.append("tool", tool, "msg msg-tool", meta=made)
    session.append(*ends)
    session.drain()


async def _run_again(world: World, route: str, body: dict) -> None:
    """Run the chat's turn again through *route*, with the owner's yes when it asks for one."""
    async with world.client() as client:
        url = f"/api/chat/sessions/s1/{route}"
        answer = await client.post(url, json=body)
        if answer.status == 409:
            confirm = (await answer.json())["error"]["detail"]["confirm"]
            answer = await client.post(url, json={**body, "confirm": confirm})
        assert answer.status == 200, await answer.text()
        await world.settled("s1")


@pytest.mark.parametrize(
    ("ends", "route", "body", "another"),
    [
        (FAILED, "regenerate", {}, False),
        (ANSWERED, "regenerate", {}, True),
        (ANSWERED, "edit-resend", {"content": ASKED, "index": 0, "again": True}, False),
    ],
    ids=["Retry", "Regenerate", "sent again"],
)
@pytest.mark.asyncio
async def test_the_model_is_told_what_the_replaced_try_did(tmp_path, ends, route, body, another):
    """🔴 Red before, each of them: the model was told of no step.

    Closest test: ``test_a_retry_over_a_finished_write_asks_first_and_runs_nothing``, which reads
    what the owner is asked and stands in for the turn."""
    world = World(tmp_path)
    _chat(world, WROTE, ends)

    await _run_again(world, route, body)

    sent = world.model.read()
    assert (sent.count(REPLACED), sent.count("- write_file (notes/plan.md)")) == (1, 1)
    assert ASKED in sent
    assert sent.count(ANOTHER) == int(another), "said once, by the one place that says it"
    assert REPLACED not in json.dumps(world.state._sessions["s1"].messages), "it is no message"


@pytest.mark.asyncio
async def test_a_try_that_only_read_is_not_told_of(tmp_path):
    """Closest test: ``test_the_model_is_told_what_the_replaced_try_did``, whose step wrote."""
    world = World(tmp_path)
    _chat(world, READ, FAILED)

    await _run_again(world, "regenerate", {})

    sent = world.model.read()
    assert ASKED in sent and REPLACED not in sent


def test_each_step_is_told_once_with_how_it_ended_and_the_rest_are_counted():
    """Closest test: ``test_a_finished_step_and_one_still_running_are_both_asked_about``, about the
    question's own list."""
    ended = [
        FinishedStep("c1", "write_file", "notes/plan.md"),
        FinishedStep("c2", "write_file", "notes/plan.md"),
        FinishedStep("c3", "team_post", "#plans", failed=True),
        FinishedStep("c4", "bash", "make deploy", running=True),
    ]
    many = [FinishedStep(f"n{i}", "write_file", f"notes/{i}.md") for i in range(14)]

    assert RunAgain(ended).told.splitlines()[1:-1] == [
        "- write_file (notes/plan.md)",
        "- team_post (#plans), which failed",
        "- bash (make deploy), still running when the try ended",
    ]
    assert RunAgain(many).told.splitlines()[-3:-1] == ["- write_file (notes/11.md)", "- 2 more"]
    assert RunAgain([]).told == ""
