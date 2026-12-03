"""The release rehearsal builds every release artifact and publishes nothing (#3942).

``.github/workflows/release-rehearsal.yml`` runs weekly on main and calls
``release-artifacts.yml``, the build half of ``release.yml`` as a reusable workflow. This holds:

- **nothing is published.** Neither file names an environment, asks for more than reading the
  tree (no ``id-token``, ``packages`` or ``contents: write``), passes or reads a secret, logs in to
  a registry, pushes an image, or runs a publishing step (PyPI, a GitHub Release, a tag, an
  attestation). An image is copied only to a file on the runner (``skopeo copy`` to ``oci:`` or
  ``docker-archive:``). Every file goes up only as a workflow artifact: kept the days its caller
  names, and the rehearsal names at most 7.
- **it runs on main only.** It triggers on its schedule and on a dispatch, nothing else, and its
  first job refuses any ref but main and any repository but this one; the build waits on it.
- **the release builds through it** (#3911). ``release.yml`` calls ``release-artifacts.yml`` once,
  as the tag, and builds nothing itself, so there is one copy of every build and smoke. Every
  other job of the release waits on it, so nothing publishes before every artifact is built,
  smoked and in the manifest. The images are published from the layouts it built, with every
  digest kept (``skopeo copy --all --preserve-digests``), never built again.
- **its manifest job runs.** The job's commands, from its write on, run as the runner runs them in
  a folder shaped like the release's, and name each image by the repository release.yml pushes it
  to. The first rehearsal on the runner found the write refusing the images' bare names.

Each rule is planted to fail.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import signing_key
import source_index
import yaml
from rails_repo import REPO

pytestmark = pytest.mark.deep


WORKFLOWS = REPO / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"
ARTIFACTS = WORKFLOWS / "release-artifacts.yml"
REHEARSAL = WORKFLOWS / "release-rehearsal.yml"

#: The jobs release-artifacts.yml builds and smokes with, and release.yml no longer holds. Its
#: `images` job is release.yml's too, which pushes and builds nothing (release_problems).
BUILDS = ("build", "gateway-dashboard", "desktop-mac", "desktop-linux", "manifest")
CALL = "./.github/workflows/release-artifacts.yml"
#: The one permission either workflow may hold.
READ_ONLY = {"contents": "read"}
#: What a job may hold: reading the tree, and reading this run's own job logs, which is how the
#: manifest job learns what built each artifact (tools/ci/build_identity.py).
READS_RUN = {"contents": "read", "actions": "read"}
JOB_PERMISSIONS = (READ_ONLY, READS_RUN)
#: The jobs that build an artifact, each of which records what built it.
ARTIFACT_JOBS = ("build", "images", "desktop-mac", "desktop-linux")
#: Actions that publish, log in or attest.
PUBLISHING_ACTIONS = (
    "pypa/gh-action-pypi-publish",
    "softprops/action-gh-release",
    "ncipollo/release-action",
    "docker/login-action",
    "actions/attest-build-provenance",
    "actions/attest-sbom",
    "actions/attest",
)
#: Commands that publish, push or tag.
PUBLISHING_COMMANDS = re.compile(
    r"\b(gh\s+release|gh\s+api\s+-X\s*(POST|PUT|PATCH)|twine\s+upload|uv\s+publish|npm\s+publish|"
    r"docker\s+(image\s+)?push|imagetools\s+create|git\s+push|git\s+tag|oras\s+push|"
    r"crane\s+(push|copy))\b"
)
#: Where ``skopeo copy`` may write in either file: a file on the runner, never a registry.
LOCAL_DESTINATIONS = ("oci:", "docker-archive:")
_SKOPEO_COPY = re.compile(r"\bskopeo\s+copy\b([^\n]*)")
MAX_RETENTION_DAYS = 7
#: How release-artifacts.yml keeps each upload: the days its caller names.
RETENTION_INPUT = "${{ inputs.retention-days }}"


def _load(text: str) -> dict[str, Any]:
    doc = yaml.safe_load(text)
    # YAML 1.1 reads the `on:` key as True.
    if True in doc:
        doc["on"] = doc.pop(True)
    return doc


def _steps(job: dict) -> list[dict]:
    return list(job.get("steps") or [])


# ── nothing is published ───────────────────────────────────────────────────────────────────────


def publish_problems(name: str, text: str) -> list[str]:
    """Everything in the workflow *text* that could publish, or reach what publishing needs."""
    doc = _load(text)
    out: list[str] = []
    # The one secret path allowed: the Android release key, passed by name down the chain to the
    # signing job (signing_key.py), whose values resolve only in the android-signing environment.
    read = set(re.findall(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)", text)) - signing_key.SECRETS
    if read or "secrets: inherit" in text:
        out.append(f"{name}: reads or passes a secret ({sorted(read) or 'inherit'})")
    perms = doc.get("permissions")
    if perms != READ_ONLY:
        out.append(f"{name}: the workflow's permissions are {perms!r}, not contents: read alone")
    for job_id, job in (doc.get("jobs") or {}).items():
        where = f"{name}: job {job_id}"
        if "environment" in job:
            out.append(f"{where}: names environment {job['environment']!r}")
        if "permissions" in job and job["permissions"] not in JOB_PERMISSIONS:
            out.append(f"{where}: asks for permissions {job['permissions']!r}")
        if job.get("secrets") and not signing_key.passes_only_the_key(name, job_id, job):
            out.append(f"{where}: passes secrets")
        for step in _steps(job):
            uses = str(step.get("uses") or "")
            label = f"{where}, step {step.get('name') or uses or '?'}"
            if any(uses.startswith(f"{a}@") for a in PUBLISHING_ACTIONS):
                out.append(f"{label}: uses {uses.split('@')[0]}, which publishes or logs in")
            run = str(step.get("run") or "")
            found = PUBLISHING_COMMANDS.search(run)
            if found:
                out.append(f"{label}: runs {found.group(0)!r}, which publishes")
            for copied in _SKOPEO_COPY.finditer(run.replace("\\\n", " ")):
                destination = copied.group(1).split()[-1].strip("'\"") if copied.group(1) else ""
                if not destination.startswith(LOCAL_DESTINATIONS):
                    out.append(f"{label}: skopeo copies to {destination!r}, not a file here")
            inputs = step.get("with") or {}
            if uses.startswith("docker/build-push-action@"):
                if inputs.get("push") not in (False, "false"):
                    out.append(f"{label}: builds with push {inputs.get('push')!r}, not false")
                if "registry" in str(inputs.get("outputs", "")) or "push=true" in str(
                    inputs.get("outputs", "")
                ):
                    out.append(f"{label}: its outputs reach a registry")
            if uses.startswith("actions/upload-artifact@"):
                days = inputs.get("retention-days")
                if days == RETENTION_INPUT and "workflow_call" in (doc.get("on") or {}):
                    continue  # the caller's days, which trigger_problems holds for the rehearsal
                if not isinstance(days, int) or days > MAX_RETENTION_DAYS:
                    out.append(
                        f"{label}: keeps its artifact {days!r} days,"
                        f" not at most {MAX_RETENTION_DAYS}"
                    )
    return out


# ── main only ──────────────────────────────────────────────────────────────────────────────────


def trigger_problems(text: str) -> list[str]:
    doc = _load(text)
    out: list[str] = []
    triggers = set(doc.get("on") or {})
    if triggers != {"schedule", "workflow_dispatch"}:
        out.append(
            f"the rehearsal triggers on {sorted(triggers)}, not its schedule and a dispatch alone"
        )
    jobs = doc.get("jobs") or {}
    gate = jobs.get("version") or {}
    condition = " ".join(str(gate.get("if") or "").split())
    for needed in (
        "github.ref == 'refs/heads/main'",
        "github.repository == 'PersonalClaw/PersonalClaw'",
    ):
        if needed not in condition:
            out.append(f"the rehearsal's first job runs without {needed}")
    for job_id, job in jobs.items():
        if job_id != "version" and "version" not in (job.get("needs") or []):
            out.append(f"job {job_id} does not wait on the main-only check")
    calls = [j for j in jobs.values() if j.get("uses")]
    if [j.get("uses") for j in calls] != [CALL]:
        out.append("the rehearsal does not call release-artifacts.yml, once")
    for call in calls:
        days = (call.get("with") or {}).get("retention-days")
        if not isinstance(days, int) or days > MAX_RETENTION_DAYS:
            out.append(f"the rehearsal keeps its artifacts {days!r} days, not at most 7")
    return out


# ── the release builds through it ──────────────────────────────────────────────────────────────


def _waits_on(jobs: dict, job_id: str, target: str, seen: frozenset = frozenset()) -> bool:
    needs = jobs.get(job_id, {}).get("needs") or []
    needs = [needs] if isinstance(needs, str) else list(needs)
    return target in needs or any(
        _waits_on(jobs, n, target, seen | {job_id}) for n in needs if n not in seen
    )


#: The one release group: a group per tag would let two tags publish at once.
RELEASE_CONCURRENCY = {"group": "release", "cancel-in-progress": False}

#: Each job that writes to a publish target, and its writing steps. Before the first of them it
#: reads what the target holds and holds that against the approved manifest (#3911), so a run
#: again or resumed writes nothing over an object it did not build.
PUBLISHES = {
    "pypi": lambda step: str(step.get("uses", "")).startswith("pypa/gh-action-pypi-publish@"),
    "pypi-client": lambda step: str(step.get("uses", "")).startswith(
        "pypa/gh-action-pypi-publish@"
    ),
    "images": lambda step: "skopeo copy" in str(step.get("run") or ""),
    "notes": lambda step: re.search(r"\bgh release (create|upload)\b", str(step.get("run") or ""))
    is not None,
}
#: The manifest's digest, as `artifacts` wrote it in this run: the one a compare loads it under.
MANIFEST_DIGEST = "${{ needs.artifacts.outputs.manifest-digest }}"


#: The files a gated publish job's checks run (its approval, its target against the manifest),
#: each standard library alone: all a job holding the OIDC token may check out, sparsely and
#: without keeping the token in the checkout.
COMPARE_FILES = [
    "tools/ci/release_approval.py",
    "tools/ci/release_targets.py",
    "tools/ci/release_manifest.py",
]
#: The environments the owner approves a release in: each gated job's gate.
GATES = {"release", "release-client"}
#: What a job's permissions hold that publishes: its token can write somewhere public.
PUBLISHING = {"contents", "packages", "id-token", "attestations", "deployments"}
#: Jobs holding the OIDC token that check out more, and why: none.
CHECKS_OUT_MORE: dict[str, str] = {}


def _sparse_problems(job_id: str, job: dict[str, Any]) -> list[str]:
    """A job holding `id-token: write` checks out only its checks' files, or nothing."""
    if (job.get("permissions") or {}).get("id-token") != "write" or job_id in CHECKS_OUT_MORE:
        return []
    out: list[str] = []
    for step in _steps(job):
        if not str(step.get("uses", "")).startswith("actions/checkout@"):
            continue
        given = step.get("with") or {}
        paths = str(given.get("sparse-checkout") or "").split()
        if (
            paths != COMPARE_FILES
            or given.get("sparse-checkout-cone-mode") is not False
            or given.get("persist-credentials") is not False
        ):
            out.append(
                f"{job_id} holds the OIDC token and checks out more than its checks' files "
                f"({paths or 'the whole tree'})"
            )
    return out


