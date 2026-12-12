"""A release that asked for an Android APK stops, before anything publishes, when it has none.

v0.4.3's signing job read its key as empty (its call chain passed none), said so in a notice, and
went on green, and the manifest staged the release without its app, so the run reached the
``release`` approval with nothing red. Now:

- ``sign`` (android-apk.yml), which runs only when it was asked to sign, fails red when the key
  does not arrive: both secrets and the certificate variable; and when the variable names any
  certificate but the pinned release key's, since no installed app takes an update of another key;
- the manifest's staging step (release-artifacts.yml) fails when the release asked for an APK
  (a ``v*`` tag with ``ANDROID_APK`` on, the android call's own ``sign`` expression) and no signed
  APK, checksum and SBOM arrived. Its job failing fails ``artifacts``, which every publishing job
  needs, so nothing publishes and no approval is asked.

Each step's own ``run:`` is run here, as the runner runs it (``bash -e``), on a planted folder.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import source_index
import yaml

WORKFLOWS = source_index.REPO / ".github" / "workflows"
VERSION = "0.4.4"


def _step(workflow: str, job: str, name: str) -> dict:
    data = yaml.safe_load(source_index.text(WORKFLOWS / workflow))
    steps = data["jobs"][job]["steps"]
    (step,) = [s for s in steps if s.get("name") == name]
    return step


def _run(script: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "TMPDIR", "LANG")}
    return subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=cwd,
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


# ── sign: a key that does not arrive is red ────────────────────────────────────────────────────


#: The release key's certificate as keytool prints it, which the variable holds.
RELEASE_CERT = (
    "3E:82:42:33:48:1B:CA:AB:89:00:4B:A0:50:F7:CE:5A"
    ":B9:8E:B9:13:C9:D4:4A:69:CC:29:2F:EC:0E:B8:3A:B2"
)


def _key_step(tmp_path: Path, keystore: str, password: bool, cert: str):
    step = _step("android-apk.yml", "sign", "The release key, or no APK")
    out = tmp_path / "output"
    out.write_text("", encoding="utf-8")
    env = {
        "KEYSTORE_B64": keystore,
        "HAS_PASSWORD": "true" if password else "false",
        "CERT_SHA256": cert,
        "PINNED_CERT_SHA256": step["env"]["PINNED_CERT_SHA256"],
        "GITHUB_OUTPUT": str(out),
        "RUNNER_TEMP": str(tmp_path),
    }
    return _run(step["run"], env, tmp_path), out.read_text(encoding="utf-8")


def test_a_sign_job_whose_key_does_not_arrive_fails(tmp_path: Path) -> None:
    for keystore, password, cert in (
        ("", False, RELEASE_CERT),
        ("", True, RELEASE_CERT),
        ("QUJD", False, RELEASE_CERT),
        ("QUJD", True, ""),
    ):
        proc, output = _key_step(tmp_path, keystore, password, cert)
        assert proc.returncode != 0, (keystore, password, cert)
        assert "::error title=No Android APK::" in proc.stdout, proc.stdout
        assert "key=none" in output
        assert not (tmp_path / "release.keystore").exists()


def test_a_sign_job_whose_key_arrives_goes_on_to_sign(tmp_path: Path) -> None:
    proc, output = _key_step(tmp_path, "QUJD", True, RELEASE_CERT)  # base64 of ABC
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "key=held" in output
    assert (tmp_path / "release.keystore").read_bytes() == b"ABC"


def test_a_sign_job_told_of_another_certificate_signs_nothing(tmp_path: Path) -> None:
    """Android takes an update only from the key that signed the installed app, so a variable
    naming any other certificate, a new key's or a debug one's, stops the job before the key
    is written."""
    other = "6F:9E:8F:DB:78:22:3A:78:E0:86:45:CB:27:10:BA:EA:4E:8A:20:C7:B4:CE:9E:00:58:7E:D4:D1"
    for cert in (other, RELEASE_CERT[:-3], RELEASE_CERT + ":00"):
        proc, output = _key_step(tmp_path, "QUJD", True, cert)
        assert proc.returncode != 0, cert
        assert "not the release key's 3e824233" in proc.stdout, proc.stdout
        assert "key=none" in output and "key=held" not in output
        assert not (tmp_path / "release.keystore").exists()


# ── the manifest: a release that asked for an APK and has none stops ───────────────────────────


def _artifacts(root: Path, *, apk: bool, sbom: bool = True) -> Path:
    a = root / "artifacts"
    files = {
        "dist": [f"personalclaw-{VERSION}-py3-none-any.whl", f"personalclaw-{VERSION}.tar.gz"],
        "dist-client": [
            f"personalclaw_client-{VERSION}-py3-none-any.whl",
            f"personalclaw_client-{VERSION}.tar.gz",
        ],
        "desktop-linux": [
            f"PersonalClaw-{VERSION}.AppImage",
            f"personalclaw-desktop_{VERSION}_amd64.deb",
        ],
        "desktop-mac-arm64": [f"PersonalClaw-{VERSION}-arm64.dmg"],
        "desktop-mac-x64": [f"PersonalClaw-{VERSION}-x64.dmg"],
        "wheel-sbom": ["personalclaw-wheel.spdx.json"],
        "image-sbom-gateway": ["personalclaw-gateway-amd64.spdx.json"],
        "image-sbom-web": ["personalclaw-web-amd64.spdx.json"],
        "image-index-gateway": ["gateway.index.json"],
        "image-index-web": ["web.index.json"],
        "build-record-build": ["build.json"],
    }
    if apk:
        files["android-apk"] = [f"PersonalClaw-{VERSION}.apk", f"PersonalClaw-{VERSION}.apk.sha256"]
        if sbom:
            files["android-apk"].append(f"personalclaw-android-{VERSION}.spdx.json")
    for folder, names in files.items():
        (a / folder).mkdir(parents=True)
        for name in names:
            (a / folder / name).write_text(name, encoding="utf-8")
    return root


def _stage(tmp_path: Path, *, apk: str, required: str, signed_files: bool = False, sbom=True):
    step = _step("release-artifacts.yml", "manifest", "Stage the release's files")
    work = _artifacts(tmp_path, apk=signed_files, sbom=sbom)
    env = {
        "VERSION": VERSION,
        "ANDROID_APK": apk,
        "APK_REQUIRED": required,
        "RUNNER_TEMP": str(work),
    }
    return _run(step["run"], env, work)


def test_a_release_that_asked_for_an_apk_and_has_none_stops(tmp_path: Path) -> None:
    proc = _stage(tmp_path, apk="", required="true")
    assert proc.returncode != 0, proc.stdout
    assert "ANDROID_APK is on for this release, but no signed APK" in proc.stdout, proc.stdout


def test_a_run_that_asked_for_no_apk_goes_on_without_one(tmp_path: Path) -> None:
    """A rehearsal, a branch dispatch, or a release before ANDROID_APK is on."""
    proc = _stage(tmp_path, apk="", required="false")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::notice title=No Android APK::" in proc.stdout
    assert not list((tmp_path / "staged").glob("*.apk"))


def test_a_staging_run_told_nothing_about_the_apk_stops(tmp_path: Path) -> None:
    """The step's env always sets APK_REQUIRED, and its script reads it under `set -u`: a run
    without it stops, so a dropped line can never read as a release that asked for no APK."""
    step = _step("release-artifacts.yml", "manifest", "Stage the release's files")
    work = _artifacts(tmp_path, apk=False)
    env = {"VERSION": VERSION, "ANDROID_APK": "", "RUNNER_TEMP": str(work)}
    proc = _run(step["run"], env, work)
    assert proc.returncode != 0, proc.stdout
    assert "APK_REQUIRED" in proc.stderr, proc.stderr


def test_a_signed_apk_is_staged_with_its_checksum_and_sbom(tmp_path: Path) -> None:
    proc = _stage(tmp_path, apk="signed", required="true", signed_files=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    staged = {p.name for p in (tmp_path / "staged").iterdir()}
    assert {
        f"PersonalClaw-{VERSION}.apk",
        f"PersonalClaw-{VERSION}.apk.sha256",
        f"personalclaw-android-{VERSION}.spdx.json",
    } <= staged


def test_a_signed_apk_without_its_sbom_stops(tmp_path: Path) -> None:
    proc = _stage(tmp_path, apk="signed", required="true", signed_files=True, sbom=False)
    assert proc.returncode != 0, proc.stdout


def test_the_manifest_asks_for_an_apk_exactly_as_the_android_call_asks_to_sign() -> None:
    """The staging step's APK_REQUIRED is the android call's own `sign` expression, so the two
    cannot drift: a release that signs is the release that requires the APK."""
    data = yaml.safe_load(source_index.text(WORKFLOWS / "release-artifacts.yml"))
    sign = data["jobs"]["android"]["with"]["sign"]
    required = _step("release-artifacts.yml", "manifest", "Stage the release's files")["env"]
    assert required["APK_REQUIRED"] == sign
