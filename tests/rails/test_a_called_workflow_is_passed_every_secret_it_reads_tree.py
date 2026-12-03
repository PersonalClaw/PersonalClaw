"""Every secret a called workflow reads is passed down by each call that should deliver it.

A reusable workflow receives only the secrets its caller passes: one it reads and is not passed
resolves to an empty string, with no error, an environment's own secrets included (a job of the
called workflow that names the environment resolves a secret its caller passed by name). The
v0.4.3 release run's Android `sign` job read its android-signing key as empty that way, logged that
no key was held, and the release built no APK: release.yml called release-artifacts.yml, which
called android-apk.yml, and neither call passed a secret.

So, over ``.github/workflows``:

- a workflow that can be called declares under ``on.workflow_call.secrets`` each secret it reads
  (``secrets.NAME``, ``GITHUB_TOKEN`` aside, which every run holds);
- each job that calls one of this repository's workflows passes it each secret it declares and
  reads: ``secrets: inherit``, or a mapping that names it. A call that must not deliver one is
  held in :data:`WITHHELD`, with why. Two hops (release.yml, then release-artifacts.yml) are two
  calls, each held here, so a secret dropped at either is named.
"""

from __future__ import annotations

import json
import re
import textwrap

import pytest
import signing_key
import source_index
import yaml

pytestmark = pytest.mark.quick


#: The environment that holds the Android release key.
SIGNING_ENVIRONMENT = "android-signing"

#: A secret a run holds without being passed it.
ALWAYS_HELD = {"GITHUB_TOKEN"}

#: ``(caller workflow, called workflow)``: the secrets that call withholds, and why.
WITHHELD: dict[tuple[str, str], tuple[set[str], str]] = {
    ("release-rehearsal.yml", "release-artifacts.yml"): (
        {"ANDROID_KEYSTORE_B64", "ANDROID_KEYSTORE_PASSWORD"},
        "the weekly rehearsal runs on main and never signs: android-signing deploys only from a "
        "v* tag, and the key has no reason to reach a scheduled run",
    ),
}

_READ = re.compile(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)")


def _triggers(data: dict) -> object:
    # PyYAML reads the bare key `on` as True.
    return data.get("on", data.get(True))


def _called_secrets(data: dict) -> set[str] | None:
    """The secrets a workflow declares for a call, or None when it cannot be called."""
    on = _triggers(data)
    if on == "workflow_call" or (isinstance(on, list) and "workflow_call" in on):
        return set()
    if not isinstance(on, dict) or "workflow_call" not in on:
        return None
    call = on["workflow_call"] or {}
    return set((call.get("secrets") or {}) if isinstance(call, dict) else {})


def _reads(data: dict) -> set[str]:
    """Each secret a workflow reads, in its jobs or in its workflow-wide keys (an `env:` there is
    every job's): all of it but its triggers. Comments are gone once the YAML is parsed."""
    body = {key: value for key, value in data.items() if key not in ("on", True)}
    return set(_READ.findall(json.dumps(body))) - ALWAYS_HELD


def _local_target(uses: object) -> str | None:
    """The file name of this repository's workflow a job's `uses:` calls, or None."""
    path = str(uses or "").split("@", 1)[0].strip()
    if ".github/workflows/" not in path or path.startswith(("http", "docker://")):
        return None
    return path.rsplit("/", 1)[-1]


def gaps(workflows: dict[str, dict]) -> list[str]:
    """Every secret a called workflow reads that its declaration or one of its calls drops."""
    found: list[str] = []
    for name, data in sorted(workflows.items()):
        declared = _called_secrets(data)
        if declared is None:
            continue
        for secret in sorted(_reads(data) - declared):
            found.append(f"{name} reads {secret} but does not declare it under workflow_call")
    for name, data in sorted(workflows.items()):
        for job_name, job in sorted((data.get("jobs") or {}).items()):
            target = _local_target(job.get("uses") if isinstance(job, dict) else None)
            if target is None or target not in workflows:
                continue
            called = workflows[target]
            needed = _reads(called) & (_called_secrets(called) or set())
            passed = job.get("secrets")
            if passed == "inherit":
                continue
            given = set(passed or {}) if isinstance(passed, dict) else set()
            withheld, _why = WITHHELD.get((name, target), (set(), ""))
            for secret in sorted(needed - given - withheld):
                found.append(f"{name}:{job_name} calls {target} without passing {secret}")
    return found


def _workflows() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in source_index.workflow_files():
        if path.suffix in (".yml", ".yaml"):
            data = yaml.safe_load(source_index.text(path))
            out[path.name] = data if isinstance(data, dict) else {}
    return out


def test_every_secret_a_called_workflow_reads_is_passed_by_its_calls() -> None:
    assert gaps(_workflows()) == []


def test_each_withheld_secret_is_one_its_called_workflow_reads() -> None:
    """A withholding names a call that exists and secrets the called workflow reads, so a stale row
    cannot excuse a secret nothing reads, or a call no one makes."""
    workflows = _workflows()
    for (caller, target), (secrets, why) in WITHHELD.items():
        assert why, (caller, target)
        jobs = (workflows.get(caller) or {}).get("jobs") or {}
        assert any(_local_target(j.get("uses")) == target for j in jobs.values()), (caller, target)
        assert secrets <= _reads(workflows[target]), (caller, target, secrets)


