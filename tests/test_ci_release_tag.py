"""Only a commit on main whose definitions are main's may become a ``v*`` tag (#4584).

``tools/ci/release_tag.py`` runs on a planted repository with a bare ``origin``: ``main`` holds a
release workflow, a later commit that changes only a README, and a later one that changes the
workflow; a branch holds a commit that is not on ``main``. The planted ``scripts/release_tags.py``
stands in for the release's parser, so the check is shown to read the checkout's own.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import zipfile
from collections.abc import Mapping
from pathlib import Path

import pytest
from breadth_jobs_shared import (
    BAD_LISTS,
    FAILED,
    FILLED,
    MAC,
    NO_RUNNER,
    NOT_FILLED,
    SKIPPED,
    UNION,
    UNTAKEN,
    Attempt,
    bad_list,
    job_list,
)

from tools.ci import breadth_evidence, merge_verdict, release_tag, trust

#: Shaped as the real parser is: postponed annotations and a frozen dataclass, which only load
#: when the module is registered while it runs.
PARSER = (
    "from __future__ import annotations\n"
    "import re\n"
    "from dataclasses import dataclass\n"
    "@dataclass(frozen=True)\n"
    "class ReleaseRef:\n"
    "    ref: str\n"
    "def parse_release_ref(ref: str) -> ReleaseRef:\n"
    "    if not re.fullmatch(r'v\\d+\\.\\d+\\.\\d+(-[0-9A-Za-z.]+)?', ref):\n"
    "        raise ValueError(f'{ref!r} is not a release tag (planted parser)')\n"
    "    return ReleaseRef(ref)\n"
)
#: A definition in the planted tree: a workflow, under the first of trust's definition roots.
RELEASE = trust.DEFINITION_ROOTS[0] + "release.yml"


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="Planted",
        GIT_AUTHOR_EMAIL="planted@example.invalid",
        GIT_COMMITTER_NAME="Planted",
        GIT_COMMITTER_EMAIL="planted@example.invalid",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=True
    )
    return done.stdout.strip()


def _commit(repo: Path, path: str, text: str, message: str) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def planted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    # The module's own git calls read the same isolated configuration.
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "-q", "--bare", "-b", "main")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(origin))
    _commit(repo, "scripts/release_tags.py", PARSER, "the parser")
    first = _commit(repo, RELEASE, "on: push\njobs: {}\n", "the release workflow")
    readme = _commit(repo, "README.md", "hello\n", "a README")
    _git(repo, "checkout", "-q", "-b", "side", first)
    side = _commit(repo, "side.txt", "off main\n", "a side commit")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "fetch", "-q", "origin")
    return {"repo": repo, "origin": origin, "first": first, "readme": readme, "side": side}


def _refusal(planted: dict[str, object], tag: str, commit: object) -> str:
    with pytest.raises(trust.Refused) as refused:
        release_tag.check(planted["repo"], tag, str(commit))  # type: ignore[arg-type]
    return str(refused.value)


def test_mains_tip_may_be_tagged(planted: dict[str, object]) -> None:
    release_tag.check(planted["repo"], "v1.2.3", str(planted["readme"]))  # type: ignore[arg-type]


def test_an_older_main_commit_with_mains_definitions_may_be_tagged(
    planted: dict[str, object],
) -> None:
    release_tag.check(planted["repo"], "v1.2.3", str(planted["first"]))  # type: ignore[arg-type]


def test_a_tag_the_release_parser_refuses_is_refused(planted: dict[str, object]) -> None:
    assert "planted parser" in _refusal(planted, "1.2.3", planted["readme"])
    assert "planted parser" in _refusal(planted, "v1.2", planted["readme"])


def test_a_commit_off_main_is_refused(planted: dict[str, object]) -> None:
    assert "is not on origin/main" in _refusal(planted, "v1.2.3", planted["side"])


def test_a_short_or_named_commit_is_refused(planted: dict[str, object]) -> None:
    assert "not a full commit id" in _refusal(planted, "v1.2.3", str(planted["readme"])[:12])
    assert "not a full commit id" in _refusal(planted, "v1.2.3", "main")


def test_an_older_commit_whose_release_workflow_main_has_changed_is_refused(
    planted: dict[str, object],
) -> None:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    _commit(repo, RELEASE, "on: push\njobs: {x: {}}\n", "a new release")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "fetch", "-q", "origin")
    reason = _refusal(planted, "v1.2.3", planted["readme"])
    assert f"{RELEASE} (modified)" in reason


def test_a_tag_that_exists_here_is_refused(planted: dict[str, object]) -> None:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    _git(repo, "tag", "v1.2.3", str(planted["first"]))
    assert "exists already" in _refusal(planted, "v1.2.3", planted["readme"])


def test_a_tag_that_exists_only_on_the_remote_is_refused(planted: dict[str, object]) -> None:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    _git(repo, "tag", "v1.2.4", str(planted["first"]))
    _git(repo, "push", "-q", "origin", "v1.2.4")
    _git(repo, "tag", "-d", "v1.2.4")
    assert "exists already" in _refusal(planted, "v1.2.4", planted["readme"])


def test_an_unreachable_remote_is_refused_not_passed(planted: dict[str, object]) -> None:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    _git(repo, "remote", "set-url", "origin", str(repo.parent / "no-such-origin.git"))
    assert "cannot tell whether v1.2.3 exists" in _refusal(planted, "v1.2.3", planted["readme"])


class FakePost:
    def __init__(self, *answers: tuple[int, object]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict[str, object]]] = []

    def __call__(self, path: str, body: dict[str, object]) -> tuple[int, object]:
        self.calls.append((path, body))
        return self.answers.pop(0)


COMMIT = "a" * 40
TAG_OBJECT = "b" * 40


def test_create_makes_the_annotated_tag_and_then_its_ref() -> None:
    post = FakePost((201, {"sha": TAG_OBJECT}), (201, {"ref": "refs/tags/v1.2.3"}))
    assert release_tag.create("owner/project", "v1.2.3", COMMIT, post) == TAG_OBJECT
    assert post.calls == [
        (
            "/repos/owner/project/git/tags",
            {"tag": "v1.2.3", "message": "PersonalClaw v1.2.3", "object": COMMIT, "type": "commit"},
        ),
        ("/repos/owner/project/git/refs", {"ref": "refs/tags/v1.2.3", "sha": TAG_OBJECT}),
    ]


def test_a_refused_tag_object_creates_no_ref() -> None:
    post = FakePost((403, {"message": "Resource not accessible by integration"}))
    with pytest.raises(trust.Refused, match="tag object was not created"):
        release_tag.create("owner/project", "v1.2.3", COMMIT, post)
    assert len(post.calls) == 1


def test_a_refused_ref_is_reported() -> None:
    post = FakePost((201, {"sha": TAG_OBJECT}), (422, {"message": "Repository rule violations"}))
    with pytest.raises(trust.Refused, match="refs/tags/v1.2.3 was not created"):
        release_tag.create("owner/project", "v1.2.3", COMMIT, post)


def _green_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """The controller's verdict on the commit's tree is green (its own tests are below)."""
    monkeypatch.setattr(
        release_tag, "controller_green", lambda repository, commit, get, *, repo: "PR #1"
    )


def _green_breadth(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commit's breadth is green (its own tests are below)."""
    monkeypatch.setattr(
        release_tag,
        "breadth_green",
        lambda repository, commit, get, download, *, repo: "https://breadth/run/1",
    )


def _green_runs(monkeypatch: pytest.MonkeyPatch, commit: str) -> None:
    """The commit's push run on main is green, read with the job's token."""
    green = FakeGet(merge_yml=[_run("merge.yml", sha=commit)])
    monkeypatch.setattr(release_tag, "github_get", lambda token: green)
    monkeypatch.setenv("RUNS_TOKEN", "the-jobs-token")
    _green_breadth(monkeypatch)
    _green_verdict(monkeypatch)


