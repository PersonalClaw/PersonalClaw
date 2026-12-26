"""A gateway killed in the middle of an answer: the chat says so when it comes back.

The other tests of this read a second state over the first one's files, in one process. This one
ends a process: a child runs a chat's turn over a home of the test's own, with the real handler,
turn engine and flush loop (``chat_send_world``), and is killed with SIGKILL while its model
answers, so nothing of it is cleaned up, said or saved on the way out. What the next start reads is
what the flush loop had written, and nothing else.

Closest test: ``test_turn_document.py``, whose restart is a second state beside the first, which
still runs. It cannot show that nothing the first one does as it ends is needed.
"""

from __future__ import annotations

import asyncio
import os
import pwd
import signal
import subprocess
import sys
from pathlib import Path

import pycache_guard
import pytest
from chat_send_world import World

from personalclaw.config import loader as config_loader
from personalclaw.turn_row_words import KILLED, TURN_INTERRUPTED_NOTICES

pytestmark = [pytest.mark.deep, pytest.mark.asyncio]

ASKED = "Write the loader for the garden config."

#: A child's first step, before it imports anything else of PersonalClaw. The suite keeps the
#: machine's keychain out by a mark in its own process, which no child inherits.
_KEYCHAIN_OFF = """
from personalclaw.sdk.testing import keychain_off

keychain_off()
"""

#: Runs one turn whose model never finishes, and says which once the file holds its question.
_GATEWAY = _KEYCHAIN_OFF + """
import asyncio, sys
from pathlib import Path
from chat_send_world import World

async def main():
    world = World(Path(sys.argv[1]), "The loader, first part.", hold=True)
    world.state._FLUSH_INTERVAL = 0.05
    world.state.start_flush_loop()
    async with world.client() as client:
        asked = await world.send(client, sys.argv[2])
        await world.model.answering.wait()
        while not world.file_rows(asked["session"]):
            await asyncio.sleep(0.01)
        print(asked["session"], asked["message_id"], flush=True)
        await asyncio.Event().wait()

asyncio.run(main())
"""


def _child_env(tmp_path: Path) -> dict[str, str]:
    """What a child is started with, and nothing else of the machine's: this test's home, a folder
    below this test's for its temporary files, this checkout, and the run's own folder for bytecode,
    without which it would read what an earlier run compiled beside the source. A test that was
    given the home of the person who runs it starts nothing."""
    tests = Path(__file__).resolve().parent
    home = config_loader.config_dir().resolve()
    theirs = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve() / ".personalclaw"
    assert home != theirs and theirs not in home.parents, "this is a person's own home"
    temporary = tmp_path / "childs-temporary-files"
    temporary.mkdir(exist_ok=True)
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "PERSONALCLAW_HOME": str(home),
        "PYTHONPATH": os.pathsep.join([str(tests.parent / "src"), str(tests)]),
        "TMPDIR": str(temporary),
        pycache_guard.ENV_VAR: os.environ[pycache_guard.ENV_VAR],
    }


#: What a child says of the switch it set: whether it could reach the machine's keychain.
_ASKED_OF_THE_CHILD = _KEYCHAIN_OFF + """
from personalclaw.config import credentials

print("keychain:", credentials.keychain_available())
"""


async def test_a_child_of_this_test_reaches_no_keychain(tmp_path):
    """The suite's switch holds in its own process alone, so the child is asked, not this one.

    Closest test: ``test_the_suite_never_reaches_the_machines_keychain.py``, about the suite."""
    child = subprocess.run(
        [sys.executable, "-c", _ASKED_OF_THE_CHILD],
        env=_child_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert child.returncode == 0, child.stderr[-2000:]
    assert child.stdout.strip() == "keychain: False", child.stdout


async def test_a_gateway_killed_while_it_answers_leaves_its_word_in_the_chat(tmp_path):
    gateway = subprocess.Popen(
        [sys.executable, "-c", _GATEWAY, str(tmp_path), ASKED],
        env=_child_env(tmp_path),
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert gateway.stdout is not None
        said = await asyncio.wait_for(asyncio.to_thread(gateway.stdout.readline), timeout=60)
    finally:
        gateway.kill()
        gateway.wait(timeout=10)
    assert gateway.returncode == -signal.SIGKILL, "it ended by itself, so nothing was shown"
    key, message_id = said.split()

    for start in ("the next start", "the one after it"):
        world = World(tmp_path)
        async with world.client() as client:
            resp = await client.get(f"/api/chat/sessions/{key}/turns/{message_id}")
            turn = await resp.json()
        assert turn["outcome"] == "interrupted", start
        world.state._flush_dirty_sessions()
        assert [(r["role"], r["content"]) for r in world.file_rows(key)] == [
            ("user", ASKED),
            ("error", TURN_INTERRUPTED_NOTICES[KILLED]),
        ], start