def test_only_the_signing_job_reads_the_release_key() -> None:
    """A passed secret is in the secrets context of every job of the called workflow, so a
    repository secret of either name, added later, would reach them all. So only the chain's calls
    name the key's two secrets, each in its own `secrets:` mapping, and in android-apk.yml only
    `sign` reads them."""
    workflows = _workflows()
    readers: dict[tuple[str, str], set[str]] = {}
    for name, data in workflows.items():
        wide = {key: value for key, value in data.items() if key not in ("on", True, "jobs")}
        if set(_READ.findall(json.dumps(wide))) & signing_key.SECRETS:
            readers[name, "(every job: a workflow-wide key)"] = signing_key.SECRETS
        for job_name, job in (data.get("jobs") or {}).items():
            named = set(_READ.findall(json.dumps(job))) & signing_key.SECRETS
            if named:
                readers[name, job_name] = named
    allowed = set(signing_key.CHAIN) | {("android-apk.yml", "sign")}
    assert set(readers) == allowed, sorted(readers)
    for name, job_name in signing_key.CHAIN:
        job = workflows[name]["jobs"][job_name]
        rest = {key: value for key, value in job.items() if key != "secrets"}
        assert not set(_READ.findall(json.dumps(rest))) & signing_key.SECRETS, (name, job_name)
        assert signing_key.passes_only_the_key(name, job_name, job), (name, job_name)


def _environment(job: object) -> str:
    """The environment a job names, in either spelling GitHub takes (a name, or a map with one)."""
    env = job.get("environment") if isinstance(job, dict) else None
    return str(env.get("name") if isinstance(env, dict) else env or "")


def test_only_the_signing_job_names_the_signing_environment() -> None:
    """The key's values resolve only in a job that names android-signing, which is what keeps
    every other job of the chain's called workflows from holding them: so across the workflows
    the chain passes through, only android-apk.yml's `sign` names it."""
    workflows = _workflows()
    on_the_chain = {name for name, _ in signing_key.CHAIN} | set(signing_key.CHAIN.values())
    naming = sorted(
        (name, job_name)
        for name in on_the_chain
        for job_name, job in (workflows[name].get("jobs") or {}).items()
        if _environment(job) == SIGNING_ENVIRONMENT
    )
    assert naming == [("android-apk.yml", "sign")]


def _planted(files: dict[str, str]) -> dict[str, dict]:
    return {name: yaml.safe_load(textwrap.dedent(text)) for name, text in files.items()}


def _caller(passes: str = "") -> str:
    """A push workflow whose one job calls apk.yml, passing *passes* (a `secrets:` value)."""
    lines = ["on: push", "jobs:", "  build:", "    uses: ./.github/workflows/apk.yml"]
    if passes:
        lines.append(f"    secrets: {passes}")
    return "\n".join(lines) + "\n"


_CALLED = """
    on:
      workflow_call:
        secrets:
          KEY:
            required: false
    jobs:
      sign:
        runs-on: ubuntu-24.04
        environment: signing
        steps:
          - run: echo "$KEY"
            env:
              KEY: ${{ secrets.KEY }}
    """


def test_a_call_that_passes_no_secret_is_named() -> None:
    """The v0.4.3 shape: the called workflow reads its environment's secret; no call passes it."""
    found = gaps(
        _planted(
            {
                "release.yml": """
                    on: push
                    jobs:
                      build:
                        uses: ./.github/workflows/apk.yml
                    """,
                "apk.yml": _CALLED,
            },
        )
    )
    assert found == ["release.yml:build calls apk.yml without passing KEY"]


def test_a_secret_dropped_at_the_second_hop_is_named() -> None:
    found = gaps(
        _planted(
            {
                "release.yml": """
                    on: push
                    jobs:
                      artifacts:
                        uses: ./.github/workflows/artifacts.yml
                        secrets:
                          KEY: ${{ secrets.KEY }}
                    """,
                "artifacts.yml": """
                    on:
                      workflow_call:
                        secrets:
                          KEY:
                            required: false
                    jobs:
                      android:
                        uses: ./.github/workflows/apk.yml
                    """,
                "apk.yml": _CALLED,
            },
        )
    )
    # artifacts.yml declares KEY but reads it nowhere, so only its call drops it.
    assert found == ["artifacts.yml:android calls apk.yml without passing KEY"]


def test_an_undeclared_read_and_a_passed_or_inherited_secret() -> None:
    undeclared = _CALLED.replace(
        "workflow_call:\n        secrets:\n          KEY:\n            required: false\n",
        "workflow_call: {}\n",
    )
    assert "required" not in undeclared  # the declaration is gone, the read stays
    assert gaps(_planted({"apk.yml": undeclared})) == [
        "apk.yml reads KEY but does not declare it under workflow_call"
    ]
    passed = _caller('{KEY: "${{ secrets.KEY }}"}')
    assert gaps(_planted({"release.yml": passed, "apk.yml": _CALLED})) == []
    assert gaps(_planted({"release.yml": _caller("inherit"), "apk.yml": _CALLED})) == []
    assert gaps(_planted({"release.yml": _caller(), "apk.yml": _CALLED})) == [
        "release.yml:build calls apk.yml without passing KEY"
    ]