def test_main_refuses_to_create_without_the_controllers_token(
    planted: dict[str, object], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    _green_runs(monkeypatch, str(planted["readme"]))
    argv = ["--tag", "v1.2.3", "--commit", str(planted["readme"]), "--repo", str(planted["repo"])]
    argv += ["--repository", "owner/project"]
    assert release_tag.main(argv) == 0
    assert release_tag.main([*argv, "--create"]) == 1
    assert "no GH_TOKEN" in capsys.readouterr().out
    planted_tag = [
        "--tag",
        "v1.2",
        "--commit",
        str(planted["readme"]),
        "--repo",
        str(planted["repo"]),
    ]
    assert release_tag.main([*planted_tag, "--repository", "owner/project"]) == 1


def test_a_rehearsal_is_checked_like_the_release_and_named_apart(
    planted: dict[str, object],
) -> None:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    readme = str(planted["readme"])
    release_tag.check(repo, "v1.2.3", readme, rehearsal=True)
    # The tag is still the release's: the parser and main hold it the same way.
    with pytest.raises(trust.Refused, match="planted parser"):
        release_tag.check(repo, "1.2.3", readme, rehearsal=True)
    with pytest.raises(trust.Refused, match="is not on origin/main"):
        release_tag.check(repo, "v1.2.3", str(planted["side"]), rehearsal=True)
    # Its own name is the one that must not exist; the release tag's does not stop it, and
    # neither does another commit's rehearsal of the same tag.
    _git(repo, "tag", "v1.2.3", str(planted["first"]))
    release_tag.check(repo, "v1.2.3", readme, rehearsal=True)
    _git(repo, "tag", f"rehearsal-v1.2.4-{str(planted['first'])[:7]}", str(planted["first"]))
    release_tag.check(repo, "v1.2.4", readme, rehearsal=True)
    _git(repo, "tag", f"rehearsal-v1.2.4-{readme[:7]}", readme)
    with pytest.raises(trust.Refused, match=f"rehearsal-v1.2.4-{readme[:7]} exists already"):
        release_tag.check(repo, "v1.2.4", readme, rehearsal=True)


def test_a_rehearsal_creates_the_rehearsal_name_and_never_the_release_tag(
    planted: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    readme = str(planted["readme"])
    name = f"rehearsal-v1.2.3-{readme[:7]}"
    post = FakePost((201, {"sha": TAG_OBJECT}), (201, {"ref": f"refs/tags/{name}"}))
    monkeypatch.setattr(release_tag, "github_post", lambda token: post)
    monkeypatch.setenv("GH_TOKEN", "an-app-token")
    _green_runs(monkeypatch, readme)
    # A rehearsal is what starts breadth on its commit, so it reads none.
    monkeypatch.setattr(release_tag, "breadth_green", _never)
    argv = ["--tag", "v1.2.3", "--commit", readme, "--repo", str(planted["repo"])]
    assert (
        release_tag.main([*argv, "--repository", "owner/project", "--create", "--rehearsal"]) == 0
    )
    assert [body.get("tag") or body.get("ref") for _, body in post.calls] == [
        name,
        f"refs/tags/{name}",
    ]
    assert release_tag.tag_name("v1.2.3", commit=readme) == "v1.2.3"
    assert release_tag.tag_name("v1.2.3", rehearsal=True, commit=readme) == name


def _never(*args: object, **kwargs: object) -> str:
    raise AssertionError("a rehearsal reads no breadth")


# ── the commit's own push run on main must be green (#3911) ───────────────────────────────────

REPOSITORY = "owner/project"


def _run(
    workflow: str,
    *,
    sha: str = COMMIT,
    status: str = "completed",
    conclusion: str | None = "success",
    number: int = 7,
    event: str = "push",
    branch: str = "main",
    repository: str = REPOSITORY,
) -> dict[str, object]:
    return {
        "id": 1000 + number,
        "run_number": number,
        "path": release_tag.WORKFLOW_DIR + workflow,
        "head_sha": sha,
        "event": event,
        "head_branch": branch,
        "head_repository": {"full_name": repository},
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://github.com/{REPOSITORY}/actions/runs/{1000 + number}",
    }


class FakeGet:
    """The API's runs of each workflow, by its file name; every path asked is kept."""

    def __init__(self, **runs: list[dict[str, object]]) -> None:
        self.runs = {name.replace("_", "."): listed for name, listed in runs.items()}
        self.paths: list[str] = []

    def __call__(self, path: str) -> object:
        self.paths.append(path)
        workflow = path.split("/actions/workflows/", 1)[1].split("/", 1)[0]
        return {"workflow_runs": self.runs.get(workflow, [])}


def _gate_refusal(get: FakeGet) -> str:
    with pytest.raises(trust.Refused) as refused:
        release_tag.main_push_green(REPOSITORY, COMMIT, get)
    return str(refused.value)


def test_a_commit_whose_own_main_push_run_is_green_may_be_tagged() -> None:
    get = FakeGet(merge_yml=[_run("merge.yml")])
    assert release_tag.main_push_green(REPOSITORY, COMMIT, get).endswith("/runs/1007")
    # merge.yml alone is asked, for this commit's push runs on main.
    assert [p.split("/actions/workflows/")[1].split("/")[0] for p in get.paths] == ["merge.yml"]
    for path in get.paths:
        assert path.startswith(f"/repos/{REPOSITORY}/actions/workflows/")
        assert f"head_sha={COMMIT}" in path and "event=push" in path and "branch=main" in path


def test_a_green_push_run_of_another_workflow_proves_nothing() -> None:
    """merge.yml's push run is the commit's. A commit from before #3915's flip has only the
    deleted ci.yml's, which is never read, so it cannot be tagged; and pr.yml has no push run."""
    for other in ("ci.yml", "pr.yml"):
        get = FakeGet(**{other.replace(".", "_"): [_run(other)]})
        assert "has no push run on main in merge.yml" in _gate_refusal(get)
    red = FakeGet(merge_yml=[_run("merge.yml", conclusion="failure")], ci_yml=[_run("ci.yml")])
    assert "merge.yml" in _gate_refusal(red) and "concluded failure" in _gate_refusal(red)


@pytest.mark.parametrize(
    ("run", "says"),
    [
        # A suite shard a newer push replaced reads cancelled, which reds the run's verdict.
        (_run("merge.yml", conclusion="failure"), "concluded failure, not success"),
        (_run("merge.yml", conclusion="cancelled"), "concluded cancelled, not success"),
        (_run("merge.yml", conclusion="timed_out"), "concluded timed_out, not success"),
        (_run("merge.yml", status="in_progress", conclusion=None), "is in_progress"),
        (_run("merge.yml", status="queued", conclusion=None), "is queued"),
    ],
)
def test_a_run_that_is_not_green_is_refused_naming_it(run: dict[str, object], says: str) -> None:
    reason = _gate_refusal(FakeGet(merge_yml=[run]))
    assert says in reason and str(run["html_url"]) in reason, reason


def test_the_newest_run_of_the_commit_is_the_one_read() -> None:
    get = FakeGet(
        merge_yml=[_run("merge.yml", number=7), _run("merge.yml", number=9, conclusion="failure")]
    )
    assert "/runs/1009" in _gate_refusal(get)
    get = FakeGet(
        merge_yml=[_run("merge.yml", number=9), _run("merge.yml", number=7, conclusion="failure")]
    )
    assert release_tag.main_push_green(REPOSITORY, COMMIT, get).endswith("/runs/1009")


@pytest.mark.parametrize(
    "other",
    [
        _run("merge.yml", sha="c" * 40),
        _run("merge.yml", event="pull_request"),
        _run("merge.yml", event="workflow_dispatch"),
        _run("merge.yml", branch="side"),
        _run("merge.yml", repository="someone/fork"),
        _run("pr.yml"),
    ],
)
def test_a_run_that_is_not_this_commits_push_to_main_proves_nothing(
    other: dict[str, object],
) -> None:
    assert "has no push run on main" in _gate_refusal(FakeGet(merge_yml=[other]))


def test_a_commit_with_no_push_run_on_main_is_refused() -> None:
    reason = _gate_refusal(FakeGet())
    assert "has no push run on main in merge.yml," in reason


def test_an_answer_the_gate_cannot_read_is_refused_not_passed() -> None:
    def broken(path: str) -> object:
        return {"message": "Bad credentials"}

    assert "cannot read" in _gate_refusal(broken)  # type: ignore[arg-type]

    def failing(path: str) -> object:
        raise OSError("connection reset")

    assert "cannot read" in _gate_refusal(failing)  # type: ignore[arg-type]


def test_main_reads_the_gate_before_it_creates_and_a_red_run_creates_nothing(
    planted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit = str(planted["readme"])
    post = FakePost((201, {"sha": TAG_OBJECT}), (201, {"ref": "refs/tags/v1.2.3"}))
    monkeypatch.setattr(release_tag, "github_post", lambda token: post)
    _green_breadth(monkeypatch)
    _green_verdict(monkeypatch)
    red = FakeGet(merge_yml=[_run("merge.yml", sha=commit, conclusion="failure")])
    tokens: list[str] = []
    monkeypatch.setattr(release_tag, "github_get", lambda token: tokens.append(token) or red)
    monkeypatch.setenv("GH_TOKEN", "an-app-token")
    monkeypatch.setenv("RUNS_TOKEN", "the-jobs-token")
    argv = ["--tag", "v1.2.3", "--commit", commit, "--repo", str(planted["repo"])]
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create"]) == 1
    assert "concluded failure" in capsys.readouterr().out
    assert post.calls == [] and tokens == ["the-jobs-token"]
    green = FakeGet(merge_yml=[_run("merge.yml", sha=commit)])
    monkeypatch.setattr(release_tag, "github_get", lambda token: green)
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create"]) == 0
    out = capsys.readouterr().out
    assert (
        "its push run on main is green: https://github.com/owner/project/actions/runs/1007" in out
    )
    assert [path for path, _ in post.calls] == [
        f"/repos/{REPOSITORY}/git/tags",
        f"/repos/{REPOSITORY}/git/refs",
    ]


def test_main_refuses_without_the_token_that_reads_the_runs(
    planted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("RUNS_TOKEN", raising=False)
    argv = ["--tag", "v1.2.3", "--commit", str(planted["readme"]), "--repo", str(planted["repo"])]
    assert release_tag.main([*argv, "--repository", REPOSITORY]) == 1
    assert "no RUNS_TOKEN" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        release_tag.main(argv)  # the repository is required: there is no tag without the gate


# ── no tag while a release runs (#3911) ───────────────────────────────────────────────────────


def _release(status: str, *, tag: str = "v1.2.2", number: int = 41) -> dict[str, object]:
    """A release.yml run of *tag* in *status*: a tag's push, as the API lists it."""
    return _run("release.yml", status=status, conclusion=None, number=number, branch=tag)


@pytest.mark.parametrize("status", release_tag.UNFINISHED)
def test_a_release_that_has_not_finished_refuses_a_new_tag_naming_it(status: str) -> None:
    get = FakeGet(release_yml=[_release(status)])
    with pytest.raises(trust.Refused) as refused:
        release_tag.no_release_running(REPOSITORY, get)
    said = str(refused.value)
    assert "v1.2.2" in said and status in said and said.count("/actions/runs/1041") == 1, said


def test_finished_releases_and_other_workflows_runs_refuse_nothing() -> None:
    finished = {**_release("completed"), "conclusion": "success"}
    elsewhere = _run("ci.yml", status="in_progress", conclusion=None)
    get = FakeGet(release_yml=[finished, elsewhere], ci_yml=[elsewhere])
    release_tag.no_release_running(REPOSITORY, get)
    asked = [p for p in get.paths if f"/actions/workflows/{release_tag.RELEASE_WORKFLOW}/" in p]
    assert sorted(p.split("status=")[1].split("&")[0] for p in asked) == sorted(
        release_tag.UNFINISHED
    ), "every state a run has before it finishes is asked about"
    assert all(p.startswith(f"/repos/{REPOSITORY}/") for p in get.paths)


def test_releases_the_gate_cannot_read_refuse_the_tag_rather_than_pass_it() -> None:
    def failing(path: str) -> object:
        raise OSError("connection reset")

    with pytest.raises(trust.Refused, match="cannot read release.yml"):
        release_tag.no_release_running(REPOSITORY, failing)
    with pytest.raises(trust.Refused, match="cannot read release.yml"):
        release_tag.no_release_running(REPOSITORY, lambda path: {"message": "Bad credentials"})


def test_main_creates_no_tag_while_a_release_runs(
    planted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The plant: a release in progress, and a commit that may otherwise be tagged."""
    commit = str(planted["readme"])
    post = FakePost((201, {"sha": TAG_OBJECT}), (201, {"ref": "refs/tags/v1.2.3"}))
    monkeypatch.setattr(release_tag, "github_post", lambda token: post)
    running = FakeGet(
        merge_yml=[_run("merge.yml", sha=commit)], release_yml=[_release("in_progress")]
    )
    monkeypatch.setattr(release_tag, "github_get", lambda token: running)
    _green_breadth(monkeypatch)
    _green_verdict(monkeypatch)
    monkeypatch.setenv("GH_TOKEN", "an-app-token")
    monkeypatch.setenv("RUNS_TOKEN", "the-jobs-token")
    argv = ["--tag", "v1.2.3", "--commit", commit, "--repo", str(planted["repo"])]
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create"]) == 1
    out = capsys.readouterr().out
    assert "release.yml's run for v1.2.2" in out and "in_progress" in out, out
    assert post.calls == [], "no tag is made while a release runs"
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create", "--rehearsal"]) == 1
    assert post.calls == [], "a rehearsal is held to it as the release is"


# ── the commit's breadth must be green (#3911, #4712) ────────────────────────────────────────
#
# A rehearsal's tag push starts breadth.yml on the commit, off main, where nothing is reused. The
# real tag's gate reads breadth's runs of the commit: the newest must be a rehearsal tag's push,
# completed green, with a digest-verified record of every attempt, every leg run and green; an
# earlier red run of the commit refuses unless the owner's record names it. It never waits.

BREADTH_TAG = "rehearsal-v1.2.3-aaaaaaa"
#: A gating shard: a red one refuses whatever owns it.
GATING = "ubuntu-24.04-arm-3.13/3"


def _record(run_id: int, tree: str, *, attempt: int = 1, **legs: dict[str, object]) -> dict:
    entries: dict[str, object] = {
        key: breadth_evidence.executed({"tree": tree}, breadth_evidence.GREEN, "now", attempt)
        for key in sorted(breadth_evidence.expected_keys())
    }
    entries.update(legs)
    return {"version": 1, "run_id": run_id, "attempt": attempt, "tree": tree, "legs": entries}


def _red(key: str, attempt: int = 1, **marks: object) -> dict[str, object]:
    """Shard *key*'s entry, red on *attempt*."""
    return {"inputs": {}, "result": breadth_evidence.RED, "attempt": attempt, **marks}


class BreadthApi:
    """breadth.yml's runs of the commit, each run's artifacts, and each artifact's zip."""

    def __init__(self, planted: dict[str, object]) -> None:
        repo = planted["repo"]
        assert isinstance(repo, Path)
        self.commit = str(planted["readme"])
        self.tree = _git(repo, "rev-parse", f"{self.commit}^{{tree}}")
        self.runs: list[dict[str, object]] = []
        self.artifacts: dict[int, list[dict[str, object]]] = {}
        self.zips: dict[int, bytes] = {}
        self.issues: list[dict[str, object]] = []
        self.history: list[dict[str, object]] = []
        self.answers: dict[str, object] = {}
        self.fail = ""
        self.paths: list[str] = []

    def issue(
        self,
        leg: str,
        number: int,
        *,
        login: str = "github-actions[bot]",
        kind: str = "Bot",
        association: str = "NONE",
        title: str = "",
        state: str = "open",
        pull: bool = False,
    ) -> "BreadthApi":
        """An issue, open unless *state* says otherwise, as breadth's report files one for a red
        leg (or a pull request, with *pull*)."""
        self.issues.append(
            {
                "number": number,
                "title": title or breadth_evidence.issue_title(leg),
                "state": state,
                "user": {"login": login, "type": kind},
                "author_association": association,
                "html_url": f"https://github.com/{REPOSITORY}/issues/{number}",
                **({"pull_request": {"url": f"/pulls/{number}"}} if pull else {}),
            }
        )
        return self

    def others(self, count: int) -> "BreadthApi":
        """*count* open issues of other titles, by someone else, listed before the next one."""
        for n in range(count):
            self.issue("unused", 100_000 + n, login="someone", kind="User", title=f"other {n}")
        return self

    def run(
        self,
        run_id: int,
        *records: dict,
        status: str = "completed",
        conclusion: str | None = "success",
        event: str = "push",
        branch: str = BREADTH_TAG,
        attempt: int = 1,
        bytes_of: bytes | None = None,
        **overrides: object,
    ) -> "BreadthApi":
        self.runs.append(
            {
                "id": run_id,
                "run_number": run_id,
                "run_attempt": attempt,
                "path": release_tag.WORKFLOW_DIR + "breadth.yml",
                "head_sha": self.commit,
                "event": event,
                "head_branch": branch,
                "head_repository": {"full_name": REPOSITORY},
                "status": status,
                "conclusion": conclusion,
                "html_url": f"https://github.com/{REPOSITORY}/actions/runs/{run_id}",
                **overrides,
            }
        )
        listed = self.artifacts.setdefault(run_id, [])
        for record in records:
            data = breadth_evidence.canonical(record)
            artifact = run_id * 100 + len(listed)
            listed.append(
                {
                    "id": artifact,
                    "name": breadth_evidence.artifact_name(breadth_evidence.digest(data)),
                    "expired": False,
                }
            )
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("record.json", bytes_of if bytes_of is not None else data)
            self.zips[artifact] = buffer.getvalue()
        listed.append(
            {"id": run_id * 100 + 99, "name": "breadth-entry-coverage__1", "expired": False}
        )
        return self

    def earlier(self, run_id: int, *records: dict, **overrides: object) -> "BreadthApi":
        """An earlier breadth run of another commit or branch: main's nightly, by default."""
        overrides = {"branch": "main", "event": "schedule", **overrides}
        self.run(run_id, *records, **overrides)  # type: ignore[arg-type]
        self.history.append(self.runs.pop())
        return self

    def __call__(self, path: str) -> object:
        self.paths.append(path)
        if self.fail and self.fail in path:
            raise OSError("HTTP Error 502: Bad Gateway")
        if path in self.answers:
            return self.answers[path]
        if path == (
            f"/repos/{REPOSITORY}/actions/workflows/breadth.yml/runs?status=completed&per_page=100"
        ):
            done = [r for r in [*self.runs, *self.history] if r["status"] == "completed"]
            return {"total_count": len(done), "workflow_runs": done}
        if path == (
            f"/repos/{REPOSITORY}/actions/workflows/breadth.yml/runs"
            f"?head_sha={self.commit}&per_page=100"
        ):
            return {"total_count": len(self.runs), "workflow_runs": self.runs}
        for run_id, listed in self.artifacts.items():
            if path == f"/repos/{REPOSITORY}/actions/runs/{run_id}/artifacts?per_page=100&page=1":
                return {"total_count": len(listed), "artifacts": listed}
        listing = f"/repos/{REPOSITORY}/issues?state=open&per_page=100&page="
        if path.startswith(listing):
            # Pages of 100, pull requests among them, as the REST listing serves them. It
            # serves every item planted, whatever its state: the gate reads each one's itself.
            page = int(path[len(listing) :])
            return self.issues[(page - 1) * 100 : page * 100]
        if path.startswith("/search/issues?"):
            # The issue search finds no match for the titles these tests use, as it found none
            # for a test id's ``::``: a gate that asked it would read every owner as missing.
            return {"total_count": 0, "incomplete_results": False, "items": []}
        raise OSError(f"HTTP Error 404: Not Found ({path})")

    def download(self, path: str) -> bytes:
        self.paths.append(path)
        if self.fail and self.fail in path:
            raise OSError("HTTP Error 502: Bad Gateway")
        for artifact, data in self.zips.items():
            if path == f"/repos/{REPOSITORY}/actions/artifacts/{artifact}/zip":
                return data
        raise OSError(f"HTTP Error 404: Not Found ({path})")


def _breadth(planted: dict[str, object], api: BreadthApi) -> str:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    return release_tag.breadth_green(REPOSITORY, api.commit, api, api.download, repo=repo)


def _breadth_refusal(planted: dict[str, object], api: BreadthApi) -> str:
    with pytest.raises(trust.Refused) as refused:
        _breadth(planted, api)
    return str(refused.value)


def _excuse(planted: dict[str, object], *entries: dict[str, object]) -> None:
    """The owner's record, planted in the checkout the gate reads (main's)."""
    repo = planted["repo"]
    assert isinstance(repo, Path)
    path = repo / release_tag.BREADTH_EXCEPTIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"about": "planted", "exceptions": list(entries)}), encoding="utf-8")


def test_a_commit_whose_rehearsal_breadth_is_green_may_be_tagged(
    planted: dict[str, object],
) -> None:
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree))
    assert _breadth(planted, api).endswith("/actions/runs/70")
    assert any(p.endswith("/zip") for p in api.paths), "the record is read, never a summary"


