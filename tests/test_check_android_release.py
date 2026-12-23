# closest: tests/rails/test_the_sign_check_reads_each_apksigner_output_tree.py; not extended because
# it runs the sign job's own shell step, and this is a Python module the build and the manifest call
"""The release's APK check (``scripts/check_android_release.py``): the release's app, at the
release's version, signed by the pinned release key alone, and newer than the last APK a release
published, since Android updates an installed app only with an APK of the same key and a larger
versionCode.

The outputs are what ``aapt2 dump badging`` and ``apksigner verify --verbose --print-certs``
(build-tools 35.0.0) printed for v0.4.5's published APK, cut to the lines the check reads and
their neighbours, and apksigner's whole output from build-tools 35.0.0 and 37.0.0 as the sign
job's rail records it: certificate digests and a DN, no secret. The built manifests are what
``aapt2 dump xmltree --file AndroidManifest.xml`` (build-tools 35.0.0) printed for the app's
release build: ``MANIFEST`` stamped at 0.4.6, with the copy hook that turns cleartext traffic off,
and ``BEFORE`` unstamped, from before that hook.
"""

from __future__ import annotations

import importlib.util
import io
import stat
from pathlib import Path

import pytest

pytestmark = pytest.mark.quick

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_android_release.py"
_spec = importlib.util.spec_from_file_location("check_android_release", _SCRIPT)
assert _spec and _spec.loader
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

PINNED = "3e824233481bcaab89004ba050f7ce5ab98eb913c9d44a69cc292fec0eb83ab2"
BADGING_045 = """\
package: name='dev.personalclaw.companion' versionCode='400599' versionName='0.4.5' \
platformBuildVersionName='16' platformBuildVersionCode='36' compileSdkVersion='36' \
compileSdkVersionCodename='16'
minSdkVersion:'24'
targetSdkVersion:'36'
uses-permission: name='android.permission.INTERNET'
uses-permission: name='dev.personalclaw.companion.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION'
application-label:'PersonalClaw'
application-label-af:'PersonalClaw'
application-icon-160:'res/BW.xml'
application: label='PersonalClaw' icon='res/BW.xml'
launchable-activity: name='dev.personalclaw.companion.MainActivity'  label='PersonalClaw' icon=''
supports-any-density: 'true'
native-code: 'arm64-v8a' 'armeabi-v7a' 'x86' 'x86_64'
"""
#: Recorded as apksigner printed it, digests written out rather than taken from PINNED, so a pin
#: changed to another key fails here.
CERTS_045 = """\
Verifies
Verified using v1 scheme (JAR signing): false
Verified using v2 scheme (APK Signature Scheme v2): true
Verified using v3 scheme (APK Signature Scheme v3): true
Number of signers: 1
Signer #1 certificate DN: CN=PersonalClaw
Signer #1 certificate SHA-256 digest: \
3e824233481bcaab89004ba050f7ce5ab98eb913c9d44a69cc292fec0eb83ab2
Signer #1 certificate SHA-1 digest: b207005c4f3b77a7001d25b8b306c1f433e6e48a
Signer #1 key algorithm: RSA
Signer #1 public key SHA-256 digest: \
e3786e1ce31663a62f61a9a6f500ecaf7a590ebee7c6e56907f08c3091e89681
"""
#: A release's APK one version on: what a 0.4.6 build of the same app would print.
BADGING_046 = BADGING_045.replace("versionCode='400599'", "versionCode='400699'").replace(
    "versionName='0.4.5'", "versionName='0.4.6'"
)
#: A dev build's (mobile/scripts/androidDevIdentity.mjs).
BADGING_DEV = BADGING_046.replace("companion'", "companion.dev'").replace(
    "'PersonalClaw'", "'PersonalClaw Dev'"
)
#: apksigner's whole output as build-tools 35.0.0 and 37.0.0 printed it for an APK signed with a
#: throwaway key (the files the sign job's rail reads), and each one's certificate digest.
_RECORDED = Path(__file__).resolve().parent / "fixtures" / "apksigner"
CERTS_35_THROWAWAY = (_RECORDED / "print-certs-35.0.0.txt").read_text(encoding="utf-8")
CERTS_37_THROWAWAY = (_RECORDED / "print-certs-37.0.0.txt").read_text(encoding="utf-8")
THROWAWAY_35 = "6f9e8fdb78223a78e08645cb2710baea4e8a20c7b4ce9e00587ed4d1523e1c4f"
THROWAWAY_37 = "3e1a81d7720b5fc2c6eafed21afd96209975d75931b37ab2768ed0b581276056"
#: What a build-tools 37 runner prints for a release APK: its recorded output, release key's digest.
CERTS_37 = CERTS_37_THROWAWAY.replace(THROWAWAY_37, PINNED)
#: A debug key's DN.
CERTS_DEBUG = CERTS_045.replace("CN=PersonalClaw", "C=US, O=Android, CN=Android Debug")
#: The app's built manifest, every library's merged in: the release build's, its
#: ``<application>`` with cleartext traffic off, and one from before the copy hook turned it off,
#: whose ``<application>`` sets no ``usesCleartextTraffic``.
_TREES = Path(__file__).resolve().parent / "fixtures" / "aapt2"
MANIFEST = (_TREES / "manifest-xmltree-35.0.0.txt").read_text(encoding="utf-8")
BEFORE = (_TREES / "manifest-xmltree-35.0.0-before.txt").read_text(encoding="utf-8")
_ANDROID = "A: http://schemas.android.com/apk/res/android:"
#: An attribute line of that ``<application>``, and one of its activity's.
_BACKUP = f"        {_ANDROID}allowBackup(0x01010280)=true\n"
_ACTIVITY = (
    f'            {_ANDROID}name(0x01010003)="dev.personalclaw.companion.MainActivity"'
    ' (Raw: "dev.personalclaw.companion.MainActivity")\n'
)
#: The attribute the copy hook sets on the ``<application>``, and its opposite.
OFF = "usesCleartextTraffic(0x010104ec)=false"
ON = "usesCleartextTraffic(0x010104ec)=true"


