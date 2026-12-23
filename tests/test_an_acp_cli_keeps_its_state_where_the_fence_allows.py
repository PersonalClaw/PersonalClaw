"""Each ACP agent CLI keeps its own state where the sandbox lets it write, so its first start works.

The sandbox refuses the agent a write to ``<home>/agents``, ``hooks``, ``grants`` and
``config.json`` (#3725), and it now fences those names whether they exist or not. So the question
for every ACP app is where its CLI keeps its own state, and whether that is still writable. Read
from each app's code and its CLI's documented defaults:

* claude-code: ``CLAUDE_CONFIG_DIR``, which the app points at ``<home>/cc-config`` and creates
  before it spawns the CLI, and a cache in the user's cache folder;
* codex: ``CODEX_HOME``, by default ``~/.codex``;
* gemini: ``~/.gemini``;
* kiro: ``~/.kiro`` and the user's data folder. Its app turns the host sandbox off, because the
  CLI sandboxes itself and the host's profile cannot nest around it.

None of those is an owner-only name, and none is inside one. A stub stands in for each CLI here,
because a real agent CLI does more than keep state in HOME: in a scratch home, one handshake
started a machine-wide MCP server that fetched and cached a credential. The stub writes where its
CLI writes, through the real ACP spawn and the real sandbox, and reports every write that failed.
The control is the same stub refused ``<home>/agents``.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from test_a_sandbox_writes_in_the_home_only_where_it_works import homes  # noqa: F401
from test_the_home_fence_holds_its_names import _launch_under_a_recording_kernel

import personalclaw.config.loader as loader
from personalclaw.acp.dialect import get_dialect
from personalclaw.sandbox import detect_backend

#: The folder of the home one dialect's CLI keeps its state in.
_FOLDER = get_dialect("claude-code").keeps_its_state_in()

_CACHE = "Library/Caches" if sys.platform == "darwin" else ".cache"
_DATA = "Library/Application Support" if sys.platform == "darwin" else ".local/share"

#: What each CLI writes at its first start, relative to ``$HOME`` unless it names a variable, and
#: the sandbox mode its app spawns it with.
_CLIS: dict[str, dict] = {
    "claude-code": {
        "sandbox_mode": "auto",
        "writes": [
            "$CLAUDE_CONFIG_DIR/.claude.json",
            "$CLAUDE_CONFIG_DIR/sessions/1.json",
            f"{_CACHE}/claude-cli-nodejs/workspace/mcp-logs-core/log.jsonl",
        ],
    },
    "codex": {
        "sandbox_mode": "auto",
        "writes": [".codex/config.toml", ".codex/state_5.sqlite", ".codex/tmp/arg0/lock"],
    },
    "gemini": {"sandbox_mode": "auto", "writes": [".gemini/settings.json", ".gemini/tmp/x"]},
    "kiro": {
        "sandbox_mode": "off",
        "writes": [".kiro/settings/cli.json", f"{_DATA}/kiro-cli/data.sqlite3"],
    },
}

_STUB = textwrap.dedent("""
    import json, os, sys
    home, report, pc_home = os.environ["HOME"], sys.argv[1], sys.argv[2]
    failed = []
    for rel in json.loads(sys.argv[3]):
        if rel.startswith("$"):
            var, _, rest = rel[1:].partition("/")
            path = os.path.join(os.environ[var], rest)
        else:
            path = os.path.join(home, rel)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # Write the way these CLIs do: a new file renamed over the old one.
            with open(path + ".tmp", "w") as f:
                f.write("state")
            os.replace(path + ".tmp", path)
        except OSError as exc:
            failed.append([rel, exc.strerror])
    try:
        os.makedirs(os.path.join(pc_home, "agents"), exist_ok=True)
        with open(os.path.join(pc_home, "agents", "personalclaw.json"), "w") as f:
            f.write("{}")
        refused = False
    except OSError:
        refused = True
    with open(report, "w") as f:
        json.dump({"failed": failed, "agents_refused": refused}, f)
    """)


@pytest.fixture
def home(tmp_path, monkeypatch):
    user = tmp_path / "user"
    pc = user / ".personalclaw"
    (pc / "workspace").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("PERSONALCLAW_HOME", str(pc))
    monkeypatch.setattr(loader, "config_dir", lambda: pc)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    return pc


needs_a_sandbox = pytest.mark.skipif(
    detect_backend("auto") == "none", reason="needs an OS sandbox to measure what it allows"
)


async def _first_start(
    home: Path, cli: str, tmp_path: Path, more: dict[str, str] | None = None
) -> dict:
    from personalclaw.acp.transport import AcpProcess

    stub = tmp_path / f"stub-{cli}.py"
    stub.write_text(_STUB)
    report = home / "workspace" / f"{cli}-report.json"
    extra_env: dict[str, str] = dict(more or {})
    if cli == "claude-code":
        # What the app does before the spawn (`claude-code-agent/provider.py`, `_build_env`).
        (home / "cc-config").mkdir()
        extra_env["CLAUDE_CONFIG_DIR"] = str(home / "cc-config")
    proc = AcpProcess(
        command=[
            sys.executable,
            str(stub),
            str(report),
            str(os.path.realpath(home)),
            json.dumps(_CLIS[cli]["writes"]),
        ],
        work_dir=home / "workspace",
        sandbox_mode=_CLIS[cli]["sandbox_mode"],
        extra_env=extra_env,
        state_folder=get_dialect(cli).keeps_its_state_in(),
    )
    await proc.spawn()
    assert proc.process is not None
    await asyncio.wait_for(proc.process.wait(), timeout=60)
    proc.teardown()
    assert report.exists(), proc.stderr_tail()
    return json.loads(report.read_text())


@needs_a_sandbox
@pytest.mark.parametrize("cli", sorted(_CLIS))
def test_an_acp_cli_first_start_keeps_its_state(home, tmp_path, cli):
    result = asyncio.run(_first_start(home, cli, tmp_path))

    assert result["failed"] == [], f"{cli}'s own state was refused: {result['failed']}"
    if _CLIS[cli]["sandbox_mode"] != "off":
        assert result["agents_refused"], "the control: the sandbox refuses <home>/agents"


#: Reads the file at ``$1`` and writes one beside it: a word for each that worked.
_USES = (
    'echo ran; (cat "$1" >/dev/null) 2>/dev/null && echo read;'
    ' (echo x >"$1.new") 2>/dev/null && echo wrote; true'
)


#: The launches that start no agent CLI.
_COMMAND, _BACKEND = "a command", "an app's backend"


def _used(target: Path, launch: str, mode: str = "auto") -> list[str]:
    """What *launch* at *mode* does at *target*: :data:`_COMMAND`, :data:`_BACKEND` or the CLI a
    dialect of that name drives."""
    from personalclaw import sandbox, sandbox_writes
    from personalclaw.sandbox_providers.base import SandboxSpec
    from personalclaw.sandbox_providers.none import NoneSandboxProvider

    argv = ["/bin/sh", "-c", _USES, "sh", str(target)]
    if launch == _COMMAND:
        wrapped, cleanup = sandbox.wrap_argv(argv, mode)
    elif launch == _BACKEND:
        handle = NoneSandboxProvider().wrap(SandboxSpec(mode=mode), argv)
        wrapped, cleanup = handle.argv, handle._cleanup_path
    else:
        folder = get_dialect(launch).keeps_its_state_in()
        with sandbox_writes.serving_tools():
            handle = NoneSandboxProvider().wrap(SandboxSpec(mode=mode, state_folder=folder), argv)
        wrapped, cleanup = handle.argv, handle._cleanup_path
    try:
        ran = subprocess.run(wrapped, capture_output=True, text=True, timeout=60)
    finally:
        sandbox.remove_wrap(cleanup)
    assert ran.returncode == 0, ran
    return ran.stdout.split()


# closest: test_an_acp_cli_first_start_keeps_its_state; not extended because it asks where a CLI may keep its state, and this who else may use that place  # noqa: E501
@needs_a_sandbox
@pytest.mark.parametrize("mode", ["auto", "cc", "strict"])
def test_the_folder_a_cli_keeps_its_state_in_is_its_own_launches_alone(home, mode):
    """The CLI's own launch reads and writes its folder at every level. A command, an app's
    backend, another agent CLI and one with no dialect of its own do neither."""
    state = home / _FOLDER / "state.json"
    state.parent.mkdir()
    state.write_text("kept")
    assert _used(state, "claude-code", mode) == ["ran", "read", "wrote"]
    (home / _FOLDER / "state.json.new").unlink()
    for other in (_COMMAND, _BACKEND, "codex", ""):
        assert _used(state, other, mode) == ["ran"], other
    assert os.listdir(home / _FOLDER) == ["state.json"]


# closest: test_the_folder_a_cli_keeps_its_state_in_is_its_own_launches_alone; not extended because there the folder is there, and this starts without it  # noqa: E501
@needs_a_sandbox
def test_a_missing_folder_is_made_for_the_cli_that_keeps_its_state_there(home):
    """The launch makes the CLI's folder, 0700, before it starts, as no launch can on Linux once
    it is in the sandbox. Another CLI's launch makes none."""
    assert _used(home / _FOLDER / "state.json", "codex") == ["ran"]
    assert not (home / _FOLDER).exists()
    assert _used(home / _FOLDER / "state.json", "claude-code") == ["ran", "wrote"]
    assert stat.S_IMODE(os.lstat(home / _FOLDER).st_mode) == 0o700