def test_a_commit_with_no_breadth_run_off_main_is_refused_saying_how_to_start_one(
    planted: dict[str, object],
) -> None:
    api = BreadthApi(planted)
    said = _breadth_refusal(planted, api)
    assert "no breadth run" in said and "rehearsal" in said, said
    for overrides in (
        {"head_branch": "main"},  # main's nightly reuses: a release never rests on it
        {"head_sha": "c" * 40},
        {"head_repository": {"full_name": "someone/fork"}},
        {"path": release_tag.WORKFLOW_DIR + "ci.yml"},
    ):
        other = BreadthApi(planted)
        other.run(70, _record(70, other.tree), **overrides)
        assert "no breadth run" in _breadth_refusal(planted, other), overrides


@pytest.mark.parametrize("status", ["in_progress", "queued", "waiting"])
def test_the_gate_never_waits_on_a_run_that_has_not_finished(
    planted: dict[str, object], status: str
) -> None:
    api = BreadthApi(planted)
    api.run(70, status=status, conclusion=None)
    said = _breadth_refusal(planted, api)
    assert status in said and "/actions/runs/70" in said, said
    earlier = BreadthApi(planted)
    earlier.run(69, status=status, conclusion=None).run(70, _record(70, earlier.tree))
    assert "/actions/runs/69" in _breadth_refusal(planted, earlier)


def test_the_newest_run_must_be_a_rehearsal_tags_push(planted: dict[str, object]) -> None:
    for event, branch in (
        ("schedule", BREADTH_TAG),
        ("push", "release/v1.2"),
        ("workflow_dispatch", "side"),
    ):
        api = BreadthApi(planted)
        api.run(70, _record(70, api.tree), event=event, branch=branch)
        said = _breadth_refusal(planted, api)
        assert "not a rehearsal tag's push" in said, said


@pytest.mark.parametrize(
    "conclusion", ["cancelled", "timed_out", "skipped", "action_required", "startup_failure"]
)
def test_a_newest_run_that_measured_nothing_is_refused(
    planted: dict[str, object], conclusion: str
) -> None:
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree), conclusion=conclusion)
    assert conclusion in _breadth_refusal(planted, api)


def test_a_failed_run_is_judged_by_its_records(planted: dict[str, object]) -> None:
    """A red leg's job fails its run, so a run whose only reds are advisory concludes failure:
    its records say which legs were red, and a gating red refuses."""
    advisory = BreadthApi(planted)
    advisory.run(
        70,
        _record(70, advisory.tree, **{"shard-union-canary/1": _red("shard-union-canary/1")}),
        conclusion="failure",
    )
    advisory.issue("shard-union-canary", 4769)
    assert "#4769" in _breadth(planted, advisory)
    gating = BreadthApi(planted)
    key = "ubuntu-24.04-3.13/2"
    gating.run(70, _record(70, gating.tree, **{key: _red(key)}), conclusion="failure")
    assert key in _breadth_refusal(planted, gating)