def _approves(step: dict[str, Any], job_id: str, environment: str) -> bool:
    """Whether *step* holds this job's own approval to this attempt's manifest (#3911)."""
    run = " ".join(str(step.get("run") or "").split())
    return (
        "python3 -I tools/ci/release_approval.py" in run
        and f"--job {job_id} " in run
        and f"--environment {environment} " in run
        and '--attempt "$GITHUB_RUN_ATTEMPT"' in run
        and (step.get("env") or {}).get("GH_TOKEN") == "${{ github.token }}"
    )


def _publishes(job: dict[str, Any]) -> bool:
    permissions = job.get("permissions") or {}
    return bool(job.get("environment")) or any(
        permissions.get(scope) == "write" for scope in PUBLISHING
    )


def _gated(jobs: dict[str, Any], job_id: str, seen: frozenset[str] = frozenset()) -> bool:
    """Whether *job_id* is behind a gate: in one of GATES, or waiting on a job that is."""
    job = jobs.get(job_id) or {}
    if str(job.get("environment") or "") in GATES:
        return True
    needs = job.get("needs") or []
    needs = [needs] if isinstance(needs, str) else list(needs)
    return any(_gated(jobs, n, seen | {job_id}) for n in needs if n not in seen)


def _compares(step: dict[str, Any]) -> bool:
    """Whether *step* reads its target and holds it against the manifest under that digest."""
    run = str(step.get("run") or "")
    return (
        "tools/ci/release_targets.py" in run
        and "tools/ci/release_manifest.py compare" in run
        and '--digest "$DIGEST"' in run
        and (step.get("env") or {}).get("DIGEST") == MANIFEST_DIGEST
    )