def _manifest_with(attribute: str, tree: str = BEFORE, after: str = _BACKUP) -> str:
    """*tree* with *attribute* (``name(id)=value``) on the element of the attribute line
    *after*, just after that line."""
    assert tree.count(after) == 1, after
    indent = after[: len(after) - len(after.lstrip())]
    return tree.replace(after, f"{after}{indent}{_ANDROID}{attribute}\n")


def test_the_pin_is_the_certificate_the_published_045_apk_reads_with():
    # CERTS_045 is what apksigner printed for the APK v0.4.5 published, recorded from that
    # release's asset with its digest written out: the check's pin must accept the key on it.
    assert check.RELEASE_CERT_SHA256 == PINNED
    assert check.signer_problems(CERTS_045) == []
    assert f"SHA-256 digest: {check.RELEASE_CERT_SHA256}\n" in CERTS_045
    assert check.release_identity() == ("dev.personalclaw.companion", "PersonalClaw")


def test_the_published_apk_reads_as_the_release_at_its_version():
    read = check.badging(BADGING_045)
    assert read == {
        "package": "dev.personalclaw.companion",
        "version_code": 400599,
        "version_name": "0.4.5",
        "label": "PersonalClaw",
        "debuggable": False,
    }
    assert check.identity_problems(read, "0.4.5") == []
    assert check.signer_problems(CERTS_045) == []
    assert THROWAWAY_37 in CERTS_37_THROWAWAY and THROWAWAY_37 not in CERTS_37
    assert check.signer_problems(CERTS_37) == []
    assert check.signer_problems(CERTS_35_THROWAWAY.replace(THROWAWAY_35, PINNED)) == []


@pytest.mark.parametrize(
    ("text", "version", "said"),
    [
        (BADGING_DEV, "0.4.6", "dev.personalclaw.companion.dev"),
        (BADGING_DEV, "0.4.6", "PersonalClaw Dev"),
        (BADGING_046, "0.4.5", "versionName 0.4.6"),
        (BADGING_046.replace("400699", "400700"), "0.4.6", "versionCode 400700"),
        (BADGING_046 + "application-debuggable\n", "0.4.6", "debuggable"),
        ("ERROR: dump failed\n", "0.4.6", "no package line"),
    ],
    ids=["a dev id", "a dev name", "another version", "another code", "debuggable", "no badging"],
)
def test_an_apk_that_is_not_the_releases_app_at_its_version_is_refused(text, version, said):
    problems = check.identity_problems(check.badging(text), version)
    assert any(said in p for p in problems), problems


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (CERTS_045.replace(PINNED, "6f" * 32), "6f6f"),
        (CERTS_DEBUG, "debug certificate"),
        (CERTS_045.replace("Number of signers: 1", "Number of signers: 2"), "2 signer"),
        (CERTS_045 + CERTS_045.replace("#1", "#2").replace(PINNED, "ab" * 32), "abab"),
        ("DOES NOT VERIFY\n", "an unstated number of"),
        (CERTS_35_THROWAWAY, THROWAWAY_35),
        (CERTS_37_THROWAWAY, THROWAWAY_37),
    ],
    ids=[
        "another key",
        "a debug key",
        "two signers",
        "a second certificate",
        "unverified",
        "35.0.0's throwaway key",
        "37.0.0's throwaway key",
    ],
)
def test_an_apk_not_signed_by_the_pinned_release_key_alone_is_refused(text, said):
    problems = check.signer_problems(text)
    assert any(said in p for p in problems), problems


