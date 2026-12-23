# closest: tests/rails/test_a_release_asked_for_an_apk_stops_without_one_tree.py; not extended
# because it plants only staged files, and these steps read APKs with gh, aapt2 and apksigner
"""A release's APK installs as an update over the app a phone already has.

Android updates an installed app only with an APK signed by the same key, with a larger
versionCode. A build made from a checkout carries its machine's key, so one that took the
release's id would block every later release on that phone until it was uninstalled. Now:

- every Android build is a dev build, ``.dev`` on the release's id and `` Dev`` on its name, until
  the release stamp gives it the release identity (``mobile/scripts/androidDevIdentity.mjs``,
  ``scripts/stamp_android.py``; ``tests/test_mobile_shell.py`` runs the two in turn);
- the build job reads the APK it made for the release's app, at the release's version, not
  debuggable, and with a manifest that turns cleartext traffic off and sets no network security
  config, on every rehearsal too;
- ``sign`` pins the release key's certificate
  (``test_a_release_asked_for_an_apk_stops_without_one``), and
  ``scripts/check_android_release.py`` pins the same digest;
- the release manifest, before anything publishes, reads the staged APK for that app and version,
  one signer and the pinned key, then the APK of the highest release below this one that
  published one: the same app id, a lower versionCode, and the pinned key on it too. A higher
  release (a back-patch cut after a later line) is passed over with a warning, and a release
  after 0.4.5, the first to publish an APK, that finds none below it stops.

Each step's own ``run:`` is run here, as the runner runs it (``bash -e``), in a planted checkout
holding the scripts it runs, with ``gh``, ``aapt2`` and ``apksigner`` that print what v0.4.5's
published APK printed (aapt2 and apksigner of build-tools 35.0.0, cut to the lines read), for the
bytes of the APK they are given, and refuse any other way of being called.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import source_index
import yaml

pytestmark = pytest.mark.quick

WORKFLOWS = source_index.REPO / ".github" / "workflows"
CHECK = source_index.REPO / "scripts" / "check_android_release.py"
PINNED = "3e824233481bcaab89004ba050f7ce5ab98eb913c9d44a69cc292fec0eb83ab2"
BADGING = """\
package: name='dev.personalclaw.companion' versionCode='{code}' versionName='{version}' \
platformBuildVersionName='16'
application-label:'{name}'
application: label='{name}' icon='res/BW.xml'
"""
#: The built manifest as ``aapt2 dump xmltree --file AndroidManifest.xml`` prints it, cut to the
#: lines around the ``<application>`` whose attributes the check reads.
MANIFEST = """\
N: android=http://schemas.android.com/apk/res/android (line=2)
  E: manifest (line=2)
    A: package="dev.personalclaw.companion" (Raw: "dev.personalclaw.companion")
      E: application (line=25)
        A: http://schemas.android.com/apk/res/android:allowBackup(0x01010280)=true
        A: http://schemas.android.com/apk/res/android:usesCleartextTraffic(0x010104ec)=false
          E: activity (line=34)
