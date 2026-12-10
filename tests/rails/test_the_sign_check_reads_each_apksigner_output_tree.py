"""The APK sign check reads the signer from each apksigner's output, and every rehearsal runs it.

v0.4.4's release was the check's first run. The runner's newest build-tools, 37.0.0, prints a
signer as ``V3.0 Signer: certificate SHA-256 digest: ...`` where 35.0.0 printed ``Signer #1
certificate SHA-256 digest: ...``, and the check, which read only the second form, counted no
signer and refused an APK the release key had signed. Now:

- ``sign`` (android-apk.yml) finds the one signer's certificate SHA-256 whatever label apksigner
  gives it, requires ``Number of signers: 1`` and that one certificate, the one CERT_SHA256 names,
  and prints what apksigner said, so a failure shows its input;
- ``sign-rehearsal`` runs off a ``v*`` tag, with a throwaway key it makes and no environment or
  secret, and its signing run is ``sign``'s own up to the zip check, line for line, so a rehearsal
  meets the runner's apksigner before a release does.

The fixtures are ``apksigner verify --verbose --print-certs`` as build-tools 35.0.0 and 37.0.0
printed it for the v0.4.4 unsigned APK signed with a throwaway key: certificate digests and a DN,
no secret. Each case runs the step's own ``run:`` as the runner runs it (``bash -e``), with an
apksigner that signs by copying and verifies by printing a fixture.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest
import source_index
import yaml

pytestmark = pytest.mark.quick

WORKFLOW = source_index.REPO / ".github" / "workflows" / "android-apk.yml"
FIXTURES = source_index.REPO / "tests" / "fixtures" / "apksigner"
VERSION = "0.4.5"
#: The throwaway certificates' SHA-256, as keytool printed them beside each fixture's signing.
CERT_35 = (
    "6F:9E:8F:DB:78:22:3A:78:E0:86:45:CB:27:10:BA:EA"
    ":4E:8A:20:C7:B4:CE:9E:00:58:7E:D4:D1:52:3E:1C:4F"
)
CERT_37 = (
    "3E:1A:81:D7:72:0B:5F:C2:C6:EA:FE:D2:1A:FD:96:20"
    ":99:75:D7:59:31:B3:7A:B2:76:8E:D0:B5:81:27:60:56"
)
#: An apksigner that signs by copying its input and verifies by printing $FIXTURE.
APKSIGNER = """#!/bin/sh
case "$1" in
  sign)
    shift
    while [ $# -gt 0 ]; do
      case "$1" in
        --out) out=$2; shift 2 ;;
        --*) shift 2 ;;
        *) in=$1; shift ;;
      esac
    done
    cp "$in" "$out" ;;
  verify) cat "$FIXTURE" ;;
  version) echo 0.9 ;;
  *) exit 2 ;;