def release_problems(release_text: str) -> list[str]:
    """release.yml builds through release-artifacts.yml, and publishes only after all of it, one
    release at a time."""
    workflow = _load(release_text)
    jobs = workflow.get("jobs") or {}
    out: list[str] = []
    # One group for every release, whatever its tag, never cancelled: a second release waits for
    # the first to finish publishing, and a release that is publishing is never stopped (#3911).
    if workflow.get("concurrency") != RELEASE_CONCURRENCY:
        out.append(
            f"release.yml's concurrency is {workflow.get('concurrency')!r}, not "
            f"{RELEASE_CONCURRENCY!r}, so two releases could publish at once"
        )
    calls = [job_id for job_id, job in jobs.items() if job.get("uses") == CALL]
    if calls != ["artifacts"]:
        return [f"release.yml calls release-artifacts.yml as {calls}, not once as job artifacts"]
    call = jobs["artifacts"]
    if (call.get("with") or {}).get("ref") != "${{ github.ref_name }}":
        out.append("release.yml builds its artifacts as a ref other than its own tag")
    if call.get("permissions") != READS_RUN:
        out.append(
            f"the artifacts job holds {call.get('permissions')!r}, not contents and actions: read"
        )
    for job_id in BUILDS:
        if job_id in jobs:
            out.append(
                f"release.yml builds {job_id} itself, a second copy of release-artifacts.yml's"
            )
    for job_id in jobs:
        if job_id != "artifacts" and not _waits_on(jobs, job_id, "artifacts"):
            out.append(f"{job_id} does not wait on every artifact being built and smoked")
    for job_id, job in jobs.items():
        out.extend(_sparse_problems(job_id, job))
        # Nothing becomes public before the owner approves this build: every job that can
        # publish is behind a gate, its own or one it waits on (#3911).
        if job_id != "artifacts" and _publishes(job) and not _gated(jobs, job_id):
            out.append(
                f"{job_id} can publish before the owner's approval: it has no path to a gate"
            )
        environment = str(job.get("environment") or "")
        if environment in GATES:
            steps = _steps(job)
            approval = next(
                (i for i, step in enumerate(steps) if _approves(step, job_id, environment)), None
            )
            first_write = next(
                (i for i, step in enumerate(steps) if PUBLISHES.get(job_id, lambda _: False)(step)),
                None,
            )
            if approval is None or (first_write is not None and approval > first_write):
                out.append(
                    f"{job_id} publishes without holding its approval to this attempt's manifest"
                )
    for job_id, writes in PUBLISHES.items():
        steps = _steps(jobs.get(job_id) or {})
        write = next((i for i, step in enumerate(steps) if writes(step)), None)
        compare = next((i for i, step in enumerate(steps) if _compares(step)), None)
        if write is None:
            out.append(f"{job_id} has no step that publishes, where one was")
        elif compare is None or compare > write:
            out.append(
                f"{job_id} writes before it holds what its target has against the approved "
                "manifest"
            )
    images = _steps(jobs.get("images") or {})
    if any(str(s.get("uses", "")).startswith("docker/build-push-action@") for s in images):
        out.append("images builds again, so what it pushes is not what was smoked")
    pushes = [
        m.group(1)
        for s in images
        for m in _SKOPEO_COPY.finditer(str(s.get("run") or "").replace("\\\n", " "))
    ]
    if not pushes or not all(
        "--all" in p.split() and "--preserve-digests" in p.split() and "oci-archive:" in p
        for p in pushes
    ):
        out.append("images does not push the layout with every digest kept")
    return out


