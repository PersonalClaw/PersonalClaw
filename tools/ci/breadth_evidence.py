"""The breadth run's evidence record: what each leg ran on, what it found, and under which digest.

A breadth leg (a platform and Python, run nightly instead of per push) records the exact inputs
it ran on: the tree, the platform image and its version, the architecture, the toolchain, and
any external input it read. One canonical JSON document holds every leg of a run, and it is
named by the sha256 of its bytes (``breadth-evidence-<digest>``). Whatever relies on a record
names it by run id and digest, and a reader refuses a record whose bytes do not hash to that
digest (:func:`verify`). The release gate reads records, never a run summary.

A tree-keyed leg reuses an earlier result only when every recorded input matches exactly
(:func:`reusable`), and then carries that result forward, red or green, naming the record it
came from (:func:`carried`). A red is never run again on the same inputs to turn it green. A leg
that may not be reused (security, advisory, live or time-varying) runs every night. A run whose
legs were reused does not satisfy a release on its own (:func:`satisfies_release_alone`).

``report`` keeps one issue per failing leg, under an exact title (:func:`issue_title`), and
:func:`settle` says what each leg's result does to that issue: a red opens or updates it; a
green on changed inputs closes it; a green on the inputs the red ran on is a flake, which keeps
the issue open and the leg red in the record. The randomized-order leg's seeds sit beside a
shard's inputs, never in them: a red order is the tree's, so a green on that night's other seeds
is a flake too, and only a changed input closes its issue, which names the red shards' seeds.

All of that is on ``main`` (the full ref, :data:`MAIN`: a tag named ``main`` is not main).
Off main (a tag, a release branch) nothing is reused and no issue is read: no earlier result is
read or carried, and every leg executes on every dispatch, so a release's record is what that
dispatch measured. Every entry and record names the run attempt that wrote it. Within one run a
key red on any attempt stays red, whatever its inputs (:func:`within_run`); on a rerun, a key
whose shard job did not succeed in the attempt it last ran in, or whose entry is older than
that attempt, is red (:func:`against_jobs`). A release accepts a run only when it holds a record of
every attempt up to the newest and no attempt recorded a red (:func:`satisfies_release`). One red
is none: a shard ran nothing on an attempt no runner took it on, so that attempt is set aside for
it when the attempt's own job list shows so (:func:`set_aside`), and every attempt a runner took
it on, and the newest, must be green. A
re-dispatch is a new run and a new measurement; whether an earlier dispatch of the same commit
was red is the release gate's question (#3911).

Standard library only, like every file in ``tools/ci``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any, Protocol, TypeVar

VERSION = 1
PREFIX = "breadth-evidence-"
#: The one ref whose results are reused and whose leg issues are kept: the full ref, so a tag
#: named ``main`` (``refs/tags/main``) is off main.
MAIN = "refs/heads/main"
#: The job name each leg's shard runs under, which ``report`` reads back from the run's jobs.
JOB_PREFIX = "breadth-leg "
GREEN = "success"
RED = "failure"

#: Every input a tree-keyed leg's reuse is keyed on. A leg missing one is never reused.
INPUT_KEYS = ("tree", "image", "image_version", "arch", "python", "uv", "node", "external")

#: Legs that may not be reused: security, advisory, live or time-varying. They run every night,
#: whatever the tree. The suite legs are here because the suite runs the security-marked
#: modules: a security result is never carried from an earlier night, so each runs every night.
#: The contract row holds ``breadth.yml``'s jobs to this list.
NON_REUSABLE = frozenset(
    {
        "ubuntu-24.04-3.13",
        "macos-26-3.12",
        "ubuntu-24.04-arm-3.13",
        "security",
        "security-macos",
        "canary",
        "random-order",
        "install-smoke",
        "audit",
        # #3923's union check reads the ids each of these uploads that night: a carried result
        # uploads none, so each runs every night.
        "planned-ids-ubuntu",
        "planned-ids-macos",
        "planned-ids-arm",
        "planned-ids-canary",
        "planned-ids-random-order",
        "shard-union",
        "shard-union-canary",
    }
)

#: Every leg ``breadth.yml`` runs, and how many shards it has. A run's record holds an entry for
#: each, and a shard that wrote none is recorded red (:func:`fill_missing`). The contract row
#: holds ``breadth.yml``'s jobs and matrices to this map.
SHARDS: Mapping[str, int] = {
    "ubuntu-24.04-3.13": 4,
    "macos-26-3.12": 6,
    "rails-macos-26-3.12": 1,
    "collection-parses": 1,
    "ubuntu-24.04-arm-3.13": 4,
    "security": 1,
    "security-macos": 1,
    "canary": 4,
    "random-order": 4,
    "install-smoke": 1,
    "audit": 1,
    # #3923: each suite leg's planned suite, collected on its own runner, and the union checks:
    # the four gating legs' and the advisory canary's.
    "planned-ids-ubuntu": 1,
    "planned-ids-macos": 1,
    "planned-ids-arm": 1,
    "planned-ids-canary": 1,
    "planned-ids-random-order": 1,
    "shard-union": 1,
    "shard-union-canary": 1,
}

#: The legs that measure rather than gate: the next-Ubuntu canary and the two legs that read its
#: suite (``continue-on-error`` in ``breadth.yml``).
ADVISORY_LEGS = frozenset({"canary", "planned-ids-canary", "shard-union-canary"})
#: The union check, and the legs whose ids it reads: what its job in ``breadth.yml`` needs, but
#: ``freshness``.
UNION = "shard-union"
UNION_READS = frozenset(
    {
        "ubuntu-24.04-3.13",
        "macos-26-3.12",
        "ubuntu-24.04-arm-3.13",
        "random-order",
        "planned-ids-ubuntu",
        "planned-ids-macos",
        "planned-ids-arm",
        "planned-ids-random-order",
    }
)


def expected_keys() -> frozenset[str]:
    """Every ``<leg>/<shard>`` key a run's record must hold."""
    return frozenset(f"{leg}/{n}" for leg, count in SHARDS.items() for n in range(1, count + 1))