def test_a_record_with_a_red_or_carried_leg_does_not_satisfy_a_release(
    planted: dict[str, object],
) -> None:
    api = BreadthApi(planted)
    key = sorted(breadth_evidence.expected_keys())[0]
    red = {"inputs": {}, "result": breadth_evidence.RED, "attempt": 1}
    api.run(70, _record(70, api.tree, **{key: red}))
    assert "does not satisfy a release" in _breadth_refusal(planted, api)
    carried = BreadthApi(planted)
    reused = {"inputs": {}, "result": "success", "reused_from": {"run_id": 1, "digest": "d"}}
    carried.run(70, _record(70, carried.tree, **{key: reused}))
    assert "does not satisfy a release" in _breadth_refusal(planted, carried)


def test_a_rerun_missing_an_earlier_attempts_record_is_refused(
    planted: dict[str, object],
) -> None:
    """Attempt 1 measured something nobody can read: a green attempt 2 does not stand in."""
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, attempt=2), attempt=2)
    assert "does not satisfy a release" in _breadth_refusal(planted, api)
    both = BreadthApi(planted)
    both.run(70, _record(70, both.tree), _record(70, both.tree, attempt=2), attempt=2)
    assert _breadth(planted, both).endswith("/runs/70")


def test_a_record_that_does_not_hash_to_its_name_or_names_another_tree_is_refused(
    planted: dict[str, object],
) -> None:
    api = BreadthApi(planted)
    record = _record(70, api.tree)
    api.run(70, record, bytes_of=breadth_evidence.canonical({**record, "attempt": 1, "x": 1}))
    assert "does not hash" in _breadth_refusal(planted, api)
    other = BreadthApi(planted)
    other.run(70, _record(70, "d" * 40))
    said = _breadth_refusal(planted, other)
    assert "d" * 40 in said and other.tree in said, said
    elsewhere = BreadthApi(planted)
    elsewhere.run(70, _record(71, elsewhere.tree))
    assert "run 71" in _breadth_refusal(planted, elsewhere)
    none = BreadthApi(planted)
    none.run(70)
    assert "holds no breadth record" in _breadth_refusal(planted, none)


def test_an_earlier_red_run_of_the_commit_refuses_unless_the_owner_recorded_why(
    planted: dict[str, object],
) -> None:
    def api() -> BreadthApi:
        made = BreadthApi(planted)
        made.run(69, _record(69, made.tree, **{GATING: _red(GATING)}), event="workflow_dispatch")
        return made.run(70, _record(70, made.tree))

    said = _breadth_refusal(planted, api())
    assert "/actions/runs/69" in said and release_tag.BREADTH_EXCEPTIONS in said, said
    commit = str(planted["readme"])
    # The owner's record must name that run and that commit.
    _excuse(planted, {"run_id": 68, "commit": commit, "why": "another run"})
    assert "/actions/runs/69" in _breadth_refusal(planted, api())
    _excuse(planted, {"run_id": 69, "commit": "c" * 40, "why": "another commit"})
    assert "/actions/runs/69" in _breadth_refusal(planted, api())
    _excuse(planted, {"run_id": 69, "commit": commit, "why": "the runner image broke the leg"})
    assert _breadth(planted, api()).endswith("/actions/runs/70")


def test_an_owners_record_cannot_excuse_the_newest_run(planted: dict[str, object]) -> None:
    commit = str(planted["readme"])
    _excuse(planted, {"run_id": 70, "commit": commit, "why": "no"})
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{GATING: _red(GATING)}))
    assert GATING in _breadth_refusal(planted, api)


@pytest.mark.parametrize(
    "data, says",
    [
        ([], "not an object"),
        ({"exceptions": []}, "about"),
        ({"about": "x", "exceptions": [], "extra": 1}, "extra"),
        ({"about": "x", "exceptions": {}}, "not a list"),
        ({"about": "x", "exceptions": [{"run_id": 1, "commit": "a" * 40}]}, "why"),
        (
            {"about": "x", "exceptions": [{"run_id": True, "commit": "a" * 40, "why": "x"}]},
            "run_id",
        ),
        ({"about": "x", "exceptions": [{"run_id": 0, "commit": "a" * 40, "why": "x"}]}, "run_id"),
        ({"about": "x", "exceptions": [{"run_id": 1, "commit": "a" * 39, "why": "x"}]}, "commit"),
        ({"about": "x", "exceptions": [{"run_id": 1, "commit": "a" * 40, "why": " "}]}, "why"),
        (
            {
                "about": "x",
                "exceptions": [
                    {"run_id": 1, "commit": "a" * 40, "why": "x"},
                    {"run_id": 1, "commit": "a" * 40, "why": "y"},
                ],
            },
            "twice",
        ),
    ],
)
def test_the_owners_record_holds_its_shape(data: object, says: str) -> None:
    problems = release_tag.exception_problems(data)
    assert any(says in p for p in problems), problems
    assert (
        release_tag.exception_problems(
            {"about": "x", "exceptions": [{"run_id": 1, "commit": "a" * 40, "why": "x"}]}
        )
        == []
    )


def test_a_malformed_owners_record_refuses_rather_than_excuses(
    planted: dict[str, object],
) -> None:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    path = repo / release_tag.BREADTH_EXCEPTIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    api = BreadthApi(planted)
    api.run(69, _record(69, api.tree, **{GATING: _red(GATING)})).run(70, _record(70, api.tree))
    assert release_tag.BREADTH_EXCEPTIONS in _breadth_refusal(planted, api)


@pytest.mark.parametrize("part", ["/workflows/breadth.yml/runs", "/artifacts?", "/zip"])
def test_an_answer_the_breadth_gate_cannot_read_is_refused_not_passed(
    planted: dict[str, object], part: str
) -> None:
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree))
    api.fail = part
    assert "cannot read" in _breadth_refusal(planted, api)