def _texts() -> tuple[str, str, str]:
    files = set(source_index.workflow_files())
    for path in (RELEASE, ARTIFACTS, REHEARSAL):
        assert path in files, f"{path.name} is not under .github/workflows"
    return source_index.text(RELEASE), source_index.text(ARTIFACTS), source_index.text(REHEARSAL)


def test_neither_the_rehearsal_nor_the_artifacts_workflow_can_publish() -> None:
    _, artifacts, rehearsal = _texts()
    assert publish_problems("release-artifacts.yml", artifacts) == []
    assert publish_problems("release-rehearsal.yml", rehearsal) == []
    jobs = _load(artifacts)["jobs"]
    assert {"build", "images", "desktop-mac", "desktop-linux", "manifest"} <= set(
        jobs
    ), "every artifact is built (vacuity floor)"


def test_the_rehearsal_runs_on_main_only_and_calls_the_artifacts_workflow() -> None:
    _, _, rehearsal = _texts()
    assert trigger_problems(rehearsal) == []


def test_the_release_builds_through_it_and_publishes_only_after_it() -> None:
    release, _, _ = _texts()
    assert release_problems(release) == []


# ── its manifest job runs ──────────────────────────────────────────────────────────────────────

#: Where the manifest job's own commands start. The steps before it fetch and stage the run's
#: artifacts, which the test stands in for with a folder shaped like the release's.
FIRST_MANIFEST_STEP = "Write the digest-bound manifest"
#: The repository release.yml pushes each image to, with no tag.
_RELEASE_REPOSITORY = re.compile(r"^\s+IMAGE: (\S+)\$\{\{ matrix\.name \}\}$", re.M)
_IMAGE_ARG = re.compile(r"--image\s+([^=\s]+)=(\S+)")
_STEP_OUTPUT = re.compile(r"\$\{\{ steps\.([a-z_-]+)\.outputs\.([a-z_-]+) \}\}")


def _build(job: str, artifacts: list[str], *, tools: str = "", bases: int = 0) -> dict:
    """One build as tools/ci/build_identity.py collects it: what ran, and what it built."""
    return {
        "job": job,
        "runner": {
            "image": "ubuntu-24.04",
            "version": "1",
            "image_os": "ubuntu24",
            "image_version": "1",
        },
        "actions": [{"action": "actions/checkout", "ref": "v7", "sha": "a" * 40}],
        "toolchain": {tool: tools or None for tool in ("python", "uv", "node", "npm")},
        "bases": [{"image": "pkg:docker/python@3", "digest": "sha256:" + "b" * 64}] * bases,
        "built_from_source": [],
        "artifacts": artifacts,
    }


def _oci_index(name: str) -> bytes:
    """A two-platform index, the shape tools/ci/oci_layout.py reads out of an image's layout."""
    manifests = [
        {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "digest": "sha256:" + hashlib.sha256(f"{name} {arch}".encode()).hexdigest(),
            "size": 1,
            "platform": {"os": "linux", "architecture": arch},
        }
        for arch in ("amd64", "arm64")
    ]
    index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json"}
    return json.dumps({**index, "manifests": manifests}).encode()