def fill_missing(entries: Mapping[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``entries`` with a red entry for every expected shard that wrote none.

    A shard whose runner was lost, or which failed before it recorded anything, ran nothing a
    record can rely on: it is red, never absent, marked ``missing``. It measured nothing, so no
    later run carries it: the next run looks past it to the shard's last measured result
    (:func:`previous`), and carries that or runs.
    """
    filled = {key: dict(entry) for key, entry in entries.items()}
    for key in sorted(expected_keys() - set(filled)):
        filled[key] = {"inputs": {}, "result": RED, "missing": True}
    return filled


class Refused(ValueError):
    """A record that cannot be relied on: wrong digest, wrong shape, or wrong version."""


def canonical(record: Mapping[str, Any]) -> bytes:
    """The record's one byte form: sorted keys, no spaces, UTF-8."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def artifact_name(record_digest: str) -> str:
    return PREFIX + record_digest


def verify(data: bytes, record_digest: str) -> dict[str, Any]:
    """The record ``data`` holds, if and only if it hashes to ``record_digest`` and is a record."""
    if digest(data) != record_digest:
        raise Refused(f"the record does not hash to {record_digest}")
    try:
        record = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Refused(f"the record is not JSON: {exc}") from exc
    if not isinstance(record, dict) or record.get("version") != VERSION:
        raise Refused(f"the record is not a version {VERSION} breadth record")
    legs = record.get("legs")
    if not isinstance(legs, dict) or not legs:
        raise Refused("the record names no legs")
    for leg_id, leg in legs.items():
        if not isinstance(leg, dict) or leg.get("result") not in (GREEN, RED):
            raise Refused(f"leg {leg_id!r} has no result")
        if not isinstance(leg.get("inputs"), dict):
            raise Refused(f"leg {leg_id!r} has no inputs")
    return record


#: The marks of an entry whose result measured nothing: a shard that wrote no entry, and a green
#: whose issue could not be read.
UNMEASURED = ("missing", "unsettled")


def measured(entry: Mapping[str, Any] | None) -> bool:
    """Whether ``entry`` holds a result its shard measured, which a later run may carry."""
    return isinstance(entry, Mapping) and not any(entry.get(mark) for mark in UNMEASURED)


def inputs_key(inputs: Mapping[str, Any]) -> str:
    """One digest for a leg's inputs, so an issue can say which inputs its red ran on."""
    return digest(canonical(inputs))


def reusable(leg_id: str, earlier: Mapping[str, Any] | None, now: Mapping[str, Any]) -> bool:
    """Whether ``leg_id`` may carry ``earlier``'s result instead of running on inputs ``now``.

    Only a tree-keyed leg, only a result that leg executed (not one it carried) and measured
    (:func:`measured`), and only when every input is present and equal. A missing input is a
    difference, never a match.
    """
    if leg_id in NON_REUSABLE or earlier is None or not measured(earlier):
        return False
    if earlier.get("reused_from"):
        return False
    then = earlier.get("inputs")
    if not isinstance(then, Mapping):
        return False
    return all(key in then and key in now and then[key] == now[key] for key in INPUT_KEYS)


def carried(earlier: Mapping[str, Any], run_id: int, record_digest: str) -> dict[str, Any]:
    """The leg entry of a reused leg: the earlier result, red or green, and where it came from."""
    leg = {k: v for k, v in earlier.items() if k != "reused_from"}
    leg["reused_from"] = {"run_id": run_id, "digest": record_digest}
    return leg


def satisfies_release_alone(record: Mapping[str, Any]) -> bool:
    """A record satisfies a release alone only when every expected shard ran in it, and every
    one is green and measured (:func:`measured`). A record that lacks a shard does not.

    A reused leg's result belongs to the record it names, which the release gate follows.
    """
    legs = record.get("legs")
    if not isinstance(legs, Mapping) or not legs or not expected_keys() <= set(legs):
        return False
    return all(
        isinstance(leg, Mapping)
        and not leg.get("reused_from")
        and leg.get("result") == GREEN
        and measured(leg)
        for leg in legs.values()
    )


#: How every leg's issue title begins, so one search finds them all.
TITLE_PREFIX = "breadth: "


def issue_title(leg_id: str) -> str:
    """The exact title ``report`` finds a leg's issue by. No label: one that does not exist
    makes creating the issue fail."""
    return f"{TITLE_PREFIX}{leg_id} is red"


@dataclass(frozen=True)
class Settled:
    """What one executed leg's result does: the result the record keeps, and the issue's fate."""

    recorded: str
    action: str  # "open" | "update" | "close" | "flake" | "none"


def settle(
    result: str, inputs: Mapping[str, Any], open_red_inputs: frozenset[str] | None
) -> Settled:
    """``open_red_inputs`` is every :func:`inputs_key` the open issue's reds ran on, or None.

    - red: open the issue, or update the open one with this run;
    - green with no open issue: nothing;
    - green on inputs that differ from every red's: close it;
    - green on any red's very inputs: a flake. The issue stays open with both runs, and the
      record keeps the leg red, until a fix (changed inputs) or a quarantine closes it. A later
      red (one that wrote nothing, or read nothing) never hides an earlier red's inputs.
    """
    if result not in (GREEN, RED):
        raise ValueError(f"not a result: {result!r}")
    if result == RED:
        return Settled(RED, "open" if open_red_inputs is None else "update")
    if open_red_inputs is None:
        return Settled(GREEN, "none")
    if inputs_key(inputs) in open_red_inputs:
        return Settled(RED, "flake")
    return Settled(GREEN, "close")


#: When a night begins, in UTC: the ``schedule`` slot ``breadth.yml``'s cron names. The
#: contract row holds the two to each other.
NIGHT_STARTS_UTC = (9, 37)


# ── a random-order shard's one-order red, and what a green one passed ─────────────────────────

#: A red random-order entry's evidence (:func:`one_order_red`): the one test that failed under
#: one of its two seeds, how its other seed and the replay of its worker's order found it, and
#: whether that is a flake's evidence. Only the release gate reads it; the entry stays red.
ONE_ORDER = "one_order_red"
#: A green random-order entry's digest, per test file, of the tests that passed under both its
#: seeds (:func:`passed_by_file`), so a later release can tell a flaky test passed here.
PASSED_BY_FILE = "passed_by_file"
#: Why a random-order entry is red though its step was green (:func:`orders_ran`): an order
#: whose report shows no test run, two orders that ran other tests, or a report not read.
ORDERS_NOT_RUN = "orders_not_run"
#: The one outcome of run-job's replay rerun (``tools/ci/jobs.py``'s ``REPLAY_PASSED``) that is
#: a flake's evidence: the failing worker's whole order, replayed in one worker, passed.
REPLAY_PASSED = "passed replayed in its worker's order"
#: The largest JUnit report read, and the census this reads with ``ast``, never importing it.
_MAX_JUNIT_BYTES = 64 * 1024 * 1024
CENSUS = "tests/security_census.py"


def junit_results(data: bytes) -> dict[str, str]:
    """Each test a JUnit report holds, as ``classname::name``, and its result: ``failed`` when
    any of its cases failed or errored (a failed call and an errored teardown are one test), or
    it was an expected failure; ``passed`` when every case passed; else ``skipped``. Raises
    :class:`Refused` for a report that is not one."""
    import xml.etree.ElementTree as ET

    if len(data) > _MAX_JUNIT_BYTES or b"<!DOCTYPE" in data[:4096].upper():
        raise Refused("not a JUnit report this reads")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise Refused(f"not a JUnit report: {exc}") from None
    found: dict[str, set[str]] = {}
    for case in root.iter("testcase"):
        key = f"{case.get('classname') or ''}::{case.get('name') or ''}"
        skipped = case.find("skipped")
        if case.find("failure") is not None or case.find("error") is not None:
            got = "failed"
        elif skipped is not None:
            got = "failed" if skipped.get("type") == "pytest.xfail" else "skipped"
        else:
            got = "passed"
        found.setdefault(key, set()).add(got)
    return {
        key: "failed" if "failed" in got else "passed" if got == {"passed"} else "skipped"
        for key, got in found.items()
    }


def shard_files(shard_list: str) -> dict[str, str]:
    """Each test file a shard's list names, by its module's dotted name, as pytest's JUnit
    classname begins."""
    files = [line.strip() for line in shard_list.splitlines() if line.strip()]
    return {f.removesuffix(".py").replace("/", "."): f for f in files if f.endswith(".py")}


def node_id(key: str, files: Mapping[str, str]) -> tuple[str, str] | None:
    """A JUnit ``classname::name``'s test file and pytest node id: the longest dotted prefix of
    its classname that is one of the shard's *files*, then its classes, then its name."""
    classname, _, name = key.partition("::")
    parts = classname.split(".")
    for k in range(len(parts), 0, -1):
        found = files.get(".".join(parts[:k]))
        if found is not None:
            return found, "::".join([found, *parts[k:], name])
    return None


def _digest16(keys: Sequence[str]) -> str:
    return digest("\n".join(sorted(keys)).encode())[:16]


def path_key(path: str) -> str:
    """The key :data:`PASSED_BY_FILE` gives a test file: its path's digest, cut short."""
    return digest(path.encode())[:12]


def passed_by_file(
    results: Sequence[Mapping[str, str]], files: Mapping[str, str]
) -> dict[str, str]:
    """For each test file, the digest of the tests that passed under every one of *results*
    (each order's), by :func:`path_key`."""
    both = set.intersection(*({k for k, r in got.items() if r == "passed"} for got in results))
    by_file: dict[str, list[str]] = {}
    for key in both:
        where = node_id(key, files)
        if where is not None:
            by_file.setdefault(where[0], []).append(key)
    return {path_key(path): _digest16(keys) for path, keys in sorted(by_file.items())}


def _registry_imports(tree: Any, registries: Sequence[str]) -> bool:
    import ast

    def under(name: str) -> bool:
        return any(name == r or name.startswith(r + ".") for r in registries)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(under(a.name) for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if under(node.module) or any(under(f"{node.module}.{a.name}") for a in node.names):
                return True
    return False


def security_named(root: Path, path: str) -> bool | None:
    """Whether test file *path* is one the security census names, or names the ``security``
    marker anywhere: under its folder, by a name prefix, one by one, or importing a registry,
    as ``tests/security_census.py`` holds them (read with ``ast``, never imported). None when
    the census or the file cannot be read, which a caller reads as security."""
    import ast

    try:
        census = ast.parse((root / CENSUS).read_text(encoding="utf-8"))
        source = (root / path).read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError):
        return None
    named: dict[str, Any] = {}
    for node in census.body:
        target: ast.expr
        value: ast.expr | None
        if isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        else:
            continue
        if isinstance(target, ast.Name) and value is not None:
            try:
                named[target.id] = ast.literal_eval(value)
            except ValueError:
                continue
    folder, prefixes = named.get("SECURITY_FOLDER"), named.get("NAME_PREFIXES")
    modules, registries = named.get("NAMED_MODULES"), named.get("REGISTRIES")
    if not (
        isinstance(folder, str)
        and isinstance(prefixes, dict)
        and isinstance(modules, dict)
        and isinstance(registries, dict)
    ):
        return None
    if path.startswith(f"tests/{folder}/") or path in modules:
        return True
    if any(path.rsplit("/", 1)[-1].startswith(prefix) for prefix in prefixes):
        return True
    return _registry_imports(tree, list(registries)) or bool(
        re.search(r"\bmark\.security\b", source)
    )


def one_order_red(
    results: Mapping[str, Mapping[str, str]],
    replay: Mapping[str, Any] | None,
    files: Mapping[str, str],
    root: Path,
) -> dict[str, Any] | None:
    """A red random-order shard's evidence when exactly one of its two seeds (*results*, each
    seed's JUnit results) failed, else None: that red is red, and nothing reads it as a flake.

    The evidence names the one test, and is ``accepted`` only when all of these hold; else
    ``why`` says which did not:
    - the red seed failed exactly that one test;
    - the other seed collected the same tests, and passed it (not skipped);
    - the replay of the red seed's failing worker's order (run-job's *replay*) is of that seed
      and passed it, :data:`REPLAY_PASSED`;
    - it is not security-marked: the replay says so, and the census names neither its file nor
      the marker in it (:func:`security_named`).
    Its file's tests that passed under the other seed are kept as one digest, which the release
    gate holds to the last green breadth's (:data:`PASSED_BY_FILE`)."""
    if len(results) != 2:
        return None
    failing = {
        seed: sorted(k for k, r in got.items() if r == "failed") for seed, got in results.items()
    }
    red = [seed for seed, failed in failing.items() if failed]
    if len(red) != 1:
        return None
    [failed_seed] = red
    [passed_seed] = [seed for seed in results if seed != failed_seed]
    counts = {seed: len(got) for seed, got in results.items()}
    evidence: dict[str, Any] = {
        "failed": {"seed": failed_seed, "outcome": "failed"},
        "passed": {"seed": passed_seed},
        "counts": counts,
        "accepted": False,
    }
    if len(failing[failed_seed]) != 1:
        evidence["why"] = f"{len(failing[failed_seed])} tests failed under seed {failed_seed}"
        return evidence
    [key] = failing[failed_seed]
    where = node_id(key, files)
    evidence["test"] = where[1] if where else key
    outcome = results[passed_seed].get(key, "not run")
    evidence["passed"]["outcome"] = outcome
    found: Mapping[str, Any] = replay if isinstance(replay, Mapping) else {}
    tests = [t for t in found.get("tests") or [] if isinstance(t, Mapping)]
    rerun = next((t for t in tests if where and t.get("test") == where[1]), None)
    evidence["rerun"] = {
        "seed": found.get("seed"),
        "worker": found.get("worker"),
        "outcome": (rerun or {}).get("outcome", "no replay"),
    }
    named = security_named(root, where[0]) if where else None
    evidence["security"] = named is not False
    if where is None:
        evidence["why"] = "its case names no test file of the shard"
    elif set(results[passed_seed]) != set(results[failed_seed]):
        evidence["why"] = "its two seeds did not collect the same tests"
    elif outcome != "passed":
        evidence["why"] = f"seed {passed_seed} did not pass it ({outcome})"
    elif evidence["rerun"]["seed"] != failed_seed or evidence["rerun"]["outcome"] != REPLAY_PASSED:
        evidence["why"] = f"its replay of seed {failed_seed}: {evidence['rerun']['outcome']}"
    elif evidence["security"]:
        evidence["why"] = "a security row is never a flake"
    else:
        passed = [
            k
            for k, r in results[passed_seed].items()
            if r == "passed" and (node_id(k, files) or ("",))[0] == where[0]
        ]
        evidence.update({"accepted": True, "file": where[0], "file_passed": _digest16(passed)})
    return evidence


def night_of(created_at: str) -> str:
    """The night a run belongs to: the date of the scheduled slot at or before its creation.

    A run's ``created_at`` is the same on every attempt, so a rerun keeps its run's night, and a
    dispatch before the next scheduled slot shares the night of the run it follows.
    """
    when = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    hour, minute = NIGHT_STARTS_UTC
    return (when - timedelta(hours=hour, minutes=minute)).date().isoformat()


# ── what breadth.yml runs ──────────────────────────────────────────────────────────────────────
#
# A record's legs are keyed ``<leg>/<shard>`` (``macos-26-3.12/4``); a leg is a platform and
# Python, and its issue lists its red shards. ``freshness`` writes :func:`previous`'s map, each
# shard reads it with :func:`decide` against its own runner's inputs, and ``report`` settles the
# legs, writes the record and keeps the issues (:func:`settle_record`, :func:`apply`).

#: The line an issue carries for each red it records: the inputs that red ran on.
MARKER = "breadth-inputs: "


def leg_of(key: str) -> str:
    return key.split("/", 1)[0]


class Source(Protocol):
    """Where earlier records come from: completed ``breadth.yml`` runs (:class:`GhSource`)."""

    def runs(self) -> list[int]:
        """Their run ids, newest first."""
        ...

    def artifacts(self, run_id: int) -> list[str]:
        """The run's artifact names, every attempt's, oldest first."""
        ...

    def record(self, run_id: int, name: str) -> bytes: ...


def _named(source: Source, run_id: int, record_digest: str) -> dict[str, Any]:
    name = artifact_name(record_digest)
    if name not in source.artifacts(run_id):
        raise Refused(f"run {run_id} has no {name}")
    return verify(source.record(run_id, name), record_digest)


def _executed(
    source: Source, key: str, entry: Mapping[str, Any], run_id: int, record_digest: str
) -> dict[str, Any] | None:
    """``entry``, or the entry it was carried from, with the run that executed it; None when
    a carried entry's origin cannot be read."""
    origin = entry.get("reused_from")
    if not origin:
        return {"entry": dict(entry), "run_id": run_id, "digest": record_digest}
    try:
        then = _named(source, int(origin["run_id"]), str(origin["digest"]))
    except (Refused, KeyError, TypeError, ValueError, subprocess.CalledProcessError, OSError):
        return None  # gone, expired or unreadable: the key is left out, so its shard runs
    executed = then["legs"].get(key)
    if not isinstance(executed, dict) or executed.get("reused_from"):
        return None
    return {"entry": executed, "run_id": int(origin["run_id"]), "digest": str(origin["digest"])}


def _records(source: Source, run_id: int) -> list[tuple[str, dict[str, Any]]] | None:
    """Every record a run holds, oldest attempt first, each verified under its digest; None when
    it holds none. Raises :class:`Refused` when any of them does not verify."""
    names = [n for n in source.artifacts(run_id) if n.startswith(PREFIX)]
    if not names:
        return None
    return [(n[len(PREFIX) :], verify(source.record(run_id, n), n[len(PREFIX) :])) for n in names]


def _red_inputs(entry: Mapping[str, Any]) -> str | None:
    """The inputs key of a measured red, else None."""
    if not measured(entry) or entry.get("result") != RED:
        return None
    inputs = entry.get("inputs")
    return inputs_key(inputs) if isinstance(inputs, Mapping) else None


def _pick(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """Of one run's measured results for a key, oldest attempt first: the last, unless it is a
    green on inputs an earlier attempt was red on. Then that red: a rerun never turns it green."""
    last = attempts[-1]
    if last["entry"].get("result") == GREEN:
        now = inputs_key(last["entry"].get("inputs") or {})
        for earlier in reversed(attempts[:-1]):
            if _red_inputs(earlier["entry"]) == now:
                return earlier
    return last


def previous(source: Source, *, limit: int = 30) -> tuple[dict[str, Any], str]:
    """On main: per leg key, the newest MEASURED result for it, from the run that executed it.

    The newest record names the keys. Every record a run holds is read (a rerun of failed jobs
    adds one per attempt), and a measured red beats a later attempt's green on the same inputs
    (:func:`_pick`). A key carried is followed once, to the record it names, verified under its
    own digest; a key whose origin cannot be read is left out, so its shard runs. A key whose
    newest entry measured nothing (a shard that wrote no entry, a green whose issue was unread)
    is looked for in older records, so a red is never hidden behind one.

    A run that holds no record (cancelled, or its report wrote none) is skipped. A newest record
    that does not verify raises :class:`Refused`, and every leg runs; an older one ends the
    search, and what is still unknown runs.
    """
    found: dict[str, Any] = {}
    pending: set[str] | None = None
    said = "no earlier record"
    for run_id in source.runs()[:limit]:
        try:
            records = _records(source, run_id)
        except Refused:
            if pending is None:
                raise
            break
        if records is None:
            continue
        if pending is None:
            pending = {key for _, record in records for key in record["legs"]}
            said = f"run {run_id}, record {records[-1][0]}"
        for key in sorted(pending):
            attempts: list[dict[str, Any]] = []
            lost = False
            for record_digest, record in records:
                entry = record["legs"].get(key)
                if not isinstance(entry, dict):
                    continue
                resolved = _executed(source, key, entry, run_id, record_digest)
                if resolved is None:
                    lost = True
                elif measured(resolved["entry"]):
                    attempts.append(resolved)
            if lost:
                pending.discard(key)  # its origin cannot be read: left out, so the shard runs
            elif attempts:
                found[key] = _pick(attempts)
                pending.discard(key)
        if not pending:
            break
    return found, said


def _attempt(stamped: Mapping[str, Any]) -> int:
    """The run attempt an entry or a record names; 0 when it names none (it predates the stamp)."""
    value = stamped.get("attempt")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _covers(records: Sequence[Mapping[str, Any]], attempts: range) -> bool:
    """Whether ``records`` hold a record of every attempt in ``attempts``, by their stamps."""
    return set(attempts) <= {_attempt(record) for record in records}


def _verdict() -> Any:
    """``verdict``, whose reader of a run's job list this shares: from this package, or from this
    file's folder when ``breadth.yml`` runs the file itself."""
    if __package__:
        from . import verdict
    else:
        import verdict  # type: ignore[import-not-found, no-redef]
    return verdict


def untaken(jobs: Sequence[Any]) -> frozenset[str]:
    """The gating keys no runner took on one attempt, by the attempt's own job list (each a
    ``verdict.JobRun``): their job was cancelled before any runner took it
    (``verdict.never_acquired``). The union check is one too when its job was skipped, as
    ``breadth.yml`` skips it, beside a shard it reads that no runner took."""
    verdict = _verdict()
    by_name = {job.name: job for job in jobs}
    found = {
        key
        for key in expected_keys()
        if leg_of(key) not in ADVISORY_LEGS
        and job_name(key) in by_name
        and verdict.never_acquired(by_name[job_name(key)])
    }
    union = by_name.get(job_name(f"{UNION}/1"))
    if (
        union is not None
        and union.conclusion == verdict.SKIPPED
        and verdict.never_acquired(replace(union, conclusion=verdict.CANCELLED))
        and any(leg_of(key) in UNION_READS for key in found)
    ):
        found.add(f"{UNION}/1")
    return frozenset(found)


def set_aside(lists: Mapping[int, Sequence[Any]]) -> frozenset[tuple[int, str]]:
    """Each attempt and gating key no runner took, from the run's job lists by attempt, each
    attempt by its own. Its red there is none (:func:`not_taken`): the shard ran nothing, and a
    red it measured on another attempt stands in that attempt's record."""
    return frozenset((attempt, key) for attempt, jobs in lists.items() for key in untaken(jobs))


def _wrote_nothing(record: Mapping[str, Any], entry: Mapping[str, Any]) -> bool:
    """Whether ``entry`` is a red its shard did not write on ``record``'s attempt: a ``missing``
    one, or an earlier attempt's entry, which :func:`against_jobs` marked ``shard_job``."""
    return bool(
        entry.get("missing") or (entry.get("shard_job") and _attempt(entry) < _attempt(record))
    )


def not_taken(
    record: Mapping[str, Any],
    key: str,
    entry: Mapping[str, Any],
    aside: frozenset[tuple[int, str]],
) -> bool:
    """Whether ``record``'s red ``entry`` for ``key`` is none: its shard wrote nothing on that
    attempt, and ``aside`` (:func:`set_aside`) shows that no runner took it there. The record
    alone never says so: a shard a runner took and lost leaves the same entry."""
    return _wrote_nothing(record, entry) and (_attempt(record), key) in aside


def unwritten_on(records: Sequence[Mapping[str, Any]], before: int) -> list[int]:
    """Each attempt before ``before`` on which a gating shard wrote nothing, by its record: the
    attempts whose job lists :func:`set_aside` reads."""
    return sorted(
        {
            _attempt(record)
            for record in records
            if 0 < _attempt(record) < before
            and any(
                isinstance(entry, Mapping)
                and leg_of(key) not in ADVISORY_LEGS
                and _wrote_nothing(record, entry)
                for key, entry in (record.get("legs") or {}).items()
            )
        }
    )


def within_run(
    entries: Mapping[str, dict[str, Any]],
    earlier: list[tuple[str, dict[str, Any]]] | None,
    attempt: int,
    aside: frozenset[tuple[int, str]] = frozenset(),
) -> dict[str, dict[str, Any]]:
    """Off main: this attempt's entries, kept red wherever an earlier attempt of the same run
    was red.

    "Re-run failed jobs" runs a red shard again, and nothing off main may turn that red green:
    a key red on any earlier attempt is red on this one, whatever its inputs, marked
    ``red_on_an_earlier_attempt``, but for an attempt no runner took it on, which ``aside`` names
    (:func:`not_taken`). Attempt N must find a record of each of attempts 1 to N-1,
    by the attempt each record names; without one, what that attempt measured is not known, so
    every key is red, marked ``earlier_attempt_unread``.
    """
    checked = {key: dict(entry) for key, entry in entries.items()}
    if attempt <= 1:
        return checked
    if earlier is None or not _covers([r for _, r in earlier], range(1, attempt)):
        for entry in checked.values():
            entry["result"], entry["earlier_attempt_unread"] = RED, True
        return checked
    reds = {
        key
        for _, record in earlier
        for key, entry in record["legs"].items()
        if isinstance(entry, Mapping)
        and entry.get("result") == RED
        and not not_taken(record, key, entry, aside)
    }
    for key in reds & set(checked):
        if checked[key].get("result") == GREEN:
            checked[key]["result"], checked[key]["red_on_an_earlier_attempt"] = RED, True
    return checked


def job_name(key: str) -> str:
    """The job name the shard of ``key`` runs under in ``breadth.yml``."""
    return JOB_PREFIX + key


def against_jobs(
    entries: Mapping[str, dict[str, Any]],
    jobs: Mapping[str, tuple[int, str]] | None,
) -> dict[str, dict[str, Any]]:
    """On a rerun: each entry checked against the attempt its shard job last ran in.

    A rerun's entries are the newest artifact of each name, across attempts, so a shard that
    wrote no entry in the attempt it last ran in is stood in for by an older one, and a red it
    measured is lost. ``jobs`` maps a job name to the attempt it last ran in and its conclusion
    there. A key is red, marked ``shard_job``, when its job is absent, did not succeed in the
    attempt it last ran in, or ran in a later attempt than its entry names. With ``jobs``
    unreadable (None), which entry stands for which attempt is not known, so every key is red.
    """
    checked = {key: dict(entry) for key, entry in entries.items()}
    for key, entry in checked.items():
        job = None if jobs is None else jobs.get(job_name(key))
        if job is None or job[1] != GREEN or _attempt(entry) < job[0]:
            entry["result"], entry["shard_job"] = RED, True
    return checked


def satisfies_release(
    records: Sequence[Mapping[str, Any]],
    *,
    run_attempt: int,
    aside: frozenset[tuple[int, str]] = frozenset(),
) -> bool:
    """Every record of one run, and the run's newest attempt (``run_attempt``, from the run
    itself, never from a record): a release accepts the run only when it holds a record of every
    attempt from 1 to ``run_attempt``, the record of ``run_attempt`` satisfies a release alone
    (:func:`satisfies_release_alone`), and no attempt recorded a red, but for an attempt no runner
    took the shard on, which ``aside`` names (:func:`not_taken`).

    An attempt that measured a red and then wrote no record (cancelled, a failed upload, still
    running) leaves a gap, so the run is refused rather than accepted on an older green.
    """
    if run_attempt < 1 or not _covers(records, range(1, run_attempt + 1)):
        return False
    newest = [record for record in records if _attempt(record) == run_attempt]
    if not all(satisfies_release_alone(record) for record in newest):
        return False
    return not any(
        isinstance(entry, Mapping)
        and entry.get("result") == RED
        and not not_taken(record, key, entry, aside)
        for record in records
        for key, entry in (record.get("legs") or {}).items()
    )


def decide(
    key: str, inputs: Mapping[str, Any], earlier: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The carried entry when ``key``'s shard may reuse its earlier result, else None (run it)."""
    found = earlier.get(key)
    if not isinstance(found, Mapping) or not reusable(leg_of(key), found.get("entry"), inputs):
        return None
    return carried(found["entry"], int(found["run_id"]), str(found["digest"]))


def executed(
    inputs: Mapping[str, Any],
    result: str,
    ran_at: str,
    attempt: int = 1,
    seeds: Sequence[str] = (),
) -> dict[str, Any]:
    """A shard's entry. ``seeds`` (the random-order leg's) sit beside its inputs, never in them:
    a red order is the tree's, so a green on other seeds is no changed input (:func:`settle`)."""
    if result not in (GREEN, RED):
        raise ValueError(f"not a result: {result!r}")
    entry = {"inputs": dict(inputs), "result": result, "ran_at": ran_at, "attempt": attempt}
    if seeds:
        entry["seeds"] = list(seeds)
    return entry


@dataclass(frozen=True)
class Action:
    leg: str
    action: str
    inputs: str
    red: tuple[str, ...]
    carried: bool
    #: The seeds a red shard's orders were drawn from (the random-order leg's entries carry
    #: them beside their inputs), so its issue names what reproduces it.
    seeds: tuple[str, ...] = ()


def settle_record(
    entries: Mapping[str, dict[str, Any]],
    open_red: Mapping[str, frozenset[str] | None],
    *,
    run_id: int,
    tree: str,
    unsettled: frozenset[str] = frozenset(),
    attempt: int = 1,
) -> tuple[dict[str, Any], list[Action]]:
    """The run's record and what each leg does to its issue.

    ``open_red`` maps a leg to every inputs key its open issue's reds ran on (None: no open
    issue). A leg every shard of which was carried changes no issue. A flake, a green on a
    red's very inputs, is recorded red on every shard that ran, marked ``flake``.

    A leg in ``unsettled`` is one whose issue could not be read, so whether a green is a flake
    is not known: each green shard that ran keeps its green, marked ``unsettled``. A lookup
    never makes a green red. That entry is not measured, so no later run carries it: the next
    run looks past it to the shard's last measured result. A red it measured stays a plain red,
    and opens or updates the issue.
    """
    legs: dict[str, dict[str, dict[str, Any]]] = {}
    for key, entry in entries.items():
        legs.setdefault(leg_of(key), {})[key] = dict(entry)
    record_legs: dict[str, Any] = {}
    actions: list[Action] = []
    for leg, shards in sorted(legs.items()):
        red = tuple(sorted(k for k, e in shards.items() if e.get("result") == RED))
        everything_carried = all(e.get("reused_from") for e in shards.values())
        inputs = {k: e.get("inputs") for k, e in sorted(shards.items())}
        key = inputs_key(inputs)
        if everything_carried:
            action = "none"
        elif leg in unsettled:
            ran_red = any(
                e.get("result") == RED and not e.get("reused_from") for e in shards.values()
            )
            action = "open" if ran_red else "none"
            for entry in shards.values():
                if not entry.get("reused_from") and entry.get("result") == GREEN:
                    entry["unsettled"] = True
        else:
            settled = settle(RED if red else GREEN, inputs, open_red.get(leg))
            action = settled.action
            if action == "flake":
                for entry in shards.values():
                    if not entry.get("reused_from"):
                        entry["result"], entry["flake"] = RED, True
        seeds = tuple(sorted({str(seed) for k in red for seed in shards[k].get("seeds") or ()}))
        actions.append(Action(leg, action, key, red, everything_carried, seeds))
        record_legs.update(shards)
    record = {
        "version": VERSION,
        "run_id": run_id,
        "attempt": attempt,
        "tree": tree,
        "legs": record_legs,
    }
    return record, actions


class Issues(Protocol):
    def find(self, title: str) -> tuple[int, str] | None:
        """The open issue with exactly this title: its number and all its text."""
        ...

    def create(self, title: str, body: str) -> None: ...

    def comment(self, number: int, body: str) -> None: ...

    def close(self, number: int, body: str) -> None: ...


def open_red_inputs(text: str) -> frozenset[str] | None:
    """Every inputs key the issue's recorded reds ran on, or None when it records none."""
    found = {line[len(MARKER) :].strip() for line in text.splitlines() if line.startswith(MARKER)}
    return frozenset(found) if found else None


class IssuesUnread(Exception):
    """The bot's leg issues could not be read, so whether a green is a fix or a flake is known
    for no leg. It is said once, for the whole run, never leg by leg."""


class Unwritten(Exception):
    """Some legs' issues could not be written. ``done`` is what was; ``failed`` names the rest."""

    def __init__(self, done: list[str], failed: list[str]) -> None:
        super().__init__("; ".join(failed))
        self.done, self.failed = done, failed


def apply(actions: list[Action], issues: Issues, *, run_url: str, record_digest: str) -> list[str]:
    """Open, update or close each leg's issue. Returns what was done, one line a leg.

    A leg whose issue cannot be written does not stop the legs after it: each is tried, and
    :class:`Unwritten` is raised at the end, naming every leg that failed. When the issues
    cannot be read (:class:`IssuesUnread`), no leg is tried, and the one error says why.
    """
    done: list[str] = []
    failed: list[str] = []
    for a in actions:
        if a.action == "none":
            continue
        try:
            _apply_one(a, issues, run_url=run_url, record_digest=record_digest)
        except IssuesUnread as exc:
            raise Unwritten(done, [f"no leg's issue was written: {exc}"]) from exc
        except (
            Exception
        ) as exc:  # noqa: BLE001 - any leg's failure is reported, none stops the rest
            failed.append(f"{a.leg}: {a.action} failed ({type(exc).__name__}: {exc})")
            continue
        done.append(f"{a.leg}: {a.action}")
    if failed:
        raise Unwritten(done, failed)
    return done


def _apply_one(a: Action, issues: Issues, *, run_url: str, record_digest: str) -> None:
    title = issue_title(a.leg)
    where = f"Run: {run_url}\nRecord: `{artifact_name(record_digest)}`\n"
    found = issues.find(title)
    if a.action in ("open", "update"):
        seeds = f"Seeds: {', '.join(f'`{s}`' for s in a.seeds)}\n" if a.seeds else ""
        body = (
            f"Red shards: {', '.join(f'`{k}`' for k in a.red)}\n{seeds}{where}"
            f"{MARKER}{a.inputs}\n"
        )
        if found is None:
            issues.create(title, f"`{a.leg}` is red in breadth.\n\n{body}")
        else:
            issues.comment(found[0], body)
    elif a.action == "flake" and found is not None:
        issues.comment(
            found[0],
            "Green on the inputs the red ran on: a flake. The record keeps the leg red, and "
            f"this stays open until a fix or a quarantine entry.\n{where}",
        )
    elif a.action == "close" and found is not None:
        issues.close(found[0], f"Green on changed inputs.\n{where}")


# ── the command line ───────────────────────────────────────────────────────────────────────────


class GhError(subprocess.CalledProcessError):
    """``gh`` exited non-zero. Its stderr is part of the message, so the log says why."""

    def __str__(self) -> str:
        said = " ".join(str(self.stderr or "").split())[-500:]
        return f"{super().__str__()} gh said: {said}" if said else super().__str__()


def _gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, errors="replace")
    if done.returncode != 0:
        raise GhError(done.returncode, ["gh", *args], done.stdout, done.stderr)
    return done.stdout


class GhSource:
    """Earlier completed runs on ``main``, newest first: the only runs whose results are reused.
    Off main nothing is reused, so nothing reads another ref's runs."""

    def __init__(self, repo: str, current_run: int) -> None:
        self.repo, self.current_run = repo, current_run

    def runs(self) -> list[int]:
        out = _gh(
            "api",
            f"repos/{self.repo}/actions/workflows/breadth.yml/runs"
            "?branch=main&status=completed&per_page=50",
            "--jq",
            ".workflow_runs[].id",
        )
        return [int(r) for r in out.split() if int(r) != self.current_run]

    def artifacts(self, run_id: int) -> list[str]:
        """Every attempt's unexpired artifacts, oldest first by id: the listing is paginated
        (one attempt uploads about 61, so a full rerun overflows a page) and in no set order."""
        out = _gh(
            "api",
            "--paginate",
            f"repos/{self.repo}/actions/runs/{run_id}/artifacts?per_page=100",
            "--jq",
            '.artifacts[] | select(.expired | not) | "\\(.id) \\(.name)"',
        )
        listed = [line.split(" ", 1) for line in out.splitlines() if " " in line]
        return [name for _, name in sorted(listed, key=lambda pair: int(pair[0]))]

    def record(self, run_id: int, name: str) -> bytes:
        with tempfile.TemporaryDirectory() as tmp:
            _gh("run", "download", str(run_id), "-R", self.repo, "--name", name, "--dir", tmp)
            return (Path(tmp) / "record.json").read_bytes()


#: The account the workflow token writes issues as. Only its issues and comments are read: on a
#: public repository anyone may comment, and a ``breadth-inputs:`` line from anyone else would
#: decide whether a green is a fix or a flake.
BOT = "github-actions[bot]"


def bot_text(issue: Mapping[str, Any], comments: list[Mapping[str, Any]]) -> str | None:
    """The issue's text written by :data:`BOT`, or None when someone else opened it."""
    if not _by_bot(issue.get("user")):
        return None
    texts = [str(issue.get("body") or "")]
    texts += [str(c.get("body") or "") for c in comments if _by_bot(c.get("user"))]
    return "\n".join(texts)


def _by_bot(user: object) -> bool:
    return isinstance(user, Mapping) and user.get("login") == BOT and user.get("type") == "Bot"


#: The size of each page of the one search :meth:`GhIssues.read` makes.
SEARCH_PAGE = 100


class GhIssues:
    def __init__(self, repo: str) -> None:
        self.repo = repo
        self._open: dict[str, tuple[int, str]] | None = None

    def read(self) -> dict[str, tuple[int, str]]:
        """Every open issue of the bot's titled as a leg's, by exact title: its number and the
        bot's text. One search, every page of it, then each such issue's comments, read once.
        Of two with one title, the older is the leg's.

        Raises :class:`IssuesUnread`, carrying gh's own words, when any of it cannot be read,
        GitHub says the results are incomplete, or the pages hold fewer issues than it counted.
        """
        if self._open is not None:
            return self._open
        query = urllib.parse.quote(
            f'repo:{self.repo} is:issue is:open author:app/github-actions in:title "breadth:"'
        )
        try:
            raw = _gh(
                "api", "--paginate", "--slurp", f"search/issues?q={query}&per_page={SEARCH_PAGE}"
            )
            pages = json.loads(raw or "[]")
            if (
                not isinstance(pages, list)
                or not pages
                or not all(isinstance(p, dict) for p in pages)
            ):
                raise ValueError("the search answered no page")
            if any(page.get("incomplete_results") is not False for page in pages):
                raise ValueError("GitHub says the search's results are incomplete")
            items = [item for page in pages for item in page.get("items") or []]
            if pages[0].get("total_count") != len(items):
                raise ValueError(
                    f"the search's pages hold {len(items)} of the "
                    f"{pages[0].get('total_count')} issues it counted"
                )
            found: dict[str, tuple[int, str]] = {}
            for issue in sorted(items, key=lambda item: int(item["number"])):
                title = issue.get("title")
                if not isinstance(title, str) or not title.startswith(TITLE_PREFIX):
                    continue
                if title in found or not _by_bot(issue.get("user")):
                    continue
                number = int(issue["number"])
                raw = _gh(
                    "api",
                    "--paginate",
                    "--slurp",
                    f"repos/{self.repo}/issues/{number}/comments?per_page=100",
                )
                comments = [c for page in json.loads(raw or "[]") for c in page]
                text = bot_text(issue, comments)
                if text is not None:
                    found[title] = (number, text)
        except (subprocess.CalledProcessError, OSError, ValueError, KeyError, TypeError) as exc:
            raise IssuesUnread(f"the bot's leg issues could not be read: {exc}") from exc
        self._open = found
        return found

    def find(self, title: str) -> tuple[int, str] | None:
        """The bot's open issue titled ``title``, from :meth:`read`'s one search."""
        return self.read().get(title)

    def create(self, title: str, body: str) -> None:
        _gh("issue", "create", "-R", self.repo, "--title", title, "--body", body)

    def comment(self, number: int, body: str) -> None:
        _gh("issue", "comment", str(number), "-R", self.repo, "--body", body)

    def close(self, number: int, body: str) -> None:
        _gh("issue", "close", str(number), "-R", self.repo, "--comment", body)


def _output(line: str) -> None:
    print(line)
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def _summary(text: str) -> None:
    print(text)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def _load(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write(path: str, value: Any) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, sort_keys=True, indent=1), encoding="utf-8")


#: How often a read a rerun's record rests on is tried, and the seconds between: a key written red
#: for want of one stays red on every later attempt.
_READ_TRIES = 3
_READ_PAUSE = 20

_T = TypeVar("_T")


def _again(read: Callable[[], _T]) -> _T | None:
    """What ``read`` answers, tried :data:`_READ_TRIES` times; None when it cannot be read."""
    for left in reversed(range(_READ_TRIES)):
        try:
            return read()
        except (subprocess.CalledProcessError, OSError, ValueError):
            if left:
                time.sleep(_READ_PAUSE)
    return None


def _own_records(repo: str, run_id: int) -> list[tuple[str, dict[str, Any]]] | None:
    """This run's earlier attempts' records (this attempt's is not uploaded yet); None when they
    cannot be read."""
    return _again(partial(_records, GhSource(repo, run_id), run_id))


def _run_attempt(row: Mapping[str, Any]) -> int:
    return int(row.get("run_attempt") or 0)


def ran_in(rows: Sequence[Mapping[str, Any]], attempt: int) -> dict[str, tuple[int, str]] | None:
    """Each job of a run's *attempt*, from ``jobs?filter=all``'s rows: name to (the attempt it
    last ran in, its conclusion there). None when the rows do not reach *attempt*, so every key
    reads red (:func:`against_jobs`).

    A rerun lists every job it did not repeat again under the new attempt, as a copy of the row
    it ran as: the same ``runner_name`` and ``started_at`` (release-rehearsal run 42367171391
    listed all 9 of its jobs under attempt 2, 7 of them copies of attempt 1's). So a job's newest
    row is held to the earliest row it copies, and a leg a rerun left alone keeps the attempt
    that wrote its entry. A row with no runner never ran, and copies nothing. A job *attempt*
    does not list is left out, and its key reads red: an older attempt's row never stands for
    it."""
    if not rows or max(_run_attempt(row) for row in rows) != attempt:
        return None
    by_name: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        by_name.setdefault(str(row.get("name")), []).append(row)
    jobs: dict[str, tuple[int, str]] = {}
    for name, listed in by_name.items():
        newest = max(listed, key=_run_attempt)
        if _run_attempt(newest) != attempt:
            continue
        last = attempt
        ran = (newest.get("runner_name"), newest.get("started_at"))
        if ran[0] not in (None, "", "null"):
            last = min(
                _run_attempt(row)
                for row in listed
                if (row.get("runner_name"), row.get("started_at")) == ran
            )
        jobs[name] = (last, str(newest.get("conclusion")))
    return jobs


def _jobs_ran_in(repo: str, run_id: int, attempt: int) -> dict[str, tuple[int, str]] | None:
    """Each of the run's jobs in *attempt*, as the attempt it last ran in left it: name to
    (attempt, conclusion), by :func:`ran_in` over every attempt's rows. ``filter=latest`` lists a
    job a rerun carried over under the newest attempt, so a leg that was not rerun read as rerun
    and its entry as stale. None when the jobs cannot be read."""
    out = _again(
        partial(
            _gh,
            "api",
            "--paginate",
            f"repos/{repo}/actions/runs/{run_id}/jobs?filter=all&per_page=100",
            "--jq",
            '.jobs[] | "\\(.run_attempt)\\t\\(.conclusion)\\t\\(.runner_name)\\t'
            '\\(.started_at)\\t\\(.name)"',
        )
    )
    if out is None:
        return None
    rows: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split("\t", 4)
        if len(parts) == 5 and parts[0].isdigit():
            listed_in, conclusion, runner, started, name = parts
            rows.append(
                {
                    "run_attempt": int(listed_in),
                    "conclusion": conclusion,
                    "runner_name": runner,
                    "started_at": started,
                    "name": name,
                }
            )
    return ran_in(rows, attempt)


def _job_lists(repo: str, run_id: int, attempts: Sequence[int]) -> dict[int, list[Any]]:
    """The run's own job list of each of ``attempts``, held by ``verdict.read_jobs``. One that
    cannot be read or relied on is left out, so every red of its attempt stands."""
    verdict = _verdict()

    def read(attempt: int) -> list[Any]:
        path = f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
        text = _gh("api", "--paginate", "--slurp", path)
        jobs: list[Any] = verdict.read_jobs(text, run_id=run_id, attempt=attempt)
        return jobs

    found = {attempt: _again(partial(read, attempt)) for attempt in attempts}
    return {attempt: jobs for attempt, jobs in found.items() if jobs is not None}


def orders_ran(results: Mapping[str, Mapping[str, str]]) -> str | None:
    """Why two seeded orders' JUnit results (*results*, by seed) don't show that both ran the
    shard's tests, or None when they do: each holds a test that ran, passed or failed, and both
    hold the same tests, since a seed only reorders what was collected. A collect-only order
    writes a report of no case, and an order that deselects its tests one of only skips."""
    for seed, got in results.items():
        if not any(r != "skipped" for r in got.values()):
            return f"seed {seed}'s order ran no test ({len(got)} in its report, none run)"
    first, second = results.values()
    if set(first) != set(second):
        apart = len(set(first) ^ set(second))
        return f"its two orders ran other tests ({apart} in one report and not the other)"
    return None


def _orders(args: argparse.Namespace, result: str) -> tuple[str, dict[str, Any]]:
    """``ran``'s reading of a random-order shard's two orders (two ``--seeds``): the entry's
    result, and its evidence, a red's :data:`ONE_ORDER` or a green's :data:`PASSED_BY_FILE`. A
    green step is a green entry only when both orders' reports show they ran the shard's tests
    (:func:`orders_ran`). A report or the shard's list that is not named or not read shows
    nothing, so the entry is red, :data:`ORDERS_NOT_RUN` saying why, and holds no evidence."""
    if len(args.seeds) != 2:
        return result, {}
    junits = (
        args.junit
        if args.junit is not None
        else os.environ.get("BREADTH_ORDER_REPORTS", "").split()
    )
    try:
        if len(junits) != 2 or not args.shard_list:
            raise Refused(
                f"{len(junits)} order reports and {'a' if args.shard_list else 'no'} shard list"
                " are named, not one report a seed and the list"
            )
        results = {
            seed: junit_results(Path(path).read_bytes())
            for seed, path in zip(args.seeds, junits, strict=True)
        }
        files = shard_files(Path(args.shard_list).read_text(encoding="utf-8"))
    except (OSError, Refused) as exc:
        why = f"its orders' reports were not read, so nothing shows they ran: {exc}"
        _summary(f"The shard is red: {why}")
        return RED, {ORDERS_NOT_RUN: why}
    not_run = orders_ran(results)
    if not_run is not None:
        _summary(f"The shard is red: {not_run}")
        return RED, {ORDERS_NOT_RUN: not_run}
    if result == GREEN:
        return GREEN, {PASSED_BY_FILE: passed_by_file(list(results.values()), files)}
    replay: Any = None
    if args.replay:
        try:
            replay = _load(args.replay)
        except (OSError, ValueError):
            replay = None
    evidence = one_order_red(results, replay, files, Path(args.root))
    return RED, {ONE_ORDER: evidence} if evidence is not None else {}


def _seeds(text: str) -> tuple[str, ...]:
    """``ran --seeds``: whole numbers, comma-separated, as ``--random-order-seed`` takes them."""
    seeds = tuple(text.split(","))
    if not all(re.fullmatch(r"[0-9]+", seed) for seed in seeds):
        raise argparse.ArgumentTypeError(f"not whole numbers, comma-separated: {text!r}")
    return seeds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("inputs", help="a shard's inputs, as its runner reports them")
    for name in ("tree", "image", "image-version", "arch", "python", "uv", "node"):
        p.add_argument(f"--{name}", required=True)
    p.add_argument("--external", action="append", default=[], metavar="NAME=VALUE")
    p.add_argument("--out", required=True)
    p = sub.add_parser("previous", help="the newest record on main, verified (freshness)")
    p.add_argument("--repo", required=True)
    p.add_argument("--run-id", type=int, required=True)
    p.add_argument("--ref", default=MAIN, help="GITHUB_REF, in full; off main, none is read")
    p.add_argument("--out", required=True)
    p = sub.add_parser("decide", help="whether a shard runs, or carries its earlier result")
    p.add_argument("--key", required=True)
    p.add_argument("--inputs", required=True)
    p.add_argument("--previous", required=True)
    p.add_argument("--ref", default=MAIN, help="GITHUB_REF, in full; off main, it runs")
    p.add_argument("--attempt", type=int, default=1, help="GITHUB_RUN_ATTEMPT")
    p.add_argument("--out", required=True)
    p = sub.add_parser("ran", help="the entry of a shard that ran")
    p.add_argument("--inputs", required=True)
    p.add_argument("--outcome", required=True, help="the test step's outcome")
    p.add_argument("--attempt", type=int, default=1, help="GITHUB_RUN_ATTEMPT")
    p.add_argument(
        "--seeds",
        type=_seeds,
        default=(),
        help="the seeds its orders were drawn from, comma-separated, kept beside its inputs",
    )
    # The random-order leg's evidence, from its step's env when not given here: its run: line is
    # one the contract holds token for token.
    p.add_argument(
        "--junit",
        action="append",
        default=None,
        help="each seed's JUnit report, in the seeds' order (default: $BREADTH_ORDER_REPORTS)",
    )
    p.add_argument(
        "--replay",
        default=os.environ.get("BREADTH_REPLAY") or None,
        help="run-job's replay of the shard's failed test, if it left one ($BREADTH_REPLAY)",
    )
    p.add_argument(
        "--shard-list",
        default=os.environ.get("BREADTH_SHARD_LIST") or None,
        help="the shard's test files, one a line ($BREADTH_SHARD_LIST)",
    )
    p.add_argument("--root", default=".", help="the checkout, where the security census is read")
    p.add_argument("--out", required=True)
    p = sub.add_parser("night", help="the night a run belongs to, from its creation time")
    p.add_argument("--created-at", required=True, help="the run's created_at, fixed on reruns")
    p = sub.add_parser("report", help="settle the legs and write the run's record")
    p.add_argument("--repo", required=True)
    p.add_argument("--legs", required=True, help="the folder of every shard's entry")
    p.add_argument("--run-id", type=int, required=True)
    p.add_argument("--tree", required=True)
    p.add_argument("--record", required=True)
    p.add_argument("--actions", required=True)
    p.add_argument("--ref", default=MAIN, help="GITHUB_REF, in full")
    p.add_argument("--attempt", type=int, default=1, help="GITHUB_RUN_ATTEMPT")
    p = sub.add_parser("issues", help="open, update or close the leg issues")
    p.add_argument("--repo", required=True)
    p.add_argument("--actions", required=True)
    p.add_argument("--run-url", required=True)
    p.add_argument("--digest", required=True)
    args = parser.parse_args(argv)

    if args.command == "inputs":
        external = dict(item.split("=", 1) for item in args.external)
        _write(
            args.out,
            {
                "tree": args.tree,
                "image": args.image,
                "image_version": args.image_version,
                "arch": args.arch,
                "python": args.python,
                "uv": args.uv,
                "node": args.node,
                "external": external,
            },
        )
    elif args.command == "previous":
        found: dict[str, Any] = {}
        if args.ref != MAIN:
            # Off main nothing is reused: no earlier run is read, and every leg executes.
            said = f"none read: on {args.ref} nothing is reused, so every leg runs"
        else:
            try:
                found, said = previous(GhSource(args.repo, args.run_id))
            except (Refused, subprocess.CalledProcessError, OSError, ValueError) as exc:
                found, said = {}, f"refused or unreadable, so every leg runs: {exc}"
        _write(args.out, found)
        _summary(f"### breadth freshness\n\nEarlier record: {said}. {len(found)} shard(s) known.")
    elif args.command == "decide":
        earlier: Any = {}
        if args.ref != MAIN:
            _summary(f"`{args.key}`: on {args.ref} nothing is reused, so it runs.")
        else:
            try:
                earlier = _load(args.previous)
            except (OSError, ValueError) as exc:  # freshness failed, or this shard's download did
                _summary(f"`{args.key}`: no earlier results ({exc}), so it runs.")
        entry = decide(args.key, _load(args.inputs), earlier if isinstance(earlier, dict) else {})
        if entry is None:
            _output("run=true")
        else:
            # Carried in this attempt: the stamp is the attempt that carried it, not the
            # attempt of the run it came from, which `reused_from` names.
            entry["attempt"] = args.attempt
            _write(args.out, entry)
            origin = entry["reused_from"]
            _summary(
                f"`{args.key}`: inputs match run {origin['run_id']}'s record "
                f"`{artifact_name(origin['digest'])}`, so its {entry['result']} is carried."
            )
            _output("run=false")
    elif args.command == "ran":
        result, evidence = _orders(args, GREEN if args.outcome == GREEN else RED)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        entry = executed(_load(args.inputs), result, now, args.attempt, args.seeds)
        entry.update(evidence)
        _write(args.out, entry)
    elif args.command == "night":
        _output(f"night={night_of(args.created_at)}")
    elif args.command == "report":
        entries = {
            path.stem.replace("__", "/"): _load(str(path))
            for path in sorted(Path(args.legs).rglob("*.json"))
        }
        entries = fill_missing(entries)
        on_main = args.ref == MAIN
        earlier_records: list[tuple[str, dict[str, Any]]] | None = []
        aside: frozenset[tuple[int, str]] = frozenset()
        if args.attempt > 1:
            # A rerun's entries are the newest of each name, across attempts: a shard that
            # wrote none in the attempt it last ran in is stood in for by an older one. Each key
            # is held to the attempt its shard job last ran in.
            jobs = _jobs_ran_in(args.repo, args.run_id, args.attempt)
            entries = against_jobs(entries, jobs)
            _summary(
                f"Attempt {args.attempt}: "
                + (
                    "the run's jobs could not be read, or do not reach this attempt."
                    if jobs is None
                    else f"{len(jobs)} jobs."
                )
            )
        if not on_main and args.attempt > 1:
            # Off main no issue holds a red: a key red on any earlier attempt of this run stays
            # red, whatever its inputs, unless no runner took it there, and a missing earlier record
            # makes every key red.
            earlier_records = _own_records(args.repo, args.run_id)
            unwritten = unwritten_on([r for _, r in earlier_records or []], args.attempt)
            aside = set_aside(_job_lists(args.repo, args.run_id, unwritten))
            entries = within_run(entries, earlier_records, args.attempt, aside)
            named = sorted({_attempt(r) for _, r in earlier_records or []})
            _summary(f"Attempt {args.attempt}: earlier records of attempts {named or 'none'}.")
            if aside:
                waited = ", ".join(f"`{key}` on attempt {n}" for n, key in sorted(aside))
                _summary(f"Not run for want of a runner, so no red: {waited}.")
        issues = GhIssues(args.repo)
        open_red: dict[str, frozenset[str] | None] = {}
        unread: IssuesUnread | None = None
        all_legs = frozenset(leg_of(k) for k in entries)
        # Off main no issue is written, and main's issues say nothing of what this dispatch
        # measured: none is read, so the record is what the dispatch measured.
        if on_main:
            try:
                issues.read()
            except IssuesUnread as exc:
                # Whether a green is a flake is known for no leg: every green keeps its green,
                # marked `unsettled`, which no later run carries; a red it measured stays a red.
                unread = exc
            else:
                for leg in sorted(all_legs):
                    found_issue = issues.find(issue_title(leg))
                    open_red[leg] = open_red_inputs(found_issue[1]) if found_issue else None
        record, actions = settle_record(
            entries,
            open_red,
            run_id=args.run_id,
            tree=args.tree,
            unsettled=all_legs if unread is not None else frozenset(),
            attempt=args.attempt,
        )
        data = canonical(record)
        Path(args.record).parent.mkdir(parents=True, exist_ok=True)
        Path(args.record).write_bytes(data)
        _write(args.actions, [a.__dict__ for a in actions])
        record_digest = digest(data)
        # Every attempt's record of this run: off main a release refuses any red among them.
        attempts = [r for _, r in earlier_records or []] + [record]
        satisfies = satisfies_release(attempts, run_attempt=args.attempt, aside=aside)
        lines = [f"- `{a.leg}`: {a.action}{' (carried)' if a.carried else ''}" for a in actions]
        _summary(
            f"### breadth evidence\n\nRecord `{artifact_name(record_digest)}`, sha256 "
            f"`{record_digest}`. Satisfies a release on its own: "
            f"{'yes' if satisfies else 'no'}.\n\n" + "\n".join(lines)
        )
        _output(f"digest={record_digest}")
        if unread is not None:
            # The record is kept (its upload runs whatever this step concluded), and this step
            # fails once, for the whole run: no leg is red for it, and no issue is touched.
            _summary(
                f"### breadth issues unread\n\n{unread}. The record keeps what each shard "
                "measured, with every green marked `unsettled` so no later run carries it, and "
                "no leg's issue is opened, updated or closed."
            )
            return 1
    elif args.command == "issues":
        acts = [
            Action(**{**a, "red": tuple(a["red"]), "seeds": tuple(a.get("seeds", ()))})
            for a in _load(args.actions)
        ]
        try:
            done = apply(acts, GhIssues(args.repo), run_url=args.run_url, record_digest=args.digest)
        except Unwritten as exc:
            for line in exc.done:
                print(line)
            _summary(
                "### breadth issues\n\nNot written:\n" + "\n".join(f"- {f}" for f in exc.failed)
            )
            return 1
        for line in done:
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
