"""Check an Android APK is the release's, before a release publishes it.

Android installs an update over an installed app only when the update is signed by the same key
and carries a larger versionCode. A release APK that missed either would reach every phone as an
update the phone refuses, and only an uninstall, which loses the app's data, would get past it.
So, read from the APK itself:

``identity``
    It is the release's app at the release's version: the release's applicationId and name (the
    app's config, ``mobile/capacitor.config.json``; a dev build's id and name end in ``.dev`` and
    `` Dev``, ``mobile/scripts/androidDevIdentity.mjs``), versionName the version, versionCode the
    one ``scripts/stamp_android.py`` derives from it, and not debuggable; and its built manifest
    turns cleartext traffic off on its ``<application>`` and names no network security config
    (``manifest_problems``). The build job runs it on every build, rehearsals included.
``signed``
    All of that, and one signer, whose certificate is ``RELEASE_CERT_SHA256`` (the release key)
    and not a debug one, and, given ``--published``, the APK this release's updates: the same app
    id, a versionCode below this one's, and the release key alone on it too, read from that APK
    rather than taken from the pin. The release manifest runs it before anything publishes.
``last``
    Of the release tags on stdin, one a line, the highest version below ``--version``: the
    release whose APK this one must be newer than. It names any higher release in a
    ``::warning::`` line on stderr, since phones that installed it take no update from this one.
    When there is none below, it prints nothing for a release no later than
    ``FIRST_APK_VERSION``, the first to publish an APK, and fails for a later one, which has one
    below it to find.

    python3 -I scripts/check_android_release.py identity --apk APK --version V --aapt2 AAPT2
    python3 -I scripts/check_android_release.py signed --apk APK --version V --aapt2 AAPT2 \\
        --apksigner APKSIGNER [--published APK]
    python3 -I scripts/check_android_release.py last --version V < tags

Each problem is printed as a GitHub ``::error::`` line, and any makes the exit status 1.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_CONFIG = _REPO / "mobile" / "capacitor.config.json"
_STAMP = _REPO / "scripts" / "stamp_android.py"
_spec = importlib.util.spec_from_file_location("stamp_android", _STAMP)
assert _spec and _spec.loader
stamp_android = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stamp_android)

#: The SHA-256 of the release key's certificate, which has signed every release APK since 0.4.5.
#: The sign job (``.github/workflows/android-apk.yml``) pins the same digest. A new key would be a
#: new app to every phone that has the old one, so a change here is the owner's alone.
RELEASE_CERT_SHA256 = "3e824233481bcaab89004ba050f7ce5ab98eb913c9d44a69cc292fec0eb83ab2"

#: The first release that published an APK. A later release that finds no lower release with an
#: APK is reading the release list wrong, not shipping the first APK.
FIRST_APK_VERSION = "0.4.5"

_PACKAGE = re.compile(
    r"^package: name='([^']*)' versionCode='([^']*)' versionName='([^']*)'", re.MULTILINE
)
_LABEL = re.compile(r"^application-label:'([^']*)'$", re.MULTILINE)
_SIGNERS = re.compile(r"Number of signers: (\d+)")
#: A signer's certificate digest, whatever label apksigner gives the signer: build-tools 35's
#: ``Signer #1 certificate SHA-256 digest:`` and 37's ``V3.0 Signer: certificate ...`` (the sign
#: job's own pattern).
_DIGEST = re.compile(r".*\bSigner\b.*? certificate SHA-256 digest: ([0-9a-fA-F]{64})")
#: An ``android:`` attribute as ``aapt2 dump xmltree`` prints it: its name and its value.
_ATTRIBUTE = re.compile(
    r"^\s*A: http://schemas\.android\.com/apk/res/android:(\w+)\(0x[0-9a-f]+\)=(.*)$"
)
_APPLICATION = re.compile(r"^\s*E: application \(")
#: What the app's copy hook (``mobile/scripts/androidOwnerGateway.mjs``) sets on its
#: ``<application>``, as aapt2 prints it. Android 7.0 to 8.1 let an app send cleartext traffic
#: unless it says otherwise, and WebView honours this for an app that targets API level 26 or
#: later. A library's manifest merges into the app's, so the check reads the APK, not the source.
CLEARTEXT_OFF = ("usesCleartextTraffic", "false")


def release_identity() -> tuple[str, str]:
    """The release's applicationId and name: the app's own config."""
    config = json.loads(_CONFIG.read_text(encoding="utf-8"))
    return config["appId"], config["appName"]


def badging(text: str) -> dict:
    """What ``aapt2 dump badging`` says of an APK: its package, versionCode and versionName, its
    name, and whether it is debuggable. ``package`` is None when it printed no package line."""
    package = _PACKAGE.search(text)
    label = _LABEL.search(text)
    code = package[2] if package else ""
    return {
        "package": package[1] if package else None,
        "version_code": int(code) if code.isdigit() else None,
        "version_name": package[3] if package else None,
        "label": label[1] if label else None,
        "debuggable": re.search(r"^application-debuggable\s*$", text, re.MULTILINE) is not None,
    }


def identity_problems(read: dict, version: str) -> list[str]:
    """Why an APK aapt2 read as *read* is not the release's app at *version*."""
    if read["package"] is None:
        return ["aapt2 printed no package line: it read no APK"]
    app_id, app_name = release_identity()
    want = stamp_android.version_code(version)
    problems = []
    if read["package"] != app_id:
        problems.append(f"its applicationId is {read['package']}, not the release's {app_id}")
    if read["label"] != app_name:
        problems.append(f"its name is {read['label']}, not the release's {app_name}")
    if read["version_name"] != version:
        problems.append(f"versionName {read['version_name']}, not {version}")
    if read["version_code"] != want:
        problems.append(f"versionCode {read['version_code']}, not {want} ({version}'s)")
    if read["debuggable"]:
        problems.append("it is debuggable")
    return problems