"""
_OFF = "usesCleartextTraffic(0x010104ec)=false"
#: One that allows cleartext traffic, and one that says nothing of it, as the app's did before.
CLEARTEXT = MANIFEST.replace(_OFF, _OFF.replace("=false", "=true"))
UNSET = "".join(line for line in MANIFEST.splitlines(keepends=True) if _OFF not in line)
CERTS = """\
Verifies
Number of signers: 1
Signer #1 certificate DN: CN=PersonalClaw
Signer #1 certificate SHA-256 digest: {cert}
"""


def _step(workflow: str, job: str, name: str) -> tuple[int, dict]:
    steps = yaml.safe_load(source_index.text(WORKFLOWS / workflow))["jobs"][job]["steps"]
    (found,) = [(i, s) for i, s in enumerate(steps) if s.get("name") == name]
    return found


def _badging(version: str, code: int, name: str = "PersonalClaw") -> str:
    return BADGING.format(version=version, code=code, name=name)


def _checkout(tmp_path: Path) -> Path:
    """The files of the checkout the steps run: the check, the stamp it loads, the config."""
    work = tmp_path / "work"
    for rel in (
        "scripts/check_android_release.py",
        "scripts/stamp_android.py",
        "mobile/capacitor.config.json",
    ):
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_index.REPO / rel, work / rel)
    return work


#: The write forms of ``gh api``, each of which the fake ``gh`` refuses (exit 3).
GH_WRITES = (
    ["-X", "POST"],
    ["-XPOST"],
    ["--method", "PATCH"],
    ["--method=DELETE"],
    ["-f", "k=v"],
    ["-fk=v"],
    ["-F", "k=v"],
    ["--field", "k=v"],
    ["--field=k=v"],
    ["--raw-field", "k=v"],
    ["--input", "body.json"],
    ["--input=body.json"],
)


def _bin(tmp_path: Path) -> dict[str, str]:
    """``gh``, and a build-tools folder with ``aapt2`` and ``apksigner``. Each tool prints the
    recorded output for the bytes of the APK it is given, ``$OUT/<tool>/<those bytes>``: every
    planted APK holds its own file name, so a step that read the wrong file, or downloaded the
    wrong asset under the right name, reads the wrong output. Each also fails unless asked the
    way the check asks (``dump badging``, and ``dump xmltree --file AndroidManifest.xml``, whose
    output is ``$OUT/aapt2-manifest/<those bytes>``; ``verify`` with ``--print-certs``)."""
    sdk = tmp_path / "sdk" / "build-tools" / "35.0.0"
    sdk.mkdir(parents=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    read = 'for a in "$@"; do last="$a"; done\nkey=$(cat "$last")\n'
    aapt2 = (
        "#!/bin/sh\n"
        'if [ "$1 $2" = "dump badging" ]; then dir=aapt2\n'
        'elif [ "$1 $2 $3 $4" = "dump xmltree --file AndroidManifest.xml" ]; then\n'
        "  dir=aapt2-manifest\n"
        "else exit 6; fi\n"
        f'{read}cat "$OUT/$dir/$key"\n'
    )
    apksigner = (
        "#!/bin/sh\n"
        '[ "$1" = verify ] || exit 6\n'
        'case " $* " in *" --print-certs "*) ;; *) exit 6 ;; esac\n'
        f'{read}cat "$OUT/apksigner/$key"\n'
    )
    # GET reads alone: the releases, the assets of the tag in $OUT/gh/tag (ids from 101, in
    # name order), and one asset's bytes, asked for as bytes. Any write form (GH_WRITES) or any
    # other path fails the step.
    gh = (
        "#!/bin/sh\n"
        '[ "$1" = api ] || exit 2\n'
        "bytes=\n"
        'for a in "$@"; do\n'
        '  case "$a" in\n'
        "    repos/*) path=$a ;;\n"
        "    'Accept: application/octet-stream') bytes=1 ;;\n"
        "    -X*|--method*|-f*|-F*|--field*|--raw-field*|--input*) exit 3 ;;\n"
        "  esac\n"
        "done\n"
        "n=100\n"
        'case "$path" in\n'
        '  */releases) if [ -e "$OUT/gh/fail" ]; then exit 1; fi; cat "$OUT/gh/releases" ;;\n'
        '  */releases/tags/*) [ "${path##*/}" = "$(cat "$OUT/gh/tag")" ] || exit 4\n'
        '    for f in "$OUT"/gh/assets/*; do [ -f "$f" ] || continue\n'
        '      n=$((n + 1)); echo "$n ${f##*/}"; done ;;\n'
        '  */releases/assets/*) [ -n "$bytes" ] || exit 5\n'
        '    for f in "$OUT"/gh/assets/*; do [ -f "$f" ] || continue\n'
        '      n=$((n + 1)); if [ "$n" = "${path##*/}" ]; then cat "$f"; fi; done ;;\n'
        "  *) exit 2 ;;\n"
        "esac\n"
    )
    for path, text in (
        (sdk / "aapt2", aapt2),
        (sdk / "apksigner", apksigner),
        (bindir / "gh", gh),
    ):
        path.write_text(text, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    out = tmp_path / "out"
    for sub in ("aapt2", "aapt2-manifest", "apksigner", "gh/assets"):
        (out / sub).mkdir(parents=True)
    path = f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    return {"ANDROID_HOME": str(tmp_path / "sdk"), "OUT": str(out), "PATH": path}


def _run(script: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if k in ("HOME", "TMPDIR", "LANG")}
    return subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=cwd,
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=120,
    )


# ── the release manifest ───────────────────────────────────────────────────────────────────────


def _manifest(
    tmp_path: Path,
    *,
    version: str,
    code: int,
    cert: str = PINNED,
    published: list[tuple[str, int]] | None = None,
    asset: tuple[str, int] | None = None,
    asset_cert: str = PINNED,
    apks: int = 1,
    listing_fails: bool = False,
):
    """The manifest's APK step over a staged APK of *version* and *code*, signed by *cert*,
    with *published* the releases (tag, versionCode) whose APK is on GitHub. The one the step
    may download, *apks* times over, is *asset*, else the highest below *code*, signed by
    *asset_cert*. With *listing_fails*, listing the releases fails."""
    _, step = _step(
        "release-artifacts.yml", "manifest", "The APK updates the last one a release published"
    )
    work = _checkout(tmp_path)
    env = _bin(tmp_path)
    out = Path(env["OUT"])
    (work / "staged").mkdir()
    apk = f"PersonalClaw-{version}.apk"
    (work / "staged" / apk).write_text(apk, encoding="utf-8")
    (out / "aapt2" / apk).write_text(_badging(version, code), encoding="utf-8")
    (out / "aapt2-manifest" / apk).write_text(MANIFEST, encoding="utf-8")
    (out / "apksigner" / apk).write_text(CERTS.format(cert=cert), encoding="utf-8")
    (out / "gh" / "releases").write_text(
        "".join(f"{tag}\n" for tag, _ in published or []), encoding="utf-8"
    )
    if listing_fails:
        (out / "gh" / "fail").write_text("", encoding="utf-8")
    below = [p for p in published or [] if p[1] < code]
    asset = asset or (max(below, key=lambda p: p[1]) if below else None)
    if asset:
        tag, old = asset
        (out / "gh" / "tag").write_text(tag, encoding="utf-8")
        for n in range(apks):
            name = f"PersonalClaw-{tag[1:]}{'-' + str(n) if n else ''}.apk"
            (out / "gh" / "assets" / name).write_text(name, encoding="utf-8")
            (out / "aapt2" / name).write_text(_badging(tag[1:], old), encoding="utf-8")
            (out / "apksigner" / name).write_text(CERTS.format(cert=asset_cert), "utf-8")
    runner = tmp_path / "runner"
    runner.mkdir()
    env |= {
        "VERSION": version,
        "GH_TOKEN": "unused",
        "GITHUB_REPOSITORY": "o/r",
        "RUNNER_TEMP": str(runner),
    }
    return _run(step["run"], env, work)


def test_an_apk_newer_than_the_last_published_goes_on(tmp_path: Path) -> None:
    proc = _manifest(
        tmp_path, version="0.4.6", code=400699, published=[("v0.4.4", 400499), ("v0.4.5", 400599)]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "v0.4.5's, PersonalClaw-0.4.5.apk" in proc.stdout
    assert "above 400599, the last published APK's" in proc.stdout


@pytest.mark.parametrize(
    ("kwargs", "said"),
    [
        (
            {"version": "0.4.5", "code": 400599, "published": [("v0.4.5", 400599)]},
            None,
        ),  # a run again of the published release compares with the one before: none
        (
            {
                "version": "0.4.6",
                "code": 400699,
                "published": [("v0.4.5", 400799)],
                "asset": ("v0.4.5", 400799),
            },
            "is not above 400799",
        ),  # the release before published an APK that reads newer than this one
        (
            {"version": "0.4.6", "code": 400699, "published": [("v0.4.5", 400599)], "apks": 0},
            "published 0 APKs, not one",
        ),
        (
            {
                "version": "0.4.6",
                "code": 400699,
                "cert": "6f" * 32,
                "published": [("v0.4.5", 400599)],
            },
            "not the release key's",
        ),
        (
            {"version": "0.4.6", "code": 400699, "published": [("v0.4.5", 400599)], "apks": 2},
            "published 2 APKs, not one",
        ),
        (
            {
                "version": "0.4.6",
                "code": 400699,
                "published": [("v0.4.5", 400599)],
                "asset_cert": "6f" * 32,
            },
            "the last published APK: ",
        ),  # the pin is held to the key on the published APK, read from it
    ],
    ids=[
        "its own release left out",
        "older than published",
        "none published",
        "another key",
        "two published",
        "the published APK by another key",
    ],
)
def test_an_apk_that_would_not_update_the_installed_app_stops(tmp_path, kwargs, said) -> None:
    proc = _manifest(tmp_path, **kwargs)
    if said is None:
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "no release below this one published an APK" in proc.stdout
        return
    assert proc.returncode != 0, proc.stdout
    assert said in proc.stdout, proc.stdout + proc.stderr


def test_the_first_release_with_an_apk_has_nothing_to_be_newer_than(tmp_path: Path) -> None:
    proc = _manifest(tmp_path, version="0.4.5", code=400599, published=[])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::notice title=First Android APK::" in proc.stdout


def test_a_later_release_that_finds_no_apk_below_it_stops(tmp_path: Path) -> None:
    # 0.4.5 published an APK, so a later release that reads none below it is reading the
    # release list wrong: it stops rather than skip the comparison as a first APK.
    proc = _manifest(tmp_path, version="0.4.6", code=400699, published=[])
    assert proc.returncode != 0, proc.stdout
    assert "::error title=No Android APK to update::" in proc.stderr, proc.stderr
    assert "First Android APK" not in proc.stdout


def test_the_fake_tools_answer_only_the_reads_the_check_makes(tmp_path: Path) -> None:
    env = _bin(tmp_path)
    apk = tmp_path / "x.apk"
    apk.write_text("x.apk", encoding="utf-8")
    out = Path(env["OUT"])
    (out / "aapt2" / "x.apk").write_text("badging", encoding="utf-8")
    (out / "aapt2-manifest" / "x.apk").write_text("manifest", encoding="utf-8")
    (out / "apksigner" / "x.apk").write_text("certs", encoding="utf-8")
    tools = Path(env["ANDROID_HOME"]) / "build-tools" / "35.0.0"
    for argv, rc in (
        ([tools / "aapt2", "dump", "badging", apk], 0),
        ([tools / "aapt2", "dump", "xmltree", apk], 6),
        ([tools / "aapt2", "dump", "xmltree", "--file", "AndroidManifest.xml", apk], 0),
        ([tools / "aapt2", "dump", "xmltree", "--file", "res/x.xml", apk], 6),
        ([tools / "apksigner", "verify", "--verbose", "--print-certs", apk], 0),
        ([tools / "apksigner", "verify", "--verbose", apk], 6),
        (["gh", "api", "repos/o/r/releases"], 0),
        *((["gh", "api", *write, "repos/o/r/releases"], 3) for write in GH_WRITES),
    ):
        (out / "gh" / "releases").write_text("", encoding="utf-8")
        done = _run(" ".join(f"'{a}'" for a in argv), env, tmp_path)
        assert done.returncode == rc, (argv, done.returncode, done.stderr)


def test_a_release_list_that_cannot_be_read_stops_rather_than_skip_the_comparison(
    tmp_path: Path,
) -> None:
    # Without pipefail the check would read an empty list and take this for a first APK.
    proc = _manifest(
        tmp_path,
        version="0.4.6",
        code=400699,
        published=[("v0.4.5", 400599)],
        listing_fails=True,
    )
    assert proc.returncode != 0, proc.stdout
    assert "First Android APK" not in proc.stdout
    assert "above 400599" not in proc.stdout


def test_a_back_patch_updates_the_release_before_it_and_names_the_later_one(
    tmp_path: Path,
) -> None:
    proc = _manifest(
        tmp_path,
        version="0.4.6",
        code=400699,
        published=[("v0.4.5", 400599), ("v0.5.0-rc.1", 500067)],
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "v0.4.5's, PersonalClaw-0.4.5.apk" in proc.stdout
    assert "above 400599, the last published APK's" in proc.stdout
    assert "v0.5.0-rc.1 published a higher APK" in proc.stderr, proc.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
def test_the_published_releases_are_those_with_an_apk_and_no_draft() -> None:
    _, step = _step(
        "release-artifacts.yml", "manifest", "The APK updates the last one a release published"
    )
    query, _ = re.findall(r"--jq '([^']+)'", step["run"])
    releases = [
        {"tag_name": "v0.4.5", "draft": False, "assets": [{"name": "PersonalClaw-0.4.5.apk"}]},
        {"tag_name": "v0.4.6", "draft": True, "assets": [{"name": "PersonalClaw-0.4.6.apk"}]},
        {"tag_name": "v0.4.3", "draft": False, "assets": [{"name": "personalclaw-0.4.3.whl"}]},
        {
            "tag_name": "v0.4.2",
            "draft": False,
            "assets": [{"name": "PersonalClaw-0.4.2.apk.sha256"}],
        },
        {
            "tag_name": "v0.4.4",
            "draft": False,
            "assets": [{"name": "x.whl"}, {"name": "PersonalClaw-0.4.4.apk"}],
        },
    ]
    done = subprocess.run(
        ["jq", "-r", query],
        input=json.dumps(releases),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert done.stdout.split() == ["v0.4.5", "v0.4.4"]


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
def test_the_published_apk_is_read_by_its_id_and_a_name_that_is_a_file_name() -> None:
    _, step = _step(
        "release-artifacts.yml", "manifest", "The APK updates the last one a release published"
    )
    _, query = re.findall(r"--jq '([^']+)'", step["run"])
    release = {
        "assets": [
            {"id": 7, "name": "PersonalClaw-0.4.5.apk"},
            {"id": 8, "name": "PersonalClaw-0.4.5.apk.sha256"},
            {"id": 9, "name": "PersonalClaw-0.4.5/../x.apk"},
            {"id": 10, "name": "PersonalClaw-0.4.5 x.apk"},
        ]
    }
    done = subprocess.run(
        ["jq", "-r", query],
        input=json.dumps(release),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert done.stdout.splitlines() == ["7 PersonalClaw-0.4.5.apk"]


def test_the_manifest_reads_the_apk_once_it_is_staged_and_only_when_signed() -> None:
    staging, _ = _step("release-artifacts.yml", "manifest", "Stage the release's files")
    index, step = _step(
        "release-artifacts.yml", "manifest", "The APK updates the last one a release published"
    )
    assert index == staging + 1
    assert step["if"] == "needs.android.outputs.apk == 'signed'"
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"


# ── the build, and the two pins ────────────────────────────────────────────────────────────────


def _identity(tmp_path: Path, badging: str, manifest: str = MANIFEST):
    index, step = _step(
        "android-apk.yml", "build", "It is the release's app, at the release's version"
    )
    built, _ = _step(
        "android-apk.yml", "build", "It is unsigned, aligned, and named for its version"
    )
    assert index == built + 1, "read before the unsigned APK goes up for signing"
    work = _checkout(tmp_path)
    env = _bin(tmp_path)
    (work / "apk").mkdir()
    unsigned = "PersonalClaw-0.4.6-unsigned.apk"
    (work / "apk" / unsigned).write_text(unsigned, encoding="utf-8")
    (Path(env["OUT"]) / "aapt2" / unsigned).write_text(badging, "utf-8")
    (Path(env["OUT"]) / "aapt2-manifest" / unsigned).write_text(manifest, "utf-8")
    return _run(step["run"], env | {"VERSION": "0.4.6"}, work)


def test_the_build_reads_the_release_app_at_its_version(tmp_path: Path) -> None:
    proc = _identity(tmp_path, _badging("0.4.6", 400699))
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("badging", "manifest", "said"),
    [
        (
            _badging("0.4.6", 400699, "PersonalClaw Dev").replace("companion'", "companion.dev'"),
            MANIFEST,
            "not the release's dev.personalclaw.companion",
        ),
        (_badging("1.0", 1), MANIFEST, "versionCode 1, not 400699"),
        (_badging("0.4.6", 400699) + "application-debuggable\n", MANIFEST, "it is debuggable"),
        (_badging("0.4.6", 400699), CLEARTEXT, "android:usesCleartextTraffic=true"),
        (_badging("0.4.6", 400699), UNSET, "sets no android:usesCleartextTraffic"),
    ],
    ids=["a dev build", "unstamped", "debuggable", "cleartext allowed", "cleartext not off"],
)
def test_the_build_stops_on_an_apk_that_is_not_the_releases(
    tmp_path, badging, manifest, said
) -> None:
    proc = _identity(tmp_path, badging, manifest)
    assert proc.returncode != 0
    assert said in proc.stdout, proc.stdout + proc.stderr


#: The two patterns that read apksigner's signers, as the sign job and the check each write them.
SIGNER_PATTERNS = (
    r'r"Number of signers: (\d+)"',
    r'r".*\bSigner\b.*? certificate SHA-256 digest: ([0-9a-fA-F]{64})"',
)


def test_the_sign_job_and_the_check_pin_one_certificate_and_read_it_alike() -> None:
    _, key = _step("android-apk.yml", "sign", "The release key, or no APK")
    assert key["env"]["PINNED_CERT_SHA256"] == PINNED
    check = CHECK.read_text(encoding="utf-8")
    (pinned,) = re.findall(r'^RELEASE_CERT_SHA256 = "([0-9a-f]{64})"$', check, re.MULTILINE)
    assert pinned == PINNED
    # The sign job's patterns meet each build-tools' recorded output in its own rail
    # (test_the_sign_check_reads_each_apksigner_output); a change to one copy fails here.
    _, sign = _step("android-apk.yml", "sign", "Sign, and check the signature is the release key's")
    for pattern in SIGNER_PATTERNS:
        assert sign["run"].count(pattern) == 1 and check.count(pattern) == 1, pattern