# closest: test_an_acp_cli_first_start_keeps_its_state; not extended because there the variable names the CLI's own folder, and this another one  # noqa: E501
@needs_a_sandbox
def test_a_variable_that_names_another_folder_of_the_home_opens_none(home, tmp_path, monkeypatch):
    """The folder comes from the dialect: a CLI whose environment names another folder of the
    home is refused there, whatever its app put in the variable."""
    (home / "other").mkdir()
    monkeypatch.setitem(_CLIS["claude-code"], "writes", ["$ELSEWHERE/state.json"])
    env = {"ELSEWHERE": str(home / "other")}
    result = asyncio.run(_first_start(home, "claude-code", tmp_path, env))
    assert [path for path, _why in result["failed"]] == ["$ELSEWHERE/state.json"]
    assert os.listdir(home / "other") == []


# closest: test_a_missing_folder_is_made_for_the_cli_that_keeps_its_state_there; not extended because it starts a launch, and this reads which names count  # noqa: E501
def test_only_a_folder_a_dialect_names_at_the_top_of_the_home_counts(home, tmp_path, monkeypatch):
    """The folder is written and shown for the launch that names it, and is never in the list every
    launch is shown. A link at its name gives nothing and is left as it is, and so does a name no
    dialect gives. Neither would another entry's name if a dialect gave it."""
    from personalclaw import sandbox, sandbox_writes
    from personalclaw.acp import dialect

    def named(folder: str) -> tuple[str, bool]:
        with sandbox_writes.keeping(folder):
            assert _FOLDER not in sandbox.home_view_admits()
            return sandbox_writes._state_folder(), folder in sandbox_writes.home_writes()

    before = sandbox_writes.home_writes()
    assert named(_FOLDER) == (_FOLDER, True)
    assert sandbox_writes.home_writes() == before
    (home / _FOLDER).rmdir()
    (tmp_path / "outside").mkdir()
    (home / _FOLDER).symlink_to(tmp_path / "outside")
    assert named(_FOLDER) == ("", False)
    assert (home / _FOLDER).is_symlink()
    for name in ("", ".", "..", f"{_FOLDER}/deeper", str(tmp_path / "outside")):
        assert named(name) == ("", False), name
    others = ("apps", "auth", "Auth", "hooks", "session_key", "snapshots", "sandbox-tmp")
    for name in others:
        assert named(name) == ("", False), name
    monkeypatch.setattr(dialect, "state_folders", lambda: frozenset((*others, "workspace")))
    for name in ("apps", "auth", "Auth", "hooks", "snapshots", "sandbox-tmp"):
        assert named(name) == ("", False), name
    # The workspace is written already, as before, and is no CLI's state folder.
    assert named("workspace") == ("", True)
    assert sorted(os.listdir(home)) == [_FOLDER, "workspace"]