def test_main_reads_breadth_before_it_creates_a_release_tag_and_a_rehearsal_reads_none(
    planted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The plant: a commit whose push run is green and which no breadth run has measured."""
    commit = str(planted["readme"])
    post = FakePost(
        (201, {"sha": TAG_OBJECT}),
        (201, {"ref": "refs/tags/x"}),
        (201, {"sha": TAG_OBJECT}),
        (201, {"ref": "refs/tags/v1.2.3"}),
    )
    monkeypatch.setattr(release_tag, "github_post", lambda token: post)
    runs = FakeGet(merge_yml=[_run("merge.yml", sha=commit)])
    breadth = BreadthApi(planted)

    def answers(path: str) -> object:
        return breadth(path) if "breadth.yml" in path or "/artifacts" in path else runs(path)

    monkeypatch.setattr(release_tag, "github_get", lambda token: answers)
    monkeypatch.setattr(release_tag, "github_download", lambda token: breadth.download)
    _green_verdict(monkeypatch)
    monkeypatch.setenv("GH_TOKEN", "an-app-token")
    monkeypatch.setenv("RUNS_TOKEN", "the-jobs-token")
    argv = ["--tag", "v1.2.3", "--commit", commit, "--repo", str(planted["repo"])]
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create"]) == 1
    assert "no breadth run" in capsys.readouterr().out
    assert post.calls == []
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create", "--rehearsal"]) == 0
    assert post.calls[0][1]["tag"] == f"rehearsal-v1.2.3-{commit[:7]}"
    breadth.run(70, _record(70, breadth.tree), branch=f"rehearsal-v1.2.3-{commit[:7]}")
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create"]) == 0
    out = capsys.readouterr().out
    assert "its breadth is green: https://github.com/owner/project/actions/runs/70" in out, out
    assert post.calls[2][1]["tag"] == "v1.2.3"


# ── advisory legs are owned, not gating; a dispatch re-measures an excused red (#3911) ────────
#
# The gating legs (each OS, Python and architecture, and random-order) must be green. The
# advisory ones (the next-Ubuntu canary and what reads it, and coverage) measure: they must have
# run, and each red one must have an open issue named for it, filed by breadth's report or by a
# maintainer, which the gate lists. A dispatch on a rehearsal tag may decide, as a re-measure,
# only when an earlier run of the commit was red and the owner's record names that run.


def test_the_advisory_legs_are_breadths_own() -> None:
    """Each advisory leg is one breadth runs, or one it retired, which it no longer runs."""
    assert release_tag.ADVISORY_LEGS - release_tag.RETIRED_LEGS <= set(breadth_evidence.SHARDS)
    assert release_tag.RETIRED_LEGS.isdisjoint(breadth_evidence.SHARDS)
    assert {"canary", "planned-ids-canary", "shard-union-canary"} <= release_tag.ADVISORY_LEGS
    assert "coverage" in release_tag.RETIRED_LEGS
    for gating in ("ubuntu-24.04-3.13", "macos-26-3.12", "ubuntu-24.04-arm-3.13", "random-order"):
        assert gating not in release_tag.ADVISORY_LEGS


def test_a_record_from_before_the_coverage_leg_retired_reads_its_red_as_advisory(
    planted: dict[str, object],
) -> None:
    """A record breadth wrote while it ran the coverage leg (#5846) holds its shards: one red is
    owned by its open issue, as it was, and refuses nothing."""
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{"coverage/5": _red("coverage/5")}))
    api.issue("coverage", 4769)
    said = _breadth(planted, api)
    assert "/actions/runs/70" in said and "#4769" in said, said


def test_an_advisory_red_with_its_open_issue_passes_and_is_listed(
    planted: dict[str, object],
) -> None:
    api = BreadthApi(planted)
    api.run(
        70,
        _record(70, api.tree, **{"canary/1": _red("canary/1"), "shard-union-canary/1": _red("c")}),
    )
    api.issue("canary", 4768).issue("shard-union-canary", 4769)
    said = _breadth(planted, api)
    assert "/actions/runs/70" in said and "#4768" in said and "#4769" in said, said


def test_an_advisory_red_with_no_open_issue_refuses_naming_the_title(
    planted: dict[str, object],
) -> None:
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{"canary/1": _red("canary/1")}))
    api.issue("shard-union-canary", 4769)
    said = _breadth_refusal(planted, api)
    assert "breadth: canary is red" in said, said


def test_an_issue_an_outsider_opened_owns_nothing(planted: dict[str, object]) -> None:
    """On a public repository anyone may open an issue under that title."""
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{"canary/1": _red("canary/1")}))
    api.issue("canary", 9001, login="someone", kind="User", association="NONE")
    api.issue("canary", 9002, title="breadth: canary is red again")
    assert "breadth: canary is red" in _breadth_refusal(planted, api)
    owned = BreadthApi(planted)
    owned.run(70, _record(70, owned.tree, **{"canary/1": _red("canary/1")}))
    owned.issue("canary", 9003, login="the-owner", kind="User", association="OWNER")
    assert "#9003" in _breadth(planted, owned)


@pytest.mark.parametrize(
    "what",
    [
        {"pull": True},
        {"state": "closed"},
        {"login": "someone", "kind": "User", "association": "CONTRIBUTOR"},
    ],
    ids=["a pull request", "a closed issue", "a contributor's issue"],
)
def test_only_an_open_issue_a_maintainer_or_the_bot_filed_owns_a_red(
    planted: dict[str, object], what: dict[str, object]
) -> None:
    # closest: test_an_issue_an_outsider_opened_owns_nothing; not extended: it plants its issues together, these each alone  # noqa: E501
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{"canary/1": _red("canary/1")}))
    api.issue("canary", 9004, **what)  # type: ignore[arg-type]
    said = _breadth_refusal(planted, api)
    assert "no open issue titled 'breadth: canary is red' to own it" in said, said


def test_an_advisory_leg_that_did_not_run_refuses(planted: dict[str, object]) -> None:
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{"canary/2": _red("canary/2", missing=True)}))
    api.issue("canary", 4768)
    assert "did not run" in _breadth_refusal(planted, api)


def test_a_gating_red_refuses_whatever_issue_it_has(planted: dict[str, object]) -> None:
    for key in ("ubuntu-24.04-arm-3.13/3", "random-order/4", "macos-26-3.12/2", "security/1"):
        api = BreadthApi(planted)
        api.run(70, _record(70, api.tree, **{key: _red(key)}))
        api.issue(breadth_evidence.leg_of(key), 4771)
        said = _breadth_refusal(planted, api)
        assert key in said, said


def test_an_earlier_attempts_red_counts_as_its_leg_does(planted: dict[str, object]) -> None:
    advisory = BreadthApi(planted)
    first = _record(70, advisory.tree, **{"shard-union-canary/1": _red("shard-union-canary/1")})
    advisory.run(70, first, _record(70, advisory.tree, attempt=2), attempt=2)
    advisory.issue("shard-union-canary", 4769)
    assert _breadth(planted, advisory).startswith(
        "https://github.com/owner/project/actions/runs/70"
    )
    gating = BreadthApi(planted)
    first = _record(70, gating.tree, **{"ubuntu-24.04-3.13/1": _red("ubuntu-24.04-3.13/1")})
    gating.run(70, first, _record(70, gating.tree, attempt=2), attempt=2)
    assert "ubuntu-24.04-3.13/1" in _breadth_refusal(planted, gating)


@pytest.mark.parametrize(
    ("page", "answer"),
    [(1, None), (2, None), (1, {"message": "Not Found"})],
    ids=["page 1 unreadable", "page 2 unreadable", "page 1 not a list"],
)
def test_an_issue_page_the_gate_cannot_read_refuses(
    planted: dict[str, object], page: int, answer: object
) -> None:
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{"canary/1": _red("canary/1")}))
    api.others(100)
    api.issue("canary", 4768)
    path = f"/repos/{REPOSITORY}/issues?state=open&per_page=100&page={page}"
    if answer is None:
        api.fail = path
    else:
        api.answers[path] = answer
    said = _breadth_refusal(planted, api)
    assert f"cannot read the open issues of {REPOSITORY} (page {page})" in said, said


def test_an_issue_on_a_later_page_owns_its_red(planted: dict[str, object]) -> None:
    # closest: test_an_advisory_red_with_its_open_issue_passes_and_is_listed; not extended: its issues fill no page  # noqa: E501
    api = BreadthApi(planted)
    api.run(70, _record(70, api.tree, **{"canary/1": _red("canary/1")}))
    api.others(100)
    api.issue("canary", 4768)
    assert "#4768" in _breadth(planted, api)
    assert f"/repos/{REPOSITORY}/issues?state=open&per_page=100&page=2" in api.paths


def test_issues_past_the_pages_the_gate_reads_refuse(planted: dict[str, object]) -> None:
    """A lookup that stops at a full page cannot say that no issue owns the red."""
    # closest: test_an_issue_on_a_later_page_owns_its_red; not extended: it reads to a short page
    pages = release_tag.ISSUE_PAGES

    def api(others: int, *, owned: bool) -> BreadthApi:
        made = BreadthApi(planted)
        made.run(70, _record(70, made.tree, **{"canary/1": _red("canary/1")}))
        made.others(others)
        return made.issue("canary", 4768) if owned else made

    # Every page the gate reads is full, and the issue is on the page after them.
    said = _breadth_refusal(planted, api(100 * pages, owned=True))
    assert f"{100 * pages} or more issues and pull requests are open, so one may be unseen" in said
    # The issue is the last item of the last page the gate reads.
    assert "#4768" in _breadth(planted, api(100 * pages - 1, owned=True))
    # The last page the gate reads is short, so it has read them all, and none owns the red.
    said = _breadth_refusal(planted, api(100 * pages - 1, owned=False))
    assert "no open issue titled 'breadth: canary is red' to own it" in said, said


def test_a_dispatch_on_a_rehearsal_tag_re_measures_only_an_excused_red(
    planted: dict[str, object],
) -> None:
    commit = str(planted["readme"])

    def api(*, earlier: bool = True) -> BreadthApi:
        made = BreadthApi(planted)
        legs = {GATING: _red(GATING)} if earlier else {}
        made.run(69, _record(69, made.tree, **legs))
        return made.run(70, _record(70, made.tree), event="workflow_dispatch")

    # Not excused: the red refuses, as any earlier red does.
    assert "/actions/runs/69" in _breadth_refusal(planted, api())
    # Excused by the owner's record: the dispatch decides.
    _excuse(planted, {"run_id": 69, "commit": commit, "why": "the arm runner was lost"})
    assert _breadth(planted, api()).endswith("/actions/runs/70")
    # With no red before it there is nothing to re-measure, so a dispatch decides nothing.
    said = _breadth_refusal(planted, api(earlier=False))
    assert "re-measure" in said, said
    alone = BreadthApi(planted)
    alone.run(70, _record(70, alone.tree), event="workflow_dispatch")
    assert "re-measure" in _breadth_refusal(planted, alone)


# ── the merge controller's green verdict on the tagged tree (#3911) ──────────────────────────
#
# A squash lands a pull request's head tree on main as a new commit, and the controller judged
# that head, not the commit. So the gate finds the one pull request that landed the commit, reads
# the verdict on its head through merge_verdict.verify, and holds the receipt's tree to the
# commit's own tree, read from the checkout.

HEAD = "f" * 40
APP = 5444147
PR = 4321


def _pull(**overrides: object) -> dict[str, object]:
    pull: dict[str, object] = {
        "number": PR,
        "state": "closed",
        "merged_at": "2026-10-24T12:00:00Z",
        "merge_commit_sha": None,  # filled in with the commit
        "head": {"sha": HEAD},
        "base": {"ref": "main", "repo": {"full_name": REPOSITORY}},
    }
    pull.update(overrides)
    return pull


def _verdict_run(
    run_id: int,
    receipt: dict[str, object],
    *,
    app: int = APP,
    conclusion: str | None = "success",
    status: str = "completed",
    on: str = HEAD,
) -> dict[str, object]:
    return {
        "id": run_id,
        "name": merge_verdict.CHECK_NAME,
        "head_sha": on,
        "status": status,
        "conclusion": conclusion,
        "app": {"id": app, "slug": "personalclaw-ci-controller"},
        "output": {"title": "green", "summary": "", "text": merge_verdict.receipt_block(receipt)},
    }


class VerdictApi:
    """The answers merge_verdict reads, by path; a path it does not plant is a 404."""

    def __init__(
        self,
        planted: dict[str, object],
        *,
        pulls: list[dict[str, object]] | None = None,
        runs: list[dict[str, object]] | None = None,
        head_tree: str | None = None,
        required: list[dict[str, object]] | None = None,
        fail: str = "",
        queue_runs: list[dict[str, object]] | None = None,
        queued: bool = False,
        commit_runs: list[dict[str, object]] | None = None,
        first: dict[str, object] | None = None,
    ) -> None:
        repo = planted["repo"]
        assert isinstance(repo, Path)
        self.commit = str(planted["readme"])
        self.tree = _git(repo, "rev-parse", f"{self.commit}^{{tree}}")
        self.receipt: dict[str, object] = {
            "controller_revision": str(planted["first"]),
            "head_sha": HEAD,
            "tree_oid": self.tree,
            "external_revisions": {},
            "toolchain": {"python": "3.13.16", "uv": "0.13.1"},
            "evidence_digests": {"ci-record-lint": "sha256:" + "b" * 64},
        }
        listed = runs if runs is not None else [_verdict_run(90, self.receipt)]
        checks = [{"context": "merge-verdict", "integration_id": APP}]
        self.answers: dict[str, object] = {
            f"/repos/{REPOSITORY}/commits/{self.commit}/pulls?per_page=100": (
                pulls if pulls is not None else [_pull(merge_commit_sha=self.commit)]
            ),
            f"/repos/{REPOSITORY}/rules/branches/main?per_page=100": [
                {
                    "type": "required_status_checks",
                    "parameters": {
                        "required_status_checks": required if required is not None else checks
                    },
                }
            ],
            f"/repos/{REPOSITORY}/commits/{HEAD}": {
                "commit": {"tree": {"sha": head_tree or self.tree}}
            },
            f"/repos/{REPOSITORY}/commits/{HEAD}/check-runs?check_name=merge-verdict&filter=all"
            "&per_page=100&page=1": {"total_count": len(listed), "check_runs": listed},
            # main's merge queue: the commit's own merge_group runs of merge.yml, none by default.
            f"/repos/{REPOSITORY}/actions/workflows/merge.yml/runs?head_sha={self.commit}"
            "&event=merge_group&per_page=100": {
                "total_count": len(queue_runs or []),
                "workflow_runs": queue_runs or [],
            },
        }
        if queued:
            rules = self.answers[f"/repos/{REPOSITORY}/rules/branches/main?per_page=100"]
            assert isinstance(rules, list)
            rules.append({"type": "merge_queue", "parameters": {"merge_method": "SQUASH"}})
        # A queue commit's own verdict: the receipt names the queue commit and the tree it holds.
        self.queue_receipt: dict[str, object] = {**self.receipt, "head_sha": self.commit}
        if commit_runs is not None:
            self.answers[f"/repos/{REPOSITORY}/commits/{self.commit}"] = {
                "commit": {"tree": {"sha": self.tree}}
            }
            self.answers[
                f"/repos/{REPOSITORY}/commits/{self.commit}/check-runs?check_name=merge-verdict"
                "&filter=all&per_page=100&page=1"
            ] = {"total_count": len(commit_runs), "check_runs": commit_runs}
        self.fail = fail
        # What the first read of a path holding each part answers instead (an exception raises).
        self.first = dict(first or {})
        self.paths: list[str] = []

    def __call__(self, path: str) -> object:
        self.paths.append(path)
        if self.fail and self.fail in path:
            raise OSError("HTTP Error 502: Bad Gateway")
        for part in [part for part in self.first if part in path]:
            answer = self.first.pop(part)
            if isinstance(answer, BaseException):
                raise answer
            return answer
        if path not in self.answers:
            raise OSError(f"HTTP Error 404: Not Found ({path})")
        return self.answers[path]


def _verdict(planted: dict[str, object], api: VerdictApi) -> str:
    repo = planted["repo"]
    assert isinstance(repo, Path)
    return release_tag.controller_green(REPOSITORY, api.commit, api, repo=repo)


def _verdict_refusal(planted: dict[str, object], api: VerdictApi) -> str:
    with pytest.raises(trust.Refused) as refused:
        _verdict(planted, api)
    return str(refused.value)


def test_a_commit_whose_pull_requests_head_the_controller_judged_green_may_be_tagged(
    planted: dict[str, object],
) -> None:
    api = VerdictApi(planted)
    said = _verdict(planted, api)
    assert f"#{PR}" in said and HEAD in said and "check run 90" in said, said
    assert api.paths[0] == f"/repos/{REPOSITORY}/commits/{api.commit}/pulls?per_page=100"


def test_a_commit_no_pull_request_landed_is_refused(planted: dict[str, object]) -> None:
    commit = str(planted["readme"])
    for pulls in (
        [],
        # Open, or merged as another commit, or into another branch or repository: not this one.
        [_pull(merged_at=None, merge_commit_sha=commit)],
        [_pull(merge_commit_sha="c" * 40)],
        [_pull(merge_commit_sha=commit, base={"ref": "side", "repo": {"full_name": REPOSITORY}})],
        [_pull(merge_commit_sha=commit, base={"ref": "main", "repo": {"full_name": "a/fork"}})],
    ):
        said = _verdict_refusal(planted, VerdictApi(planted, pulls=pulls))
        assert "no pull request landed" in said and commit in said, said


def test_a_commit_two_pull_requests_claim_is_refused(planted: dict[str, object]) -> None:
    commit = str(planted["readme"])
    two = [_pull(merge_commit_sha=commit), _pull(number=PR + 1, merge_commit_sha=commit)]
    assert "more than one" in _verdict_refusal(planted, VerdictApi(planted, pulls=two))


def test_a_red_verdict_behind_an_older_green_is_refused(planted: dict[str, object]) -> None:
    receipt = VerdictApi(planted).receipt
    runs = [_verdict_run(91, receipt, conclusion="failure"), _verdict_run(90, receipt)]
    said = _verdict_refusal(planted, VerdictApi(planted, runs=runs))
    assert "91" in said and "failure" in said and f"#{PR}" in said, said
    pending = [
        _verdict_run(90, receipt),
        _verdict_run(92, receipt, status="in_progress", conclusion=None),
    ]
    assert "in_progress" in _verdict_refusal(planted, VerdictApi(planted, runs=pending))


def test_a_green_from_another_poster_is_refused(planted: dict[str, object]) -> None:
    receipt = VerdictApi(planted).receipt
    said = _verdict_refusal(
        planted, VerdictApi(planted, runs=[_verdict_run(90, receipt, app=15368)])
    )
    assert "no merge-verdict check run by App" in said, said


def test_a_green_on_another_tree_than_the_commits_is_refused_naming_both(
    planted: dict[str, object],
) -> None:
    """The head's tree, as the receipt and the API agree on it, is not what main holds: the pull
    request landed with a tree the controller never judged."""
    other = "d" * 40
    receipt = {**VerdictApi(planted).receipt, "tree_oid": other}
    api = VerdictApi(planted, runs=[_verdict_run(90, receipt)], head_tree=other)
    said = _verdict_refusal(planted, api)
    assert other in said and api.tree in said, said


def test_no_verdict_counts_until_mains_rule_requires_it(planted: dict[str, object]) -> None:
    """main-protect names the App that is believed; until it requires merge-verdict, none is."""
    said = _verdict_refusal(planted, VerdictApi(planted, required=[]))
    assert "no required merge-verdict check" in said, said


def _queue_run(commit: str, run_id: int = 70, *, pull: int = PR) -> dict[str, object]:
    return {
        "id": run_id,
        "run_number": 7,
        "event": "merge_group",
        "head_sha": commit,
        "head_branch": f"gh-readonly-queue/main/pr-{pull}-{'a' * 40}",
    }


def test_a_queue_commit_is_judged_by_the_verdict_on_itself(planted: dict[str, object]) -> None:
    """Under main's merge queue the commit that lands is the queue commit, the pull request
    squashed on main's tip or on the entry ahead, and the controller judged it there: its own
    verdict decides, with its tree, and the pull request's head, whose tree is another one when
    it was behind main, is not what is read."""
    probe = VerdictApi(planted)
    api = VerdictApi(
        planted,
        queue_runs=[_queue_run(probe.commit)],
        queued=True,
        commit_runs=[_verdict_run(95, probe.queue_receipt, on=probe.commit)],
        runs=[],
    )
    said = _verdict(planted, api)
    assert f"#{PR}" in said and "queue commit" in said and api.commit in said, said
    assert "check run 95" in said, said
    assert not any(f"/commits/{HEAD}/" in path for path in api.paths), api.paths


def test_a_queue_commit_with_no_green_verdict_of_its_own_is_refused_whatever_its_heads(
    planted: dict[str, object],
) -> None:
    """A green verdict on the pull request's head says nothing of the queue commit that landed:
    with none of its own, or a red one, the commit is refused."""
    probe = VerdictApi(planted)
    for commit_runs in (
        [],
        [_verdict_run(96, probe.queue_receipt, on=probe.commit, conclusion="failure")],
    ):
        api = VerdictApi(planted, queue_runs=[_queue_run(probe.commit)], commit_runs=commit_runs)
        said = _verdict_refusal(planted, api)
        assert f"#{PR}" in said and api.commit in said, said


def test_a_queue_run_that_names_another_pull_requests_entry_is_refused(
    planted: dict[str, object],
) -> None:
    """The queue commit's run must be the entry of the pull request that landed the commit; one
    on another pull request's entry branch binds the commit to nothing it landed."""
    probe = VerdictApi(planted)
    api = VerdictApi(
        planted,
        queue_runs=[_queue_run(probe.commit, pull=PR + 7)],
        commit_runs=[_verdict_run(95, probe.queue_receipt, on=probe.commit)],
    )
    said = _verdict_refusal(planted, api)
    assert f"pr-{PR + 7}-" in said and f"#{PR}" in said, said


def test_a_queue_commit_whose_own_verdict_judged_another_tree_is_refused(
    planted: dict[str, object],
) -> None:
    """The queue commit's own green verdict counts only for the tree the commit holds, read from
    the checkout: a verdict on a tree the API answers for the commit, but that is not the tree the
    checkout's commit holds, says nothing of what landed."""
    probe = VerdictApi(planted)
    other = {**probe.queue_receipt, "tree_oid": "e" * 40}
    api = VerdictApi(
        planted,
        queue_runs=[_queue_run(probe.commit)],
        queued=True,
        commit_runs=[_verdict_run(95, other, on=probe.commit)],
        runs=[],
    )
    api.answers[f"/repos/{REPOSITORY}/commits/{api.commit}"] = {
        "commit": {"tree": {"sha": "e" * 40}}
    }
    said = _verdict_refusal(planted, api)
    assert "e" * 40 in said and "what landed is not what the controller judged" in said, said


def test_every_queue_run_on_the_commit_must_be_the_landing_pull_requests_entry(
    planted: dict[str, object],
) -> None:
    """Each merge_group run on the commit is read: one on the landing pull request's entry does
    not stand for another beside it on a branch that is no queue entry of that pull request, or
    on one only shaped like it."""
    probe = VerdictApi(planted)
    for stray in (
        f"gh-readonly-queue/main/pr-{PR + 7}-{'a' * 40}",
        f"gh-readonly-queue/main/pr-{PR}-not-a-commit",
        f"gh-readonly-queue/main/pr-{PR}-{'a' * 40}-tail",
    ):
        api = VerdictApi(
            planted,
            queue_runs=[
                _queue_run(probe.commit),
                {**_queue_run(probe.commit, 71), "head_branch": stray},
            ],
            queued=True,
            commit_runs=[_verdict_run(95, probe.queue_receipt, on=probe.commit)],
            runs=[],
        )
        said = _verdict_refusal(planted, api)
        assert stray in said and f"#{PR}" in said, said


@pytest.mark.parametrize(
    "answer",
    [OSError("HTTP Error 502: Bad Gateway"), {"message": "Server Error"}],
    ids=["an error", "not a list"],
)
def test_a_rules_read_that_fails_only_for_the_queued_check_is_refused(
    planted: dict[str, object], answer: object
) -> None:
    """Whether main's merges are queued is read, not assumed: a commit with no queue run whose
    first read of main's rules fails is refused there, even when the verdict's own read of the
    same rules answers after it and the head is green."""
    api = VerdictApi(planted, queued=True, first={"/rules/branches/main": answer})
    said = _verdict_refusal(planted, api)
    assert "cannot read main's rules" in said, said


def test_queue_runs_that_do_not_fit_one_page_are_refused_not_guessed(
    planted: dict[str, object],
) -> None:
    """A page that holds fewer runs than the total may hide the commit's queue run, so which
    verdict to read is not known: it is refused, never read as no queue run."""
    api = VerdictApi(planted)
    path = (
        f"/repos/{REPOSITORY}/actions/workflows/merge.yml/runs?head_sha={api.commit}"
        "&event=merge_group&per_page=100"
    )
    api.answers[path] = {"total_count": 101, "workflow_runs": []}
    assert "do not fit one page" in _verdict_refusal(planted, api)


def test_once_mains_merges_are_queued_a_commit_no_queue_run_built_is_refused(
    planted: dict[str, object],
) -> None:
    """With a merge_queue rule on main every landing is a queue commit, so a commit with no
    merge_group run of its own was not judged as what landed, even with a green head."""
    said = _verdict_refusal(planted, VerdictApi(planted, queued=True))
    assert "queued" in said and "merge_group" in said, said


@pytest.mark.parametrize(
    "part", ["/pulls", "/rules/", f"/commits/{HEAD}", "/check-runs", "/actions/workflows/"]
)
def test_an_answer_the_verdict_gate_cannot_read_is_refused_not_passed(
    planted: dict[str, object], part: str
) -> None:
    assert "cannot read" in _verdict_refusal(planted, VerdictApi(planted, fail=part))


def test_main_reads_the_verdict_before_it_creates_and_a_red_one_creates_nothing(
    planted: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The plant: a commit whose push run is green, and whose verdict is red."""
    commit = str(planted["readme"])
    post = FakePost((201, {"sha": TAG_OBJECT}), (201, {"ref": "refs/tags/v1.2.3"}))
    monkeypatch.setattr(release_tag, "github_post", lambda token: post)
    _green_breadth(monkeypatch)
    runs = FakeGet(merge_yml=[_run("merge.yml", sha=commit)])
    red = VerdictApi(
        planted, runs=[_verdict_run(90, VerdictApi(planted).receipt, conclusion="failure")]
    )

    def answers(api: VerdictApi) -> object:
        return lambda path: runs(path) if "/actions/workflows/" in path else api(path)

    monkeypatch.setattr(release_tag, "github_get", lambda token: answers(red))
    monkeypatch.setenv("GH_TOKEN", "an-app-token")
    monkeypatch.setenv("RUNS_TOKEN", "the-jobs-token")
    argv = ["--tag", "v1.2.3", "--commit", commit, "--repo", str(planted["repo"])]
    for more in (["--create"], ["--create", "--rehearsal"]):
        assert release_tag.main([*argv, "--repository", REPOSITORY, *more]) == 1
        assert "failure" in capsys.readouterr().out
    assert post.calls == []
    monkeypatch.setattr(release_tag, "github_get", lambda token: answers(VerdictApi(planted)))
    assert release_tag.main([*argv, "--repository", REPOSITORY, "--create"]) == 0
    out = capsys.readouterr().out
    assert f"the controller's verdict on its tree is green: #{PR}" in out, out
    assert len(post.calls) == 2


# ── the one-order flake rule (breadth_evidence.ONE_ORDER) ────────────────────────────────────

#: The flaky test the rows plant, in a file the planted commit holds.
FLAKY_FILE = "README.md"
FLAKY = f"{FLAKY_FILE}::test_it"
FLAKY_SHARD = "random-order/2"
#: The digest of the file's tests its other seed passed, and of a green run's both seeds.
PASSED = "d" * 16


def _one_order(test: str = FLAKY, **more: object) -> dict[str, object]:
    """An accepted one-order red's evidence, as ``breadth_evidence ran`` writes it."""
    return {
        "test": test,
        "file": FLAKY_FILE,
        "file_passed": PASSED,
        "accepted": True,
        "failed": {"seed": "801", "outcome": "failed"},
        "passed": {"seed": "802", "outcome": "passed"},
        "rerun": {"seed": "801", "worker": "gw2", "outcome": breadth_evidence.REPLAY_PASSED},
        "counts": {"801": 40, "802": 40},
        "security": False,
        **more,
    }


def _flaky(key: str = FLAKY_SHARD, attempt: int = 1, **more: object) -> dict[str, object]:
    return _red(key, attempt, **{breadth_evidence.ONE_ORDER: _one_order(**more)})


def _green(api: BreadthApi, run_id: int, passed: str = PASSED, **overrides: object) -> None:
    """An earlier green breadth whose random-order shard passed the flaky file's tests."""
    record = _record(run_id, "another-tree")
    shard = record["legs"][FLAKY_SHARD]
    shard[breadth_evidence.PASSED_BY_FILE] = {breadth_evidence.path_key(FLAKY_FILE): passed}
    api.earlier(run_id, record, **overrides)


def _flaky_release(planted: dict[str, object], *flakes: dict[str, object]) -> BreadthApi:
    api = BreadthApi(planted)
    legs = {FLAKY_SHARD: flakes[0]} if len(flakes) == 1 else {}
    for n, flake in enumerate(flakes if len(flakes) > 1 else ()):
        legs[f"random-order/{n + 1}"] = flake
    api.run(
        80, _record(80, api.tree, **legs), conclusion="failure", created_at="2026-11-25T02:00:00Z"
    )
    return api


def test_a_one_order_red_its_rule_holds_is_passed_over_and_said(
    planted: dict[str, object],
) -> None:
    """🔴 Before: a random-order shard red under one seed refused the release, whatever its other
    seed and a replay of its worker's order found. Its rule holding, the gate passes it and says
    it in full beside the run."""
    api = _flaky_release(planted, _flaky())
    _green(api, 79, created_at="2026-11-24T02:00:00Z")
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    said = _breadth(planted, api)
    assert said.startswith(f"https://github.com/{REPOSITORY}/actions/runs/80 ("), said
    assert (
        f"one-order flake {FLAKY}: failed under seed 801, passed under seed 802,"
        f" {breadth_evidence.REPLAY_PASSED} (gw2); passed in"
        f" https://github.com/{REPOSITORY}/actions/runs/79; its row #5"
    ) in said


#: A test whose row's exact title the issue search finds no match for.
CEILING_OFF = (
    "tests/test_a_child_that_runs_out_of_open_files_says_where_to_raise_it.py"
    "::test_with_the_ceiling_off_it_says_nothing"
)


def test_a_one_order_reds_row_is_found_under_a_title_the_search_misses(
    planted: dict[str, object],
) -> None:
    """🔴 Before: the gate asked the issue search for the row's exact title. The search finds no
    match for some titles, this one among them, so a maintainer's open row read as missing and
    the release was refused. The gate reads the open issues themselves, and asks no search."""
    # closest: test_a_one_order_red_its_rule_holds_is_passed_over_and_said; not extended: its row is the bot's and alone, and it checks no search  # noqa: E501
    api = _flaky_release(planted, _flaky(test=CEILING_OFF))
    _green(api, 79, created_at="2026-11-24T02:00:00Z")
    api.others(3)
    api.issue(
        "unused",
        6692,
        login="a-maintainer",
        kind="User",
        association="MEMBER",
        title=f"Flaky test: {CEILING_OFF}",
    )
    said = _breadth(planted, api)
    assert f"one-order flake {CEILING_OFF}: failed under seed 801" in said, said
    assert "its row #6692" in said, said
    assert not [p for p in api.paths if p.startswith("/search/")], api.paths


def test_a_one_order_reds_row_on_a_page_the_gate_cannot_read_refuses(
    planted: dict[str, object],
) -> None:
    # closest: test_an_issue_page_the_gate_cannot_read_refuses; not extended: it reads a leg's owner, this a flake's row  # noqa: E501
    api = _flaky_release(planted, _flaky())
    _green(api, 79, created_at="2026-11-24T02:00:00Z")
    api.others(100)
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    api.fail = "/issues?state=open&per_page=100&page=2"
    said = _breadth_refusal(planted, api)
    assert f"cannot read the open issues of {REPOSITORY} (page 2)" in said, said


def test_a_one_order_red_whose_evidence_is_not_accepted_stays_red(
    planted: dict[str, object],
) -> None:
    api = _flaky_release(planted, _flaky(accepted=False))
    _green(api, 79)
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    assert f"{FLAKY_SHARD} is red on attempt 1" in _breadth_refusal(planted, api)


@pytest.mark.parametrize("carried", [False, True], ids=["measured", "carried"])
def test_a_carried_one_order_red_is_never_passed_over(
    planted: dict[str, object], carried: bool
) -> None:
    """🔴 A release rests on what its own run measured. Attempt 1's one-order red, passed over
    when that attempt ran it, refuses when it was carried from another run."""
    api = BreadthApi(planted)
    flake = _flaky()
    if carried:
        flake["reused_from"] = {"run_id": 70, "digest": "d"}
    first = _record(80, api.tree, **{FLAKY_SHARD: flake})
    api.run(80, first, _record(80, api.tree, attempt=2), attempt=2)
    _green(api, 79, created_at="2026-11-24T02:00:00Z")
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    if carried:
        assert f"{FLAKY_SHARD} is red on attempt 1" in _breadth_refusal(planted, api)
    else:
        assert f"one-order flake {FLAKY}" in _breadth(planted, api)


def test_a_second_one_order_red_in_the_run_refuses(planted: dict[str, object]) -> None:
    """🔴 Before: refused as any red. One flake at most, across every shard and attempt."""
    api = _flaky_release(planted, _flaky(), _flaky(test="README.md::test_other"))
    _green(api, 79)
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    assert "holds 2 one-order reds" in _breadth_refusal(planted, api)


@pytest.mark.parametrize(
    "back,created_at",
    [(1, "2026-11-24T02:00:00Z"), (12, "2026-11-20T02:00:00Z")],
    ids=["within ten runs", "past ten runs, within fourteen days"],
)
def test_a_repeat_of_the_same_flaky_test_refuses(
    planted: dict[str, object], back: int, created_at: str
) -> None:
    """🔴 Before: refused as any red. The same test passed over as a flake in the last ten
    breadth runs, or in the last fourteen days, is red the next time."""
    api = _flaky_release(planted, _flaky())
    _green(api, 79, created_at="2026-11-24T03:00:00Z")
    for n in range(2, back):
        api.earlier(80 - n, _record(80 - n, "t"), created_at="2026-11-23T02:00:00Z")
    repeat = 80 - max(back, 2)
    api.earlier(repeat, _record(repeat, "t", **{FLAKY_SHARD: _flaky()}), created_at=created_at)
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    refused = _breadth_refusal(planted, api)
    assert f"passed over {FLAKY} as a one-order flake in run" in refused, refused
    assert "a repeat is red" in refused


def test_a_repeat_older_than_the_window_does_not_refuse(planted: dict[str, object]) -> None:
    api = _flaky_release(planted, _flaky())
    _green(api, 79, created_at="2026-11-24T03:00:00Z")
    for n in range(2, 12):
        api.earlier(80 - n, _record(80 - n, "t"), created_at="2026-11-23T02:00:00Z")
    api.earlier(60, _record(60, "t", **{FLAKY_SHARD: _flaky()}), created_at="2026-11-01T02:00:00Z")
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    assert f"one-order flake {FLAKY}" in _breadth(planted, api)


def test_a_flaky_test_the_last_green_breadth_did_not_pass_refuses(
    planted: dict[str, object],
) -> None:
    """🔴 Before: refused as any red. The last green breadth must have passed the test: its
    file's digest of what passed under both seeds equals the flake's, or a new test, or one
    skipped there, would arrive as a flake."""
    api = _flaky_release(planted, _flaky())
    _green(api, 79, passed="e" * 16)
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    refused = _breadth_refusal(planted, api)
    assert f"cannot show {FLAKY} passed in the last green breadth" in refused, refused


def test_a_flaky_test_whose_file_changed_since_the_last_green_breadth_refuses(
    planted: dict[str, object],
) -> None:
    api = _flaky_release(planted, _flaky())
    _green(api, 79, head_sha=str(planted["first"]))
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    assert f"changed {FLAKY_FILE} since the last green breadth" in _breadth_refusal(planted, api)


def test_a_one_order_red_with_no_green_breadth_or_no_owned_row_refuses(
    planted: dict[str, object],
) -> None:
    api = _flaky_release(planted, _flaky())
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    assert "has no green breadth among the last 30 runs" in _breadth_refusal(planted, api)
    api = _flaky_release(planted, _flaky())
    _green(api, 79)
    api.issue("unused", 6, title=f"Flaky test: {FLAKY}", login="someone", kind="User")
    refused = _breadth_refusal(planted, api)
    assert f"has no open issue titled 'Flaky test: {FLAKY}'" in refused, refused


def test_an_earlier_run_that_cannot_be_read_refuses_the_flake(planted: dict[str, object]) -> None:
    api = _flaky_release(planted, _flaky())
    _green(api, 79)
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    api.fail = "/actions/runs/79/artifacts"
    assert "so a repeat of" in _breadth_refusal(planted, api)


# ── an attempt no runner took a gating shard on is set aside for it ──────────────────────────────


def _jobs_path(attempt: int, page: int = 1) -> str:
    return f"/repos/{REPOSITORY}/actions/runs/70/attempts/{attempt}/jobs?per_page=100&page={page}"


def _rerun(
    planted: dict[str, object],
    *attempts: Attempt,
    entries: Mapping[tuple[int, str], dict[str, object]] | None = None,
) -> BreadthApi:
    """Run 70, its record and its job list of each attempt: *attempts* says how each one's jobs
    ended, by key, and a shard it does not name was green. A shard whose job neither passed nor
    failed wrote nothing: its record holds the entry of the attempt it last wrote one on, marked
    ``shard_job``, or a ``missing`` one. *entries* stands in for entries, by attempt and key."""
    api = BreadthApi(planted)
    records = []
    wrote: dict[str, int] = {}
    for n, ended in enumerate(attempts, start=1):
        legs = {}
        for key in breadth_evidence.expected_keys():
            job = ended.get(key)
            if job is None or job is FAILED:
                wrote[key] = n
            if job is FAILED:
                legs[key] = _red(key, n)
            elif job is not None and key in wrote:
                legs[key] = _red(key, wrote[key], shard_job=True)
            elif job is not None:
                legs[key] = _red(key, n, missing=True)
        legs.update({key: entry for (at, key), entry in (entries or {}).items() if at == n})
        records.append(_record(70, api.tree, attempt=n, **legs))
        api.answers[_jobs_path(n)] = job_list(70, n, ended)
    return api.run(70, *records, attempt=len(attempts))


@pytest.mark.parametrize("attempts", FILLED.values(), ids=FILLED)
def test_an_attempt_no_runner_took_a_gating_shard_on_refuses_nothing(
    planted: dict[str, object], attempts: tuple[Attempt, ...]
) -> None:
    # closest: test_an_earlier_attempts_red_counts_as_its_leg_does; not extended: its reds were measured, this shard ran nothing  # noqa: E501
    api = _rerun(planted, *attempts)
    assert _breadth(planted, api).endswith("/actions/runs/70")
    read = [n for n in range(1, len(attempts) + 1) if _jobs_path(n) in api.paths]
    assert read == [n for n, ended in enumerate(attempts, start=1) if ended]


@pytest.mark.parametrize(("red", "attempts"), NOT_FILLED.values(), ids=NOT_FILLED)
def test_every_red_of_a_gating_shard_a_runner_took_refuses(
    planted: dict[str, object], red: str, attempts: tuple[Attempt, ...]
) -> None:
    # closest: test_an_attempt_no_runner_took_a_gating_shard_on_refuses_nothing; not extended: these refuse  # noqa: E501
    assert f"{red} is red on attempt" in _breadth_refusal(planted, _rerun(planted, *attempts))


@pytest.mark.parametrize("before", [(), ({},)], ids=["missing", "green before"])
@pytest.mark.parametrize("what", BAD_LISTS)
def test_a_job_list_that_cannot_be_relied_on_refuses(
    planted: dict[str, object], what: str, before: tuple[Attempt, ...]
) -> None:
    # closest: test_every_red_of_a_gating_shard_a_runner_took_refuses; not extended: its lists are whole  # noqa: E501
    n = len(before) + 1
    api = _rerun(planted, *before, UNTAKEN, {})
    api.answers[_jobs_path(n)] = bad_list(what, 70, n)
    assert "has a job list that shows nothing: run 70's jobs" in _breadth_refusal(planted, api)


@pytest.mark.parametrize("before", [(), ({},)], ids=["missing", "green before"])
def test_the_gate_reads_the_job_list_itself_and_never_a_records_word(
    planted: dict[str, object], before: tuple[Attempt, ...]
) -> None:
    """The record says that the shard wrote nothing: first a runner took its job, then its list is
    not there to read."""
    # closest: test_a_job_list_that_cannot_be_relied_on_refuses; not extended: that list is wrong, these say otherwise or nothing  # noqa: E501
    n = len(before) + 1
    api = _rerun(planted, *before, UNTAKEN, {})
    api.answers[_jobs_path(n)] = job_list(70, n, {UNION: SKIPPED})
    assert f"{MAC} is red on attempt {n}" in _breadth_refusal(planted, api)
    api.fail = f"/attempts/{n}/jobs"
    assert f"cannot read run 70's jobs on attempt {n}" in _breadth_refusal(planted, api)


@pytest.mark.parametrize("marks", [{}, {"shard_job": True}], ids=["measured", "marked shard_job"])
def test_a_red_its_own_attempt_wrote_refuses_whatever_its_job_list_says(
    planted: dict[str, object], marks: dict[str, object]
) -> None:
    """The list is read, since the union wrote nothing, and it says that no runner took the macOS
    shard; but the record holds an entry the shard wrote on that attempt."""
    # closest: test_the_gate_reads_the_job_list_itself_and_never_a_records_word; not extended: there the record holds no result and the list says otherwise  # noqa: E501
    api = _rerun(planted, UNTAKEN, {}, entries={(1, MAC): _red(MAC, 1, **marks)})
    said = _breadth_refusal(planted, api)
    assert f"{MAC} is red on attempt 1" in said and UNION not in said, said


def test_a_job_list_is_read_to_its_last_page(planted: dict[str, object]) -> None:
    # closest: test_an_issue_on_a_later_page_owns_its_red; not extended: that is the issue listing
    api = _rerun(planted, UNTAKEN, {})
    jobs = job_list(70, 1, UNTAKEN)["jobs"]
    rows = [{**jobs[0], "name": f"another job {n}"} for n in range(100)] + jobs
    for page, part in ((1, rows[:100]), (2, rows[100:])):
        api.answers[_jobs_path(1, page)] = {"total_count": len(rows), "jobs": part}
    assert _breadth(planted, api).endswith("/actions/runs/70")
    api.answers[_jobs_path(1, 2)] = {"total_count": len(rows), "jobs": []}
    assert "so a job may be unseen" in _breadth_refusal(planted, api)


def test_a_filled_run_still_needs_every_attempts_record(planted: dict[str, object]) -> None:
    # closest: test_a_rerun_missing_an_earlier_attempts_record_is_refused; not extended: every shard of it wrote its entry  # noqa: E501
    api = _rerun(planted, UNTAKEN, UNTAKEN, {})
    del api.artifacts[70][1]
    assert "lacks a record of attempt 2" in _breadth_refusal(planted, api)


def test_an_earlier_run_the_owner_named_is_passed_over_though_its_job_list_is_gone(
    planted: dict[str, object],
) -> None:
    # closest: test_an_earlier_red_run_of_the_commit_refuses_unless_the_owner_recorded_why; not extended: every answer about its earlier run is read  # noqa: E501
    api = _rerun(planted, UNTAKEN, {})
    api.run(71, _record(71, api.tree))
    assert _breadth(planted, api).endswith("/actions/runs/71"), "a filled run is no earlier red"
    api.fail = "/attempts/1/jobs"
    assert "/actions/runs/70" in _breadth_refusal(planted, api)
    _excuse(planted, {"run_id": 70, "commit": api.commit, "why": "its job list is gone"})
    assert _breadth(planted, api).endswith("/actions/runs/71")


def test_an_advisory_shard_no_runner_took_is_still_owned_by_its_issue(
    planted: dict[str, object],
) -> None:
    # closest: test_an_earlier_attempts_red_counts_as_its_leg_does; not extended: its red was measured  # noqa: E501
    api = _rerun(planted, {"canary/1": NO_RUNNER}, {})
    assert "breadth: canary is red" in _breadth_refusal(planted, api)
    api.issue("canary", 4768)
    assert "#4768" in _breadth(planted, api)
    assert _jobs_path(1) not in api.paths, "every gating shard wrote its entry: no list is read"


@pytest.mark.parametrize(
    ("first", "passes"), [({}, True), (UNTAKEN, False)], ids=["nothing set aside", "filled"]
)
def test_a_run_with_an_attempt_set_aside_passes_over_no_flake(
    planted: dict[str, object], first: Attempt, passes: bool
) -> None:
    """A shard must be green on every attempt a runner took it on, and a one-order flake is not
    green."""
    # closest: test_a_carried_one_order_red_is_never_passed_over; not extended: that flake was carried, this run was filled  # noqa: E501
    api = _rerun(planted, first, {}, entries={(2, FLAKY_SHARD): _flaky(attempt=2)})
    _green(api, 69, created_at="2026-11-24T02:00:00Z")
    api.issue("unused", 5, title=f"Flaky test: {FLAKY}")
    if passes:
        assert f"one-order flake {FLAKY}" in _breadth(planted, api)
    else:
        assert f"{FLAKY_SHARD} is red on attempt 2" in _breadth_refusal(planted, api)


def test_the_job_lists_reader_is_held_to_mains() -> None:
    """The gate rests on ``verdict.read_jobs`` and ``never_acquired``, so the tagged commit's copy
    must be main's (``trust.compare``)."""
    # closest: test_an_older_commit_whose_release_workflow_main_has_changed_is_refused; not extended: it plants a workflow  # noqa: E501
    assert any("tools/ci/verdict.py".startswith(root) for root in trust.DEFINITION_ROOTS)