def test_an_apk_must_be_newer_than_the_last_published():
    published = check.badging(BADGING_045)
    assert check.newer_problems(check.badging(BADGING_046), published) == []
    for same_or_older in (BADGING_045, BADGING_045.replace("400599", "400499")):
        problems = check.newer_problems(check.badging(same_or_older), published)
        assert problems and "not above" in problems[0] and "400599" in problems[0], problems
    other = check.newer_problems(check.badging(BADGING_046), check.badging(BADGING_DEV))
    assert other and "takes it as another app" in other[0], other


def test_the_last_published_release_is_the_highest_below_this_one(capsys):
    tags = ["v0.4.3", "v0.4.5", "v0.4.4", "v0.4.6-rc.1", "nightly", "v0.10.0-beta.2"]
    assert check.last_published(tags, "0.10.0-beta.2") == "v0.4.6-rc.1"
    assert check.last_published(tags, "0.10.0") == "v0.10.0-beta.2"
    assert check.last_published(tags, "0.4.6") == "v0.4.6-rc.1"
    assert check.last_published(["v0.4.6"], "0.4.6") is None, "a run again leaves its own tag out"
    assert check.last_published([], "0.4.6") is None
    capsys.readouterr()
    # A back-patch cut after a later line's release: it updates the release before it on its
    # own line, and the later one is named, not held against it.
    assert check.last_published(tags, "0.4.5") == "v0.4.4"
    said = capsys.readouterr().err
    assert "v0.4.6-rc.1 published a higher APK" in said and "v0.10.0-beta.2" in said, said
    warned = [line for line in said.splitlines() if "published a higher APK" in line]
    assert len(warned) == 2, said
    assert all(
        line.startswith("::warning title=A later release has a higher APK::") for line in warned
    )


# ── the command, with tools that print the recorded outputs ────────────────────────────────────