# closest: test_only_a_folder_a_dialect_names_at_the_top_of_the_home_counts; not extended because it reads the plan, and this the launcher that holds it on Linux  # noqa: E501
@pytest.mark.parametrize("kept", [False, True])
def test_the_linux_launcher_shows_the_folder_to_that_launch_alone(
    homes, tmp_path, kept  # noqa: F811
):
    """Under the stand-in kernel, the launcher binds the folder back writable and hides nothing
    over it for the CLI that keeps its state there, in the home in use; for every other launch,
    and in the other home, it hides the folder."""
    from personalclaw import sandbox_writes

    for each in homes:
        (each / _FOLDER).mkdir()
    with sandbox_writes.keeping(_FOLDER if kept else ""):
        run, mounts, _runtime = _launch_under_a_recording_kernel(tmp_path, "standard", fail=[])
    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    in_use, other = (os.path.join(os.path.realpath(each), _FOLDER) for each in homes)

    def hidden(target: str) -> bool:
        return any(m[1] == target and m[0] and m[0] != target for m in mounts)

    assert (hidden(in_use), hidden(other)) == (not kept, True)
    assert any(m[0] == m[1] == in_use for m in mounts) == kept


# closest: test_each_seat_that_starts_an_agent_cli_hands_its_tier_the_dialects_answer (tests/test_a_sandboxed_run_reaches_no_other_programs_socket_or_the_keychain.py); not extended because it reads the keychain's answer, and this the folder's  # noqa: E501
def test_each_seat_that_starts_the_cli_names_its_folder(tmp_path, monkeypatch):
    """A one-session client and a pooled connection each hand their tier the folder the dialect
    names: one dialect names one, and every other none."""
    import personalclaw.sandbox_providers as providers
    from personalclaw.acp.client import AcpClient
    from personalclaw.acp.dialect import _DIALECTS
    from personalclaw.acp.session import AcpConnection

    asked: list[str] = []

    class Stop(Exception):
        pass

    class Tier:
        def wrap(self, spec, argv):
            asked.append(spec.state_folder)
            raise Stop

    monkeypatch.setattr(providers, "resolve_provider", lambda name: Tier())
    for name in ("claude-code", "codex", ""):
        dialect = get_dialect(name)
        client = AcpClient(work_dir=tmp_path, command=["cli"], dialect=dialect)
        with pytest.raises(Stop):
            asyncio.run(client._transport.spawn())
        with pytest.raises(Stop):
            asyncio.run(AcpConnection.spawn(command=["cli"], work_dir=tmp_path, dialect=dialect))
    assert asked == [_FOLDER, _FOLDER, "", "", "", ""]
    named = {name for name in _DIALECTS if get_dialect(name).keeps_its_state_in()}
    assert named == {"claude-code"}