esac
"""


def _jobs() -> dict:
    return yaml.safe_load(source_index.text(WORKFLOW))["jobs"]


def _signing_run(job: str) -> str:
    (step,) = [s for s in _jobs()[job]["steps"] if s.get("id") == "signed"]
    return step["run"]


def _sign(tmp_path: Path, output: str, cert: str) -> subprocess.CompletedProcess[str]:
    """The rehearsal's signing run, on *output* as apksigner's verify output and *cert* as the
    certificate to hold it to."""
    tools = tmp_path / "sdk" / "build-tools" / "37.0.0"
    tools.mkdir(parents=True)
    signer = tools / "apksigner"
    signer.write_text(APKSIGNER, encoding="utf-8")
    signer.chmod(signer.stat().st_mode | stat.S_IXUSR)
    unsigned = tmp_path / "temp" / "unsigned" / f"PersonalClaw-{VERSION}-unsigned.apk"
    unsigned.parent.mkdir(parents=True)
    with zipfile.ZipFile(unsigned, "w") as z:
        z.writestr("AndroidManifest.xml", b"manifest")
    fixture = tmp_path / "verify-output.txt"
    fixture.write_text(output, encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    base = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "TMPDIR", "LANG")}
    env = {
        "ANDROID_HOME": str(tmp_path / "sdk"),
        "RUNNER_TEMP": str(tmp_path / "temp"),
        "KEYSTORE_PASSWORD": "unused",
        "CERT_SHA256": cert,
        "VERSION": VERSION,
        "FIXTURE": str(fixture),
    }
    return subprocess.run(
        ["bash", "-e", "-c", _signing_run("sign-rehearsal")],
        cwd=work,
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _fixture(version: str) -> str:
    return (FIXTURES / f"print-certs-{version}.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize(("version", "cert"), [("35.0.0", CERT_35), ("37.0.0", CERT_37)])
def test_a_signer_is_read_from_each_apksigners_output(tmp_path: Path, version: str, cert: str):
    proc = _sign(tmp_path, _fixture(version), cert)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # What apksigner said is in the log, so a failure shows its input.
    assert "Number of signers: 1" in proc.stdout


def test_another_certificate_is_refused(tmp_path: Path) -> None:
    proc = _sign(tmp_path, _fixture("37.0.0"), CERT_35)
    assert proc.returncode != 0
    want = CERT_35.replace(":", "").lower()
    assert f"not the release key's {want} alone: no APK" in proc.stdout, proc.stdout


@pytest.mark.parametrize(
    "case",
    ["a second certificate", "two signers counted", "no count", "no certificate digest"],
)
def test_anything_but_one_signer_is_refused(tmp_path: Path, case: str) -> None:
    lines = _fixture("37.0.0").splitlines()
    if case == "a second certificate":
        # The 35.0.0 run's signer line, beside 37.0.0's: two certificates.
        lines += [s for s in _fixture("35.0.0").splitlines() if "certificate SHA-256" in s]
    elif case == "two signers counted":
        lines = [s.replace("Number of signers: 1", "Number of signers: 2") for s in lines]
    elif case == "no count":
        lines = [s for s in lines if not s.startswith("Number of signers:")]
    else:
        lines = [s for s in lines if "certificate SHA-256 digest" not in s]
    proc = _sign(tmp_path, "\n".join(lines) + "\n", CERT_37)
    assert proc.returncode != 0, case
    assert "::error::" in proc.stdout and ": no APK" in proc.stdout, proc.stdout


def test_a_debug_certificate_is_refused(tmp_path: Path) -> None:
    output = _fixture("37.0.0").replace("CN=PersonalClaw throwaway", "CN=Android Debug,O=Android")
    proc = _sign(tmp_path, output, CERT_37)
    assert proc.returncode != 0
    assert "signed by a debug certificate: no APK" in proc.stdout, proc.stdout


def test_the_rehearsal_signs_and_checks_as_the_release_does() -> None:
    rehearsal = _signing_run("sign-rehearsal")
    assert _signing_run("sign").startswith(rehearsal)
    for held in ('apksigner" sign', "--print-certs", "$CERT_SHA256", "CN=Android Debug", "zipfile"):
        assert held in rehearsal, held


def test_the_rehearsal_signs_off_a_tag_with_a_key_of_its_own_and_uploads_nothing() -> None:
    job = _jobs()["sign-rehearsal"]
    assert job["if"] == (
        "${{ !startsWith(github.ref, 'refs/tags/v') && needs.build.outputs.unsigned == 'built' }}"
    )
    assert "environment" not in job
    assert "secrets." not in json.dumps(job)
    steps = job["steps"]
    assert not [s for s in steps if "upload-artifact" in str(s.get("uses", ""))]
    (removed,) = [s for s in steps if 'rm -f "$RUNNER_TEMP/release.keystore"' in str(s.get("run"))]
    assert removed.get("if") == "always()"
    (made,) = [s for s in steps if s.get("id") == "key"]
    assert "keytool" in made["run"] and "::add-mask::" in made["run"]
