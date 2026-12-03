"""tools/ci/pull_retry.sh runs a registry pull again only when the registry refused it.

Each row runs the helper on a stand-in command that fails the way docker, BuildKit and skopeo do
when a registry answers 429 or a 5xx, or fails some other way, and counts how many times the
helper ran it. ``PULL_RETRY_WAIT=0`` keeps the waits out of the test.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.quick


REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "tools" / "ci" / "pull_retry.sh"

#: What each tool prints on standard error when the registry refuses it, as CI logs carry them.
REFUSALS = (
    "ERROR: failed to build: failed to solve: failed to copy: httpReadSeeker: failed open: "
    "unexpected status from GET request to https://mirror.gcr.io/v2/library/node/blobs/sha256:"
    + "b" * 64
    + ": 429 Too Many Requests",
    "toomanyrequests: Quota exceeded for quota metric 'Requests per project in the US "
    "multi-region' and limit 'Requests per project in the US multi-region per minute'",
    "Error response from daemon: toomanyrequests: You have reached your unauthenticated pull "
    "rate limit.",
    'time="2026-12-01T00:00:00Z" level=fatal msg="Error parsing image name: reading manifest '
    'proof in ghcr.io/acme/app: received unexpected HTTP status: 503 Service Unavailable"',
    "ERROR: failed to solve: unexpected status code https://registry-1.docker.io/v2/: "
    "502 Bad Gateway",
)


def _stand_in(tmp_path: Path, refusals: int, message: str = REFUSALS[0], status: int = 1) -> Path:
    """A command that fails *refusals* times with *message* on standard error and *status*, then
    prints ``pulled`` and what it read on standard input; each run is counted in ``runs``."""
    script = tmp_path / "stand_in.sh"
    script.write_text(
        "#!/bin/sh\n"
        f'runs=$(cat "{tmp_path}/runs" 2>/dev/null || echo 0)\n'
        "runs=$((runs + 1))\n"
        f'echo "$runs" > "{tmp_path}/runs"\n'
        f'if [ "$runs" -le {refusals} ]; then\n'
        f"  printf '%s\\n' {_quote(message)} >&2\n"
        f"  exit {status}\n"
        "fi\n"
        "printf 'pulled\\n'\n"
        "cat\n",
        encoding="utf-8",
    )
    return script


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def _run(
    tmp_path: Path, *argv: str, attempts: str | None = None, stdin: str = ""
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PULL_RETRY_WAIT": "0"}
    if attempts is not None:
        env["PULL_RETRY_ATTEMPTS"] = attempts
    return subprocess.run(
        ["sh", str(HELPER), *argv],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=60,
    )


def _runs(tmp_path: Path) -> int:
    return int((tmp_path / "runs").read_text(encoding="utf-8"))


@pytest.mark.parametrize("message", REFUSALS)
def test_a_refused_pull_runs_again_until_it_gets_through(tmp_path: Path, message: str) -> None:
    stand_in = _stand_in(tmp_path, refusals=2, message=message)
    done = _run(tmp_path, "sh", str(stand_in))
    assert done.returncode == 0, done.stderr
    assert _runs(tmp_path) == 3
    # The command's standard output is passed on as it is, so a caller can read it as data.
    assert done.stdout == "pulled\n"
    assert done.stderr.count("::warning::pull_retry: the registry refused") == 2


def test_a_failure_the_registry_did_not_cause_is_never_run_again(tmp_path: Path) -> None:
    stand_in = _stand_in(
        tmp_path, refusals=1, message="FAILED tests/test_app.py::test_it", status=7
    )
    done = _run(tmp_path, "sh", str(stand_in))
    assert done.returncode == 7
    assert _runs(tmp_path) == 1
    assert "::warning::" not in done.stderr


def test_a_refusal_on_standard_output_alone_is_not_one(tmp_path: Path) -> None:
    """The helper reads a refusal from the command's standard error, where the tools print it, so
    a command whose output merely mentions a 503 is not run again."""
    script = tmp_path / "prints.sh"
    script.write_text("#!/bin/sh\necho '503 Service Unavailable'\nexit 1\n", encoding="utf-8")
    done = _run(tmp_path, "sh", str(script))
    assert done.returncode == 1
    assert "::warning::" not in done.stderr


def test_the_attempts_are_bounded(tmp_path: Path) -> None:
    stand_in = _stand_in(tmp_path, refusals=10)
    done = _run(tmp_path, "sh", str(stand_in), attempts="3")
    assert done.returncode == 1
    assert _runs(tmp_path) == 3
    assert done.stderr.count("::warning::") == 2


def test_four_attempts_unless_set(tmp_path: Path) -> None:
    stand_in = _stand_in(tmp_path, refusals=10)
    assert _run(tmp_path, "sh", str(stand_in)).returncode == 1
    assert _runs(tmp_path) == 4


def test_stdin_is_kept_for_every_attempt(tmp_path: Path) -> None:
    """A build reads its Dockerfile from a heredoc: each attempt reads all of it."""
    stand_in = _stand_in(tmp_path, refusals=1)
    done = _run(tmp_path, "--stdin", "sh", str(stand_in), stdin="FROM busybox\n")
    assert done.returncode == 0, done.stderr
    assert done.stdout == "pulled\nFROM busybox\n"


def test_without_stdin_the_command_reads_nothing(tmp_path: Path) -> None:
    stand_in = _stand_in(tmp_path, refusals=0)
    done = _run(tmp_path, "sh", str(stand_in), stdin="not for it\n")
    assert done.stdout == "pulled\n"


@pytest.mark.parametrize(
    ("argv", "attempts"),
    [((), None), (("true",), "x"), (("true",), "-1")],
)
def test_a_usage_error_runs_nothing(
    tmp_path: Path, argv: tuple[str, ...], attempts: str | None
) -> None:
    done = _run(tmp_path, *argv, attempts=attempts)
    assert done.returncode == 2
    assert "pull_retry:" in done.stderr