def _tool(tmp_path: Path, name: str, text: str, tree: str = MANIFEST) -> Path:
    """A stand-in for *name* that prints *text* for any APK, and for a ``published`` one what
    ``$PUBLISHED_<NAME>`` names; asked for the built manifest, ``aapt2`` prints *tree*."""
    out = tmp_path / f"{name}.out"
    out.write_text(text, encoding="utf-8")
    manifest = tmp_path / f"{name}.manifest"
    manifest.write_text(tree, encoding="utf-8")
    path = tmp_path / name
    path.write_text(
        "#!/bin/sh\n"
        f'if [ "$1 $2 $3 $4" = "dump xmltree --file AndroidManifest.xml" ]; then'
        f' cat "{manifest}"; exit; fi\n'
        f'for a in "$@"; do last="$a"; done\n'
        f'case "${{last##*/}}" in published*) cat "$PUBLISHED_{name.upper()}" ;;'
        f' *) cat "{out}" ;; esac\n'
        'echo "WARNING: a line on stderr" >&2\n',
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _run(
    tmp_path,
    monkeypatch,
    capsys,
    *,
    badging,
    certs,
    published=None,
    published_certs=CERTS_045,
    version="0.4.6",
):
    apk = tmp_path / "PersonalClaw-0.4.6.apk"
    apk.write_bytes(b"apk")
    args = [
        "signed",
        "--apk",
        str(apk),
        "--version",
        version,
        "--aapt2",
        str(_tool(tmp_path, "aapt2", badging)),
        "--apksigner",
        str(_tool(tmp_path, "apksigner", certs)),
    ]
    if published is not None:
        old = tmp_path / "published.apk"
        old.write_bytes(b"old")
        (tmp_path / "published-badging").write_text(published, encoding="utf-8")
        monkeypatch.setenv("PUBLISHED_AAPT2", str(tmp_path / "published-badging"))
        (tmp_path / "published-certs").write_text(published_certs, encoding="utf-8")
        monkeypatch.setenv("PUBLISHED_APKSIGNER", str(tmp_path / "published-certs"))
        args += ["--published", str(old)]
    rc = check.main(args)
    return rc, capsys.readouterr()


def test_the_command_passes_the_release_and_says_what_it_read(tmp_path, monkeypatch, capsys):
    rc, out = _run(
        tmp_path, monkeypatch, capsys, badging=BADGING_046, certs=CERTS_37, published=BADGING_045
    )
    assert rc == 0, out.out + out.err
    assert "dev.personalclaw.companion 0.4.6 (400699)" in out.out
    assert PINNED in out.out and "400599" in out.out
    assert "the last published APK's, which the same key signed" in out.out
    assert "cleartext traffic off and no network security config in its manifest" in out.out


def test_the_command_reads_the_key_on_the_published_apk_too(tmp_path, monkeypatch, capsys):
    # The pin is held to the key on the APK a release published, read from that APK: a pin
    # changed to a key no published APK carries passes no release.
    other = CERTS_045.replace(PINNED, "6f" * 32)
    rc, out = _run(
        tmp_path,
        monkeypatch,
        capsys,
        badging=BADGING_046,
        certs=CERTS_045,
        published=BADGING_045,
        published_certs=other,
    )
    assert rc == 1
    errors = [line for line in out.out.splitlines() if line.startswith("::error")]
    assert any("the last published APK: " in e and "6f6f" in e for e in errors), out.out


# closest: test_an_apk_that_is_not_the_releases_app_at_its_version_is_refused; not extended because
# that reads what aapt2's badging says, and this reads the built manifest's attributes
@pytest.mark.parametrize(
    ("tree", "said"),
    [
        (BEFORE, "sets no android:usesCleartextTraffic"),
        (_manifest_with(ON), "sets android:usesCleartextTraffic=true"),
        (MANIFEST.replace(OFF, OFF.replace("=false", "=(type 0x12)0x0")), "=(type 0x12)0x0"),
        (_manifest_with(OFF, after=_ACTIVITY), "sets no android:usesCleartextTraffic"),
        (_manifest_with(ON, MANIFEST), "sets android:usesCleartextTraffic=true, false"),
        (
            _manifest_with("networkSecurityConfig(0x01010527)=@0x7f110002", MANIFEST),
            "android:networkSecurityConfig=@0x7f110002",
        ),
        (MANIFEST + "      E: application (line=99)\n", "2 application elements"),
    ],
    ids=[
        "today's release build, which sets nothing",
        "cleartext allowed, as a debug-only override that reached the release would",
        "a value aapt2 printed another way",
        "off on an activity, not the application",
        "named twice",
        "a network security config beside it",
        "two applications",
    ],
)
def test_a_manifest_that_does_not_turn_cleartext_traffic_off_is_refused(tree, said):
    # Android 7.0 to 8.1 allow cleartext unless the app turns it off, and WebView honours the
    # attribute for an app targeting API level 26 or later, as this one does; a network security
    # config would make Android ignore it.
    assert check.manifest_problems(MANIFEST) == []
    problems = check.manifest_problems(tree)
    assert len(problems) == 1 and said in problems[0], problems
    assert check.manifest_problems(BADGING_046) == [
        "aapt2 printed no application element: it read no manifest"
    ]


@pytest.mark.parametrize(
    ("badging", "certs", "published", "said"),
    [
        (BADGING_DEV, CERTS_045, BADGING_045, "dev.personalclaw.companion.dev"),
        (BADGING_046, CERTS_DEBUG, BADGING_045, "debug certificate"),
        (BADGING_045, CERTS_045, BADGING_045, "not above"),
    ],
    ids=["a dev build", "a debug key", "not newer"],
)
def test_the_command_refuses_and_names_why(
    tmp_path, monkeypatch, capsys, badging, certs, published, said
):
    version = "0.4.5" if badging is BADGING_045 else "0.4.6"
    rc, out = _run(
        tmp_path,
        monkeypatch,
        capsys,
        badging=badging,
        certs=certs,
        published=published,
        version=version,
    )
    assert rc == 1
    assert "::error" in out.out and said in out.out, out.out


def test_the_identity_command_reads_the_built_apk(tmp_path, capsys):
    apk = tmp_path / "PersonalClaw-0.4.6-unsigned.apk"
    apk.write_bytes(b"apk")
    aapt2 = _tool(tmp_path, "aapt2", BADGING_046)
    argv = ["identity", "--apk", str(apk), "--version", "0.4.6", "--aapt2", str(aapt2)]
    assert check.main(argv) == 0
    assert check.main([*argv[:4], "0.4.5", *argv[5:]]) == 1
    assert "versionName 0.4.6" in capsys.readouterr().out
    (tmp_path / "before").mkdir()
    before = _tool(tmp_path / "before", "aapt2", BADGING_046, BEFORE)
    assert check.main([*argv[:6], str(before)]) == 1
    assert "sets no android:usesCleartextTraffic" in capsys.readouterr().out


def test_last_reads_tags_one_a_line(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("v0.4.4\nv0.4.5\n\n"))
    assert check.main(["last", "--version", "0.4.6"]) == 0
    assert capsys.readouterr().out == "v0.4.5\n"
    # None below: right for the first release with an APK, a misread list for any later one.
    for version in ("0.4.5", "0.4.4"):
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        assert check.main(["last", "--version", version]) == 0
        assert capsys.readouterr().out == ""
    assert check.FIRST_APK_VERSION == "0.4.5"
    monkeypatch.setattr("sys.stdin", io.StringIO("v0.4.6\nv0.5.0\n"))
    assert check.main(["last", "--version", "0.4.6"]) == 1
    said = capsys.readouterr()
    assert said.out == ""
    assert said.err.splitlines()[-1].startswith("::error title=No Android APK to update::"), said