def manifest_problems(text: str) -> list[str]:
    """Why an APK whose built manifest ``aapt2 dump xmltree --file AndroidManifest.xml`` printed
    as *text* is not the release's: its ``<application>`` does not set ``CLEARTEXT_OFF`` once,
    or it names a network security config, which Android then reads in its place."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if _APPLICATION.match(line)]
    if not starts:
        return ["aapt2 printed no application element: it read no manifest"]
    if len(starts) > 1:
        return [f"aapt2 printed {len(starts)} application elements, where a manifest has one"]
    # The element's own attributes are the A: lines right after it; its children's come later.
    own = []
    for line in lines[starts[0] + 1 :]:
        if not line.lstrip().startswith("A: "):
            break
        own.append(line)
    name, off = CLEARTEXT_OFF
    values = [m[2].strip() for line in own if (m := _ATTRIBUTE.match(line)) and m[1] == name]
    problems = []
    if not values:
        problems.append(
            f"its <application> sets no android:{name}, so Android 7.0 to 8.1 let the app send"
            f" cleartext traffic: the copy hook sets it to {off}"
        )
    elif values != [off]:
        problems.append(
            f"its <application> sets android:{name}={', '.join(values)}, not {off} once: the"
            " app sends no cleartext traffic"
        )
    problems += [
        f"its manifest sets android:networkSecurityConfig={m[2].strip()}: Android then ignores"
        f" {name}, and the app sets no network security config"
        for line in lines
        if (m := _ATTRIBUTE.match(line)) and m[1] == "networkSecurityConfig"
    ]
    return problems


def signer_problems(text: str) -> list[str]:
    """Why an APK whose ``apksigner verify --verbose --print-certs`` printed *text* is not
    signed by the release key alone."""
    lines = [line.strip() for line in text.splitlines()]
    counts = [m[1] for line in lines if (m := _SIGNERS.fullmatch(line))]
    certs = sorted({m[1].lower() for line in lines if (m := _DIGEST.fullmatch(line))})
    problems = []
    if counts != ["1"] or certs != [RELEASE_CERT_SHA256]:
        said = counts[0] if len(counts) == 1 else "an unstated number of"
        problems.append(
            f"{said} signer(s), certificate(s) {', '.join(certs) or 'none'}, not the release"
            f" key's {RELEASE_CERT_SHA256} alone"
        )
    if "CN=Android Debug" in text:
        problems.append("it is signed by a debug certificate")
    return problems


def newer_problems(read: dict, published: dict) -> list[str]:
    """Why an APK read as *read* would not install over the last published one."""
    problems = []
    if published["package"] != read["package"]:
        problems.append(
            f"the last published APK is {published['package']}, not {read['package']}: Android"
            " takes it as another app"
        )
    if published["version_code"] is None:
        return problems + ["the last published APK reads with no versionCode"]
    if read["version_code"] is None or read["version_code"] <= published["version_code"]:
        problems.append(
            f"versionCode {read['version_code']} is not above {published['version_code']}, the"
            " last published APK's: Android installs no update that is not newer"
        )
    return problems


def last_published(tags: list[str], version: str) -> str | None:
    """The tag, among *tags*, of the highest release below *version*: the one this release's
    APK updates. This release's own tag is left out, so a run again of it compares with the
    release before. So is a higher release (a back-patch cut after a later line, or a later
    line's release candidate): phones that installed it take no update from this one, as
    Android's rule has it, and a ``::warning::`` says so rather than stop the release, which may
    be a security fix for the line below."""
    ceiling = stamp_android.version_code(version)
    best: tuple[int, str] | None = None
    for tag in tags:
        if not tag.startswith("v"):
            continue
        try:
            code = stamp_android.version_code(tag[1:])
        except ValueError:
            print(f"last: {tag} is no release version, so it is passed over", file=sys.stderr)
            continue
        if code > ceiling:
            print(
                f"::warning title=A later release has a higher APK::{tag} published a higher APK,"
                f" and phones that installed it take no update from {version}",
                file=sys.stderr,
            )
        elif code < ceiling and (best is None or code > best[0]):
            best = (code, tag)
    return best[1] if best else None


def _run(tool: str, *args: str) -> tuple[int, str]:
    done = subprocess.run([tool, *args], capture_output=True, text=True, timeout=300)
    return done.returncode, done.stdout


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="check_android_release.py")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("identity", "signed"):
        command = commands.add_parser(name)
        command.add_argument("--apk", required=True)
        command.add_argument("--version", required=True)
        command.add_argument("--aapt2", required=True)
        if name == "signed":
            command.add_argument("--apksigner", required=True)
            command.add_argument("--published")
    commands.add_parser("last").add_argument("--version", required=True)
    args = parser.parse_args(argv)

    if args.command == "last":
        tag = last_published([t.strip() for t in sys.stdin if t.strip()], args.version)
        if tag:
            print(tag)
        elif stamp_android.version_code(args.version) > stamp_android.version_code(
            FIRST_APK_VERSION
        ):
            print(
                f"::error title=No Android APK to update::no release below {args.version} reads"
                f" as having published an APK, but {FIRST_APK_VERSION} did: the release list, or"
                " the filter that picks the releases with an APK, is not what this check expects",
                file=sys.stderr,
            )
            return 1
        return 0

    rc, text = _run(args.aapt2, "dump", "badging", args.apk)
    read = badging(text)
    problems = [] if rc == 0 else [f"aapt2 dump badging exited {rc}"]
    problems += identity_problems(read, args.version)
    rc, tree = _run(args.aapt2, "dump", "xmltree", "--file", "AndroidManifest.xml", args.apk)
    problems += [] if rc == 0 else [f"aapt2 dump xmltree exited {rc}"]
    problems += manifest_problems(tree)
    said = (
        f"{read['package']} {read['version_name']} ({read['version_code']}), with cleartext"
        " traffic off and no network security config in its manifest"
    )
    if args.command == "signed":
        rc, certs = _run(args.apksigner, "verify", "--verbose", "--print-certs", args.apk)
        # What apksigner said, in the log: certificate digests and DNs, and no secret.
        print(certs, end="" if certs.endswith("\n") else "\n")
        problems += [] if rc == 0 else [f"apksigner verify exited {rc}"]
        problems += signer_problems(certs)
        said += f", signed by the release key {RELEASE_CERT_SHA256} alone"
        if args.published:
            rc, old_text = _run(args.aapt2, "dump", "badging", args.published)
            old = badging(old_text)
            problems += [] if rc == 0 else [f"aapt2 dump badging of {args.published} exited {rc}"]
            problems += newer_problems(read, old)
            rc, old_certs = _run(
                args.apksigner, "verify", "--verbose", "--print-certs", args.published
            )
            print(f"{args.published}:")
            print(old_certs, end="" if old_certs.endswith("\n") else "\n")
            problems += [] if rc == 0 else [f"apksigner verify of {args.published} exited {rc}"]
            problems += [f"the last published APK: {p}" for p in signer_problems(old_certs)]
            said += (
                f", above {old['version_code']}, the last published APK's, which the same key"
                " signed"
            )
    for problem in problems:
        print(f"::error title=Not the release's APK::{args.apk}: {problem}")
    if problems:
        return 1
    print(f"{args.apk}: {said}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