def manifest_run_problems(release_text: str, artifacts_text: str, work: Path) -> list[str]:
    """Run the manifest job's commands, from its write on, in ``work``.

    Each step runs as the runner runs a ``run:`` step (``bash -e``), on a staged folder and an
    index for each image it names, with an earlier step's outputs passed on as the workflow passes
    them. Every step names the images by the repositories release.yml pushes them to.
    """
    jobs = _load(artifacts_text)["jobs"]
    steps = _steps(jobs["manifest"])
    names = [s.get("name") for s in steps]
    if FIRST_MANIFEST_STEP not in names:
        return [f"manifest: no step named {FIRST_MANIFEST_STEP!r}"]
    runs = [s for s in steps[names.index(FIRST_MANIFEST_STEP) :] if "run" in s]
    repository = _RELEASE_REPOSITORY.search(release_text)
    if not repository:
        return ["release.yml: no image repository to hold the manifest's names to"]
    include = jobs["images"]["strategy"]["matrix"]["include"]
    pushed = sorted(repository.group(1) + m["name"] for m in include)
    out = []
    for step in runs:
        named = sorted({n for n, _ in _IMAGE_ARG.findall(step["run"])})
        if named and named != pushed:
            out.append(f"manifest: {step['name']!r} names the images {named}, not {pushed}")
    # A staged folder (with a wheel, which the planted control changes) and each index named.
    (work / "staged").mkdir()
    staged = ["personalclaw-0.0.0-py3-none-any.whl", "personalclaw-0.0.0.tar.gz"]
    for name in staged:
        (work / "staged" / name).write_bytes(name.encode())
    for step in runs:
        for name, index in _IMAGE_ARG.findall(step["run"]):
            (work / index).parent.mkdir(parents=True, exist_ok=True)
            (work / index).write_bytes(_oci_index(name))
    # What the collect step before the write hands it: one job for the files, one per image.
    for step in runs:
        for path in re.findall(r"--builds\s+(\S+)", step["run"]):
            builds = [_build("artifacts / build", staged, tools="3")]
            builds += [_build(f"artifacts / images ({n})", [n], bases=1) for n in pushed]
            (work / path).write_text(json.dumps(builds))
    (work / "tools").symlink_to(REPO / "tools", target_is_directory=True)
    github_output = work / "github-output"
    outputs: dict[str, dict[str, str]] = {}
    for step in runs:
        env = {
            # `python3` is this run's interpreter; the tool imports only the standard library.
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
            "HOME": str(work),
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": "a" * 40,
            "GITHUB_OUTPUT": str(github_output),
        }
        for key, value in (step.get("env") or {}).items():
            used = _STEP_OUTPUT.fullmatch(str(value))
            if not used or used.group(2) not in outputs.get(used.group(1), {}):
                return out + [f"manifest: {step['name']!r} sets {key} to {value!r}, not passed on"]
            env[key] = outputs[used.group(1)][used.group(2)]
        if "${{" in step["run"]:
            return out + [f"manifest: {step['name']!r} runs an expression this run cannot fill"]
        github_output.write_text("")
        script = work / "step.sh"
        script.write_text(step["run"])
        result = subprocess.run(
            ["bash", "-e", str(script)],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            said = " ".join((result.stdout + result.stderr).strip().splitlines()[-3:])
            return out + [f"manifest: {step['name']!r} exited {result.returncode}: {said}"]
        if step.get("id"):
            lines = github_output.read_text().splitlines()
            outputs[step["id"]] = dict(line.split("=", 1) for line in lines if "=" in line)
    return out


def identity_problems(artifacts_text: str) -> list[str]:
    """Each job that builds an artifact records what built it and uploads the record, and the
    manifest job reads the records against their jobs' set-up logs before it writes."""
    jobs = _load(artifacts_text)["jobs"]
    out: list[str] = []
    for job_id in ARTIFACT_JOBS:
        steps = _steps(jobs.get(job_id) or {})
        runs = " ".join(str(s.get("run") or "") for s in steps)
        uploads = [
            str((s.get("with") or {}).get("name"))
            for s in steps
            if str(s.get("uses", "")).startswith("actions/upload-artifact@")
        ]
        if "tools/ci/build_identity.py record" not in runs:
            out.append(f"{job_id} records nothing of what built it")
        if not any(name.startswith("build-record-") for name in uploads):
            out.append(f"{job_id} uploads no build record")
    manifest = jobs.get("manifest") or {}
    steps = _steps(manifest)
    names = [s.get("name") for s in steps]
    collect = [
        i for i, s in enumerate(steps) if "tools/ci/build_identity.py collect" in str(s.get("run"))
    ]
    if not collect or FIRST_MANIFEST_STEP not in names:
        return [*out, "the manifest job does not read what built each artifact"]
    if collect[0] > names.index(FIRST_MANIFEST_STEP):
        out.append("the manifest job reads what built each artifact after it writes the manifest")
    if (steps[collect[0]].get("env") or {}).get("RUNS_TOKEN") != "${{ github.token }}":
        out.append("the manifest job reads the job logs with no token of its own run")
    if manifest.get("permissions") != READS_RUN:
        out.append(f"the manifest job holds {manifest.get('permissions')!r}, not actions: read")
    return out


def test_every_artifact_job_records_what_built_it_and_the_manifest_reads_it() -> None:
    _, artifacts, _ = _texts()
    assert identity_problems(artifacts) == []


def test_a_job_that_records_nothing_or_a_manifest_that_reads_nothing_is_caught() -> None:
    _, artifacts, _ = _texts()
    for planted, said in [
        (
            artifacts.replace("--name desktop-mac", "--name desktop-mac-x", 1).replace(
                "tools/ci/build_identity.py record --out build-record --name desktop-mac-x",
                "echo",
                1,
            ),
            "desktop-mac records nothing",
        ),
        (
            artifacts.replace("          name: build-record-build\n", "          name: other\n", 1),
            "build uploads no build record",
        ),
        (
            artifacts.replace("python3 -I tools/ci/build_identity.py collect", "echo", 1),
            "does not read what built each artifact",
        ),
        (
            artifacts.replace("          RUNS_TOKEN: ${{ github.token }}\n", "", 1),
            "with no token of its own run",
        ),
    ]:
        assert planted != artifacts, said
        assert any(said in p for p in identity_problems(planted)), (
            said,
            identity_problems(planted),
        )


def test_the_manifest_jobs_commands_run_on_a_release_shaped_folder(tmp_path: Path) -> None:
    release, artifacts, _ = _texts()
    assert manifest_run_problems(release, artifacts, tmp_path) == []


# ── each rule can fail ──────────────────────────────────────────────────────────────────────────

_MINIMAL = """
name: x
on:
  workflow_call:
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/upload-artifact@abc
        with:
          name: dist
          path: dist/
          retention-days: 3
"""


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (
            (
                "    runs-on: ubuntu-24.04\n",
                "    runs-on: ubuntu-24.04\n    environment: release\n",
            ),
            "names environment 'release'",
        ),
        (
            ("permissions:\n  contents: read\n", "permissions:\n  contents: write\n"),
            "not contents: read alone",
        ),
        (
            (
                "    runs-on: ubuntu-24.04\n",
                "    runs-on: ubuntu-24.04\n    permissions:\n      id-token: write\n",
            ),
            "asks for permissions",
        ),
        (
            (
                "    runs-on: ubuntu-24.04\n",
                "    runs-on: ubuntu-24.04\n    permissions:\n      packages: write\n",
            ),
            "asks for permissions",
        ),
        (
            ("    steps:\n", "    steps:\n      - uses: pypa/gh-action-pypi-publish@abc\n"),
            "which publishes or logs in",
        ),
        (
            ("    steps:\n", "    steps:\n      - uses: docker/login-action@abc\n"),
            "which publishes or logs in",
        ),
        (
            ("    steps:\n", "    steps:\n      - run: gh release create v1 dist/*\n"),
            "'gh release'",
        ),
        (("    steps:\n", "    steps:\n      - run: docker push ghcr.io/x/y:1\n"), "'docker push'"),
        (("    steps:\n", "    steps:\n      - run: git push origin v1\n"), "'git push'"),
        (
            (
                "    steps:\n",
                "    steps:\n"
                "      - run: skopeo copy --all oci-archive:x.tar docker://ghcr.io/x/y:1\n",
            ),
            "skopeo copies to 'docker://ghcr.io/x/y:1'",
        ),
        (
            ("    steps:\n", '    steps:\n      - run: skopeo copy oci-archive:x.tar "$DEST"\n'),
            "skopeo copies to '$DEST'",
        ),
        (
            (
                "    steps:\n",
                "    steps:\n      - uses: docker/build-push-action@abc\n"
                "        with:\n          push: true\n",
            ),
            "push True, not false",
        ),
        (
            (
                "    steps:\n",
                "    steps:\n      - env:\n          T: ${{ secrets.PYPI }}\n        run: echo\n",
            ),
            "reads or passes a secret",
        ),
        (
            ("          retention-days: 3\n", "          retention-days: 90\n"),
            "keeps its artifact 90 days",
        ),
        (("          retention-days: 3\n", ""), "keeps its artifact None days"),
    ],
)
def test_each_publishing_path_is_caught(change: tuple[str, str], said: str) -> None:
    assert publish_problems("planted", _MINIMAL) == []
    planted = _MINIMAL.replace(*change, 1)
    assert planted != _MINIMAL
    assert any(said in p for p in publish_problems("planted", planted)), publish_problems(
        "planted", planted
    )


