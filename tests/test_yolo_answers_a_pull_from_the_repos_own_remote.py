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
from test_yolo_answers_a_fetch_from_a_named_host import _egress, _metadata, _rows

from personalclaw import approval_grants, configured_remote, owner_only, run_bounds, trust_mode
from personalclaw.approval_grants import TRUST, YOLO, stands_for_call

pytestmark = pytest.mark.security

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
