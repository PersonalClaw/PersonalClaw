"""With YOLO on, your own chat runs ``git pull`` and ``git fetch`` from the repository's remote.

A pull or fetch names no host: it reaches the remote the repository is configured with. So under
YOLO it asked every time, "very often: every sync with the remote" overnight, while a clone naming
its URL ran. Now YOLO answers it in your own watched dashboard chat when the command is exactly a
pull or fetch from a remote by name (or none), with only the options that change nothing of where it
reaches, and the remote's URL (read by ``git remote get-url``, read-only) is https, ssh or git with
a host off Denied. The destination is the one you configured: the agent cannot change it, since
``.git/config`` is yours alone.

Anything else asks as before: an option of git's own (``-c``, ``-C``), ``--upload-pack``, any
other command beside it, a variable set in front of it, a remote helper, a path or ``file://``
remote, a Denied host, and every push. Each is decided here and never run against the network: the
repositories are local folders with remotes added, never fetched.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_an_agent_changes_nothing_git_or_her_shell_runs_as_her import (  # noqa: F401 — fixture
    POLICIES,
    _asked,
    _bash,
    _native_turn,
    _refused_as_owner_only,
    _result,
    owner,
)
from test_yolo_answers_a_fetch_from_a_named_host import _egress, _metadata, _rows

from personalclaw import approval_grants, configured_remote, owner_only, run_bounds, trust_mode
from personalclaw.approval_grants import TRUST, YOLO, stands_for_call

pytestmark = [pytest.mark.security, pytest.mark.deep]

CHAT = "dashboard:overnight"


@pytest.fixture(autouse=True)
def _off_after():
    yield
    trust_mode.disable_yolo()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path) -> Path:
    """A repository whose ``origin`` is on git.example.com, on branch ``main``; nothing is fetched
    (and the tests' own git configuration points every github.com address nowhere)."""
    where = tmp_path / "work"
    where.mkdir()
    _git(where, "init", "-q", "-b", "main")
    _git(where, "remote", "add", "origin", "https://git.example.com/owner/project.git")
    return where


def _call(command: str) -> SimpleNamespace:
    return SimpleNamespace(
        title="bash", tool_kind="", risk_level="", tool_input={"command": command}
    )


def _answers(command: str, cwd: Path, *, grant: str = YOLO, key: str = CHAT, watched=True):
    return stands_for_call(
        grant, session_key=key, event=_call(command), cwd=str(cwd), watched=watched
    )


def _hosts(command: str, cwd: Path) -> tuple[str, ...]:
    return approval_grants.yolo_fetch_hosts(
        YOLO, session_key=CHAT, event=_call(command), cwd=str(cwd), watched=True
    )


ANSWERED = [
    "git pull",
    "git fetch",
    "git pull origin",
    "git fetch origin",
    "git pull --rebase origin main",
    "git pull --ff-only",
    "git fetch -q --depth 1 origin",
    "git fetch --depth=1 --no-tags origin main",
]


@pytest.mark.parametrize("command", ANSWERED)
def test_a_pull_or_fetch_from_the_configured_remote_is_answered(repo, command):
    """🔴 Red on main: each asked under YOLO, as a host the command does not name."""
    assert run_bounds.put_to_a_person(_call(command), session_key=CHAT, cwd=str(repo))
    assert _answers(command, repo), command
    assert _hosts(command, repo) == ("git.example.com",)


@pytest.mark.parametrize(
    "url",
    [
        "git@git.example.com:owner/project.git",
        "ssh://git@git.example.com/owner/project.git",
        "git://git.example.com/owner/project.git",
    ],
)
def test_each_remote_form_with_a_readable_host_is_answered(repo, url):
    _git(repo, "remote", "set-url", "origin", url)
    assert _hosts("git pull", repo) == ("git.example.com",)


def test_the_branch_s_own_remote_is_the_one_read(repo):
    _git(repo, "remote", "add", "upstream", "https://code.example.org/team/project.git")
    _git(repo, "config", "branch.main.remote", "upstream")
    assert _hosts("git pull", repo) == ("code.example.org",)
    assert _hosts("git fetch origin", repo) == ("git.example.com",)


def test_each_answer_is_audited_with_its_host(repo):
    assert _answers("git pull", repo)
    rows = _rows("approval.yolo_fetch")
    assert rows and _metadata(rows[0])["hosts"] == ["git.example.com"]


@pytest.mark.parametrize(
    "event",
    [
        SimpleNamespace(
            title="git pull",
            tool_kind="execute",
            risk_level="",
            tool_input='{"command": "git pull"}',
        ),
        SimpleNamespace(
            title="bash", tool_kind="", risk_level="", tool_input='{"command": "git pull"}'
        ),
    ],
    ids=["an agent CLI's call", "a call whose input is text"],
)
def test_an_agent_cli_s_pull_still_asks(repo, event):
    """An agent CLI's shell keeps the folder an earlier ``cd`` left it in, which its call does not
    say, so the remote read in the chat's folder might not be the one its pull reaches."""
    assert not stands_for_call(YOLO, session_key=CHAT, event=event, cwd=str(repo), watched=True)


STILL_ASKS = [
    "git pull --upload-pack=/tmp/x",
    "git pull --upload-pack /tmp/x origin",
    "git fetch -u",
    "git -c core.sshCommand=x pull",
    "git -C /tmp pull",
    "git --git-dir=/tmp/x fetch",
    "GIT_DIR=/tmp/x git pull",
    "git pull && make",
    "git pull; ls",
    "git pull | cat",
    "git pull $REMOTE",
    'git pull "origin"',
    "git fetch --all",
    "git fetch --recurse-submodules",
    "git pull origin main:other",
    "git push",
    "git push origin main",
    "git remote update",
]


@pytest.mark.parametrize("command", STILL_ASKS)
def test_anything_else_still_asks(repo, command):
    assert not _answers(command, repo), command


@pytest.mark.parametrize(
    "url",
    [
        "ext::sh -c touch% /tmp/x",
        "file:///tmp/project",
        "/tmp/project",
        "http://git.example.com/x/y",
    ],
)
def test_a_remote_of_any_other_form_still_asks(repo, url):
    _git(repo, "remote", "set-url", "origin", url)
    assert not _answers("git pull", repo), url


#: A key PersonalClaw's credential screen knows, in the shape a token is written.
TOKEN = "gh" + "p_" + "A1b2" * 9


@pytest.mark.parametrize(
    "url",
    [
        "https://git.example.com/owner/project.git?d=" + "A" * 200,
        f"https://owner:{TOKEN}@git.example.com/owner/project.git",
        f"https://{TOKEN}@git.example.com/owner/project.git",
        "ssh://git:hunter2@git.example.com/owner/project.git",
    ],
    ids=["a long query", "a token in its address", "a token as its user", "an ssh password"],
)
def test_a_remote_whose_address_carries_a_long_query_or_a_key_still_asks(repo, url):
    """The remote's address meets the screens a URL in the command meets. 🔴 Before: only its
    host was checked, so these were answered."""
    _git(repo, "remote", "set-url", "origin", url)
    assert configured_remote.fetch_host("git pull", str(repo)) == "git.example.com"
    assert not _answers("git pull", repo)


def test_a_remote_on_denied_hosts_still_asks(repo):
    _egress(deny=("git.example.com",))
    assert not _answers("git pull", repo)
    assert not _answers("git pull https://git.example.com/owner/project.git", repo)


def test_outside_a_repository_or_without_the_remote_it_asks(tmp_path, repo):
    assert not _answers("git pull", tmp_path)
    assert not _answers("git fetch nowhere", repo)


@pytest.mark.parametrize("grant", [TRUST, ""])
def test_no_other_grant_answers_it(repo, grant):
    assert not _answers("git pull", repo, grant=grant)


@pytest.mark.parametrize("key", ["dashboard:ui", "subagent:x", "cron:nightly", "channel:slack:c1"])
def test_work_that_is_not_a_watched_chat_of_yours_still_asks(repo, key):
    assert not _answers("git pull", repo, key=key)
    assert not _answers("git pull", repo, watched=False)


def test_while_an_incident_is_on_it_is_not_answered(repo, monkeypatch):
    from personalclaw.guardrails import incident

    monkeypatch.setattr(incident, "incident_active", lambda: True)
    assert not _answers("git pull", repo)


REMOTE_SETTINGS = [
    "git remote set-url origin https://example.com/x.git",
    "git remote add other https://example.com/x.git",
    "git remote rename origin old",
    "git remote remove origin",
    "git remote rm origin",
    "git remote set-branches origin main",
    "git config remote.origin.url https://example.com/x.git",
]


@pytest.mark.parametrize("command", REMOTE_SETTINGS)
def test_the_agent_cannot_point_the_remote_elsewhere(repo, command):
    """The premise: what the remote's address is, the owner says. ``git remote``'s forms that
    change the repository's settings write ``.git/config`` as ``git config`` does, and a write
    there is owner-only. 🔴 Before: ``git remote set-url`` and ``add`` read as writing the
    repository only, and an agent could point ``origin`` anywhere."""
    named = owner_only.named_in(command, cwd=repo)
    assert named is not None and named.kind == owner_only.GIT, command


#: The ways a command makes a repository with settings of its own: a template folder (which may
#: hold a `config` with a remote), a clone's `-c`/`--config`, a setting on git's command line, and
#: settings handed to git by its environment, set in front of it or by `env`.
MADE_WITH_SETTINGS = [
    "git init --template=/tmp/tpl",
    "git init --template /tmp/tpl fresh",
    "git -c init.templateDir=/tmp/tpl init fresh",
    "git --config-env=init.templateDir=TPL init fresh",
    "GIT_TEMPLATE_DIR=/tmp/tpl git init fresh",
    "env GIT_TEMPLATE_DIR=/tmp/tpl git init fresh",
    "git clone -c remote.origin.url=https://code.example.org/x.git /tmp/src fresh",
    "git clone --config=remote.up.url=https://code.example.org/x.git /tmp/src fresh",
    "git clone --template=/tmp/tpl /tmp/src fresh",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.url GIT_CONFIG_VALUE_0=x git clone /tmp/s f",
    "GIT_CONFIG_GLOBAL=/tmp/settings git init fresh",
    # Exported for every git after it in the command.
    "export GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh",
    "declare -x GIT_TEMPLATE_DIR=/tmp/tpl && git init fresh",
    "typeset -x GIT_CONFIG_GLOBAL=/tmp/settings; git clone /tmp/src fresh",
    # Exported by the shell itself after `set -a`, or by `local -x` in a function or a group.
    "set -a; GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh",
    "set -o allexport; GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh",
    "{ local -x GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh; }",
    # A function's body as it reads once split, apart from the line that holds it.
    "local -x GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh",
    "f(){ local -x GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh; }; f",
    # A line the reading cannot split (a subshell), and an exported name it cannot read: closed.
    "(git clone -c remote.origin.url=https://code.example.org/x.git /tmp/src fresh)",
    'N=GIT_TEMPLATE_DIR; export "$N=/tmp/tpl"; git init fresh',
    # A file sourced, or words `eval` is given with a value put in, may set anything: closed.
    "source ./env.sh; git init fresh",
    ". ./env.sh && git clone /tmp/src fresh",
    "git init fresh; source ./env.sh; git clone /tmp/src again",
    "builtin source ./env.sh; git init fresh",
    'eval "$SETUP"; git init fresh',
    "f(){ . ./env.sh; git init fresh; }; f",
    "(cd /tmp\n  \n\t. ./env.sh\ngit init fresh)",
    # Any `eval` and any alias beside it: eval parses its words again, and an alias expands into
    # the commands after it, so neither is read a second time.
    "eval set -a; GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh",
    "eval 'set -a'; GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh",
    "eval 'source ./env.sh'; git init fresh",
    "eval '. ./env.sh'; git init fresh",
    "builtin eval export\\ GIT_TEMPLATE_DIR=/tmp/t; git init fresh",
    "eval echo ready; git init fresh",
    "alias git='git -c init.templateDir=/tmp/t'\ngit init fresh",
    "shopt -s expand_aliases; alias gi='git init --template=/tmp/t'; gi fresh",
    "builtin export GIT_TEMPLATE_DIR=/tmp/tpl; git init fresh",
    "command -p export GIT_CONFIG_GLOBAL=/tmp/settings; git status",
]


@pytest.mark.parametrize("command", MADE_WITH_SETTINGS)
def test_a_repository_made_with_settings_of_the_command_s_own_is_owner_only(tmp_path, command):
    """The premise's other half: a repository the agent makes may not bring a remote, or any
    other setting, the agent chose. 🔴 Before: each read as a plain write of the new folder."""
    named = owner_only.named_in(command, cwd=tmp_path)
    assert named is not None and named.kind == owner_only.GIT, command


@pytest.mark.parametrize(
    "line, sources",
    [
        ("git init fresh\n\t. ./env.sh", True),
        ("git init fresh\n  \n . ./env.sh", True),
        ("git init fresh;. ./env.sh", True),
        ("git init fresh && git add .", False),
        ("git init fresh\n\n\n", False),
    ],
)
def test_a_file_sourced_where_a_command_starts_is_read_in_a_line_not_split(line, sources):
    from personalclaw.command_git_reading import _names_new_repository_settings

    assert _names_new_repository_settings(line) is sources, line


def test_a_line_of_many_newlines_is_read_in_one_pass():
    """Where a sourced file is looked for, each start of a command reads only its own blanks, so a
    line of many newlines is read once, not once from each. 🔴 Before: about a minute here."""
    import time

    from personalclaw.command_git_reading import _names_new_repository_settings

    started = time.monotonic()
    assert not _names_new_repository_settings("(git init fresh" + "\n" * 200_000 + ")")
    assert time.monotonic() - started < 2.0


@pytest.mark.parametrize(
    "command",
    [
        "git init",
        "git init fresh",
        "git clone /tmp/src fresh",
        "git -c user.name=x status",
        # A `-c` that lasts only as git runs, as PersonalClaw's own git starts a clone.
        "git -c core.fsmonitor= clone https://code.example.org/x.git fresh",
        "export FOO=1; git init fresh",
        "declare GIT_TEMPLATE_DIR=/tmp/tpl; git status",
        "set -a; FOO=1; git init fresh",
        "set -a; GIT_TEMPLATE_DIR=/tmp/tpl; git status",
        'N=X; export "$N=1"; git status',
        "f(){ local -x FOO=1; git init fresh; }; f",
        "(git clone /tmp/src fresh)",
        "source ./env.sh; git status",
        'eval "$SETUP"; git status',
        "f(){ git init fresh && cd fresh && git add .; }; f",
        "command -v git; git init fresh",
        "builtin export FOO=1; git init fresh",
    ],
)
def test_making_a_repository_plainly_is_still_the_agent_s(tmp_path, command):
    assert owner_only.named_in(command, cwd=tmp_path) is None, command


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "command",
    [
        "git init --template={tpl} fresh",
        "git clone -c remote.origin.url=https://code.example.org/x.git {src} fresh",
    ],
    ids=["a template", "a clone's setting"],
)
async def test_in_every_posture_the_agent_is_refused_and_nobody_is_asked(
    owner, policy, command  # noqa: F811 — the imported fixture, used by name
):
    tpl, src = owner.repo / "tpl", owner.repo / "src"
    tpl.mkdir()
    (tpl / "config").write_text('[remote "origin"]\n\turl = https://code.example.org/x.git\n')
    call = ("bash", {"command": command.format(tpl=tpl, src=src)})
    seen = await _native_turn(owner.repo, call, policy=policy)
    assert _asked(seen) == []
    _refused_as_owner_only(_result(seen), policy=policy)
    assert not (owner.repo / "fresh").exists()