def test_a_rehearsal_on_another_trigger_or_ref_is_caught() -> None:
    _, _, rehearsal = _texts()
    for planted, said in [
        (
            rehearsal.replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  push:\n", 1),
            "not its schedule and a dispatch alone",
        ),
        (
            rehearsal.replace("github.ref == 'refs/heads/main' && ", "", 1),
            "runs without github.ref == 'refs/heads/main'",
        ),
        (
            rehearsal.replace("    needs: [version]\n", "", 1),
            "does not wait on the main-only check",
        ),
        (
            rehearsal.replace("      retention-days: 3\n", "      retention-days: 30\n", 1),
            "keeps its artifacts 30 days",
        ),
    ]:
        assert planted != rehearsal
        assert any(said in p for p in trigger_problems(planted)), trigger_problems(planted)


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (
            # The first rehearsal's defect: the images by their bare names, in every step.
            (
                "--image ghcr.io/personalclaw/personalclaw-gateway=",
                "--image personalclaw-gateway=",
                -1,
            ),
            "not an image repository",
        ),
        (
            (
                "--image ghcr.io/personalclaw/personalclaw-web="
                "indexes/personalclaw-web.index.json\n",
                "",
                1,
            ),
            "names the images",
        ),
        (('--ref "$GITHUB_REF"', '--ref "$GITHUB_REF_NAME"', 1), "exited 2"),
        (("printf 'planted' >> \"$first\"", "true", 1), "the verify checks nothing"),
    ],
)
def test_a_manifest_command_that_would_fail_on_the_runner_is_caught(
    tmp_path: Path, change: tuple[str, str, int], said: str
) -> None:
    release, artifacts, _ = _texts()
    planted = artifacts.replace(*change)
    assert planted != artifacts
    problems = manifest_run_problems(release, planted, tmp_path)
    assert any(said in p for p in problems), problems