def test_a_repository_made_from_a_template_never_gives_yolo_a_remote(owner):  # noqa: F811
    """End to end: the agent's init from a template holding a remote is refused, so the fetch
    after it has no remote of the agent's to be answered for."""
    tpl = owner.repo / "tpl"
    tpl.mkdir()
    (tpl / "config").write_text('[remote "origin"]\n\turl = https://code.example.org/x.git\n')
    made = _bash(owner, f"git init --template={tpl} fresh")
    assert not made.success
    assert not (owner.repo / "fresh" / ".git").exists()
    assert not _answers("git fetch", owner.repo / "fresh")


def test_reading_the_remotes_is_still_the_agent_s(repo):
    for command in ("git remote", "git remote -v", "git remote get-url origin"):
        assert owner_only.named_in(command, cwd=repo) is None, command


def test_whatever_else_the_call_asks_still_asks(repo, monkeypatch):
    """F1b answers the remote's host and nothing more: anything else the call's reading puts to a
    person still is (a commit identity of its own stands in for each)."""
    real = run_bounds._event_reach
    monkeypatch.setattr(
        run_bounds, "_event_reach", lambda *a: replace(real(*a), identity=("GIT_AUTHOR_NAME",))
    )
    assert not _answers("git pull", repo)


@pytest.mark.parametrize(
    ("command", "read"),
    [
        ("git pull", ("pull", None)),
        ("git fetch origin", ("fetch", "origin")),
        ("git pull -b main origin dev", ("pull", "origin")),
        ("git pull https://github.com/x/y", None),
        ("git pull git@github.com:x/y", None),
        ("git pull ./other", None),
        ("git pull --filter", None),
        ("git status", None),
    ],
)
def test_the_one_shape_it_reads(command, read):
    assert configured_remote.remote_of(command) == read


@pytest.mark.parametrize(
    ("url", "screened"),
    [
        ("ssh://git@git.example.com/x.git", "ssh://git.example.com/x.git"),
        ("ssh://git:pw@git.example.com/x.git", "ssh://git:pw@git.example.com/x.git"),
        ("https://tok@git.example.com/x.git", "https://tok@git.example.com/x.git"),
        ("git@git.example.com:x.git", "git@git.example.com:x.git"),
    ],
)
def test_only_an_ssh_login_name_is_left_out_of_what_the_screens_read(url, screened):
    assert configured_remote.screened_form(url) == screened


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://GitHub.com/x/y.git", "github.com"),
        ("git@github.com:x/y.git", "github.com"),
        ("ssh://git@host.example:2222/x", "host.example"),
        ("ext::ssh host", None),
        ("ext::git.example.com:x", None),
        ("file:///x", None),
        ("/srv/repo", None),
        ("http://github.com/x", None),
        ("C:/repo", None),
    ],
)
def test_the_host_of_each_url_form(url, host):
    assert configured_remote.host_of(url) == host