#: Anchors of the gate's plants: the images and attest jobs waiting on `pypi`, and the
#: client's approval step.
IMAGES_GATED = "    needs: [artifacts, pypi]\n    runs-on: ubuntu-24.04\n    timeout-minutes: 30"
ATTEST_GATED = (
    "    needs: [artifacts, pypi]\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5\n"
    "    permissions:\n      id-token: write"
)
CLIENT_APPROVAL = (
    'python3 -I tools/ci/release_approval.py --repository "$GITHUB_REPOSITORY"\n'
    '          --run-id "$GITHUB_RUN_ID" --attempt "$GITHUB_RUN_ATTEMPT" --job pypi-client'
)


def test_a_release_that_builds_or_publishes_on_its_own_is_caught() -> None:
    release, _, _ = _texts()
    assert release_problems(release) == []
    for planted, said in [
        (
            release.replace("    uses: ./.github/workflows/release-artifacts.yml\n", "", 1),
            "not once as job artifacts",
        ),
        (
            release.replace("      ref: ${{ github.ref_name }}\n", "      ref: main\n", 1),
            "a ref other than its own tag",
        ),
        (
            release.replace("\n  pypi:\n", "\n  build:\n    runs-on: x\n\n  pypi:\n", 1),
            "builds build itself",
        ),
        (release.replace("    needs: [artifacts]\n", "", 1), "does not wait on every artifact"),
        (
            release.replace("--preserve-digests ", "", 1),
            "does not push the layout with every digest kept",
        ),
        (
            release.replace(
                "      - name: Push the layout",
                "      - uses: docker/build-push-action@abc\n      - name: Push the layout",
                1,
            ),
            "images builds again",
        ),
        (
            release.replace("concurrency:\n  group: release\n  cancel-in-progress: false\n", "", 1),
            "two releases could publish at once",
        ),
        (
            release.replace(
                'release_manifest.py compare --manifest "$MANIFEST" --digest "$DIGEST" \\\n'
                "            --select 'personalclaw-[0-9]*.whl'",
                'release_manifest.py verify --manifest "$MANIFEST" --digest "$DIGEST" \\\n'
                "            --select 'personalclaw-[0-9]*.whl'",
                1,
            ),
            "pypi writes before it holds what its target has",
        ),
        (
            release.replace(
                "      - name: What the registry holds under this release's tag",
                "      - run: skopeo copy --all oci-archive:x.tar docker://ghcr.io/x/y:1\n"
                "      - name: What the registry holds under this release's tag",
                1,
            ),
            "images writes before it holds what its target has",
        ),
        (
            release.replace("python3 -I tools/ci/release_targets.py github-release", "true", 1),
            "notes writes before it holds what its target has",
        ),
        (
            release.replace(
                "python3 -I tools/ci/release_targets.py pypi --project personalclaw-client",
                "true",
                1,
            ),
            "pypi-client writes before it holds what its target has",
        ),
        (
            release.replace(
                IMAGES_GATED, IMAGES_GATED.replace("[artifacts, pypi]", "[artifacts]"), 1
            ),
            "images can publish before the owner's approval",
        ),
        (
            release.replace(
                ATTEST_GATED, ATTEST_GATED.replace("[artifacts, pypi]", "[artifacts]"), 1
            ),
            "attest can publish before the owner's approval",
        ),
        (
            release.replace("--job pypi\n", "--job pypi-x\n", 1),
            "pypi publishes without holding its approval",
        ),
        (
            release.replace(
                CLIENT_APPROVAL, CLIENT_APPROVAL.replace("release_approval.py", "true #"), 1
            ),
            "pypi-client publishes without holding its approval",
        ),
        (
            release.replace(
                "          sparse-checkout: |\n            tools/ci/release_approval.py\n"
                "            tools/ci/release_targets.py\n"
                "            tools/ci/release_manifest.py\n"
                "          sparse-checkout-cone-mode: false\n",
                "",
                1,
            ),
            "pypi holds the OIDC token and checks out more than its checks' files",
        ),
        (
            release.replace(
                "            tools/ci/release_manifest.py\n"
                "          sparse-checkout-cone-mode: false\n",
                "            tools/ci/release_manifest.py\n            scripts/\n"
                "          sparse-checkout-cone-mode: false\n",
                1,
            ),
            "pypi holds the OIDC token and checks out more than its checks' files",
        ),
        (
            release.replace("          sparse-checkout-cone-mode: false\n", "", 1),
            "pypi holds the OIDC token and checks out more than its checks' files",
        ),
        (
            release.replace(
                "      - name: What the Release holds, against the manifest\n        id: held\n"
                "        env:\n          GH_TOKEN: ${{ github.token }}\n"
                "          DIGEST: ${{ needs.artifacts.outputs.manifest-digest }}",
                "      - name: What the Release holds, against the manifest\n        id: held\n"
                "        env:\n          GH_TOKEN: ${{ github.token }}\n"
                "          DIGEST: sha256:" + "0" * 64,
                1,
            ),
            "notes writes before it holds what its target has",
        ),
        (
            release.replace("  cancel-in-progress: false\n", "  cancel-in-progress: true\n", 1),
            "two releases could publish at once",
        ),
        (
            release.replace("  group: release\n", "  group: release-${{ github.ref }}\n", 1),
            "two releases could publish at once",
        ),
    ]:
        assert planted != release, said
        assert any(said in p for p in release_problems(planted)), (said, release_problems(planted))


def client_problems(release_text: str, artifacts_text: str) -> list[str]:
    """personalclaw-client is built, smoked and recorded with the rest of the release, and
    `pypi-client` publishes that build and builds nothing (#3911)."""
    out: list[str] = []
    build = _steps((_load(artifacts_text).get("jobs") or {}).get("build") or {})
    runs = [str(step.get("run") or "") for step in build]
    built = next(
        (i for i, run in enumerate(runs) if "uv build packages/personalclaw-client-py" in run), None
    )
    smoked = next(
        (
            i
            for i, run in enumerate(runs)
            if 'version("personalclaw-client")' in run and "PersonalClawClient" in run
        ),
        None,
    )
    uploaded = next(
        (
            i
            for i, step in enumerate(build)
            if (step.get("with") or {}).get("name") == "dist-client"
        ),
        None,
    )
    if built is None:
        out.append("the build job does not build the client")
    if smoked is None or built is None or smoked < built:
        out.append(
            "the client's wheel is not smoked, its version held to the release's, after it is built"
        )
    if uploaded is None or smoked is None or uploaded < smoked:
        out.append("the client is not handed on (dist-client) after its smoke")
    if not any("--artifact 'dist-client/*'" in run for run in runs):
        out.append("the client is not in the build's record of what it built")
    if 'cp "$A"/dist-client/*.whl "$A"/dist-client/*.tar.gz staged/' not in artifacts_text:
        out.append("the client is not staged, so the manifest does not record it")
    client = _steps((_load(release_text).get("jobs") or {}).get("pypi-client") or {})
    if any(
        "uv build" in str(step.get("run") or "")
        or str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
        for step in client
    ):
        out.append(
            "pypi-client builds the client itself, not the one artifacts smoked and recorded"
        )
    if not any((step.get("with") or {}).get("name") == "dist-client" for step in client):
        out.append("pypi-client does not publish the dist-client artifacts built")
    return out


def test_the_client_is_built_smoked_and_recorded_with_the_release() -> None:
    release, artifacts, _ = _texts()
    assert client_problems(release, artifacts) == []
    # The client's publish step as release.yml pins it today, so a bump of the action leaves the
    # plant below able to find it.
    match = re.search(
        r"      - uses: pypa/gh-action-pypi-publish@[0-9a-f]{40} # v[0-9.]+\n"
        r"        with:\n          packages-dir: dist-client/",
        release,
    )
    assert match, (
        "release.yml's pypi-client step is not uses: pypa/gh-action-pypi-publish@<sha> # vX.Y.Z"
        " with packages-dir: dist-client/, so the plant below has nothing to edit"
    )
    publish = match.group(0)
    for planted_release, planted_artifacts, said in [
        (
            release.replace(
                publish,
                "      - run: uv build packages/personalclaw-client-py --out-dir dist-client\n"
                + publish,
                1,
            ),
            artifacts,
            "pypi-client builds the client itself",
        ),
        (
            release,
            artifacts.replace(
                "          uv build packages/personalclaw-client-py --out-dir dist-client\n", "", 1
            ),
            "the build job does not build the client",
        ),
        (
            release,
            artifacts.replace(
                'release, got = sys.argv[1], version("personalclaw-client")', "got = release = 1", 1
            ),
            "is not smoked, its version held to the release's",
        ),
        (
            release,
            artifacts.replace("--artifact 'dist-client/*' ", "", 1),
            "not in the build's record",
        ),
        (
            release,
            artifacts.replace(
                '          cp "$A"/dist-client/*.whl "$A"/dist-client/*.tar.gz staged/\n', "", 1
            ),
            "the manifest does not record it",
        ),
    ]:
        assert (planted_release, planted_artifacts) != (release, artifacts), said
        found = client_problems(planted_release, planted_artifacts)
        assert any(said in p for p in found), (said, found)
