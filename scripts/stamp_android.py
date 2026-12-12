"""Stamp a generated Android project (``mobile/android``) for a release build.

``cap add android`` writes the template's ``versionCode 1`` and ``versionName "1.0"`` into
``app/build.gradle``, and a Gradle wrapper that downloads its distribution with no checksum
(docs/maintainers/mobile-release.md). A release APK carries the release's version as its
versionName, and a versionCode derived from it that only grows from one release to the next, so
Android installs a newer release over an older one and refuses the reverse. The wrapper is held
to the checksum Gradle publishes for the distribution it names, so a changed download fails the
build instead of running in it.

The project ``cap add`` and its copy hook generate is a dev build
(``mobile/scripts/androidDevIdentity.mjs``): the release's applicationId with ``.dev`` after it,
and its name with `` Dev`` after it, so a build made from a checkout, signed by whatever key its
machine holds, installs beside the release app and never stands in the way of its update. The
stamp gives a release build the release identity back, from the config ``cap copy`` wrote into
the project, and leaves ``RELEASE_MARK`` above its applicationId, so a later copy keeps it.

    python3 -I scripts/stamp_android.py <android-dir> <version>

*version* is the release's version as ``scripts/release_tags.py`` yields it: ``X.Y.Z``, or
``X.Y.Z-alpha.N``, ``-beta.N`` or ``-rc.N``, where a bare stage (``-rc``) is its first and N
starts at 1, so no two spellings share a code. Any other prerelease is refused: it has no place
in the order. A project it does not know is refused too, with nothing written.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

#: The checksum Gradle publishes beside each distribution the Capacitor template may name
#: (``https://services.gradle.org/distributions/<file>.sha256``). A template naming another one
#: stops the build until its checksum is added here.
GRADLE_DISTRIBUTIONS = {
    "gradle-8.14.3-all.zip": "ed1a8d686605fd7c23bdf62c7fc7add1c5b23b2bbc3721e661934ef4a4911d7c",
}

#: What a dev build's applicationId and name add to the release's, and the line a stamped
#: project holds: the copy hook's own (``mobile/scripts/androidDevIdentity.mjs``).
DEV_ID_SUFFIX = ".dev"
DEV_NAME_SUFFIX = " Dev"
RELEASE_MARK = "// The release identity, written by scripts/stamp_android.py"

_VERSION = re.compile(
    r"^(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)"
    r"(?:-(?P<stage>alpha|beta|rc)(?:\.(?P<n>[1-9][0-9]*))?)?$"
)
#: Where each prerelease stage starts in a version's last two digits; a stable release is 99.
_STAGES = {"alpha": 0, "beta": 33, "rc": 66}
_STABLE = 99
#: The largest versionCode Google Play accepts.
_MAX_CODE = 2_100_000_000


def version_code(version: str) -> int:
    """The versionCode of *version*: ``((major * 1000 + minor) * 1000 + patch) * 100 + stage``,
    where a stable release's stage is 99 and a prerelease's is its stage's start plus its number
    (alpha 0, beta 33, rc 66), so every prerelease of a version orders below the version."""
    match = _VERSION.match(version)
    if match is None:
        raise ValueError(
            f"{version!r} is not X.Y.Z or X.Y.Z-alpha.N, -beta.N or -rc.N (N from 1): it has no"
            " versionCode"
        )
    minor, patch = int(match["minor"]), int(match["patch"])
    if minor > 999 or patch > 999:
        raise ValueError(f"{version!r}: a minor or patch over 999 has no versionCode")
    stage = _STABLE
    if match["stage"]:
        n = int(match["n"] or 0)
        if n > 32:
            raise ValueError(f"{version!r}: a prerelease number over 32 has no versionCode")
        stage = _STAGES[match["stage"]] + n
    code = ((int(match["major"]) * 1000 + minor) * 1000 + patch) * 100 + stage
    if code > _MAX_CODE:
        raise ValueError(f"{version!r}: versionCode {code} is over Google Play's {_MAX_CODE}")
    return code


def release_identity(android: Path) -> tuple[str, str]:
    """The release's applicationId and name: the app's own config, as ``cap copy`` wrote it
    into *android*'s assets."""
    path = android / "app" / "src" / "main" / "assets" / "capacitor.config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    app_id = config.get("appId") if isinstance(config, dict) else None
    app_name = config.get("appName") if isinstance(config, dict) else None
    if not (isinstance(app_id, str) and app_id and isinstance(app_name, str) and app_name):
        raise ValueError(f"{path}: names no appId and appName")
    if "\\" in app_name:
        raise ValueError(
            f"{path}: its appName has a backslash, which strings.xml reads as an escape"
        )
    return app_id, app_name


def xml_name(name: str) -> str:
    """*name* as Capacitor writes it into ``strings.xml`` (``editProjectSettingsAndroid``), which
    escapes ``&``, ``<`` and both quotes. Capacitor leaves a backslash as it is, which Android
    reads as an escape, so ``release_identity`` refuses a name with one; it is escaped first here
    all the same, as ``mobile/scripts/androidDevIdentity.mjs`` does."""
    escaped = name.replace("\\", "\\\\").replace("&", "&amp;").replace("<", "&lt;")
    return escaped.replace('"', '\\"').replace("'", "\\'")


def _string_lines(app_id: str, name: str) -> list[str]:
    """The ``strings.xml`` lines an identity sets, as ``cap add`` writes them."""
    values = [
        ("app_name", xml_name(name)),
        ("title_activity_main", xml_name(name)),
        ("package_name", app_id),
        ("custom_url_scheme", app_id),
    ]
    return [f'<string name="{key}">{value}</string>' for key, value in values]


def _replace_once(text: str, pattern: str, replacement: str, what: str, path: Path) -> str:
    stamped, count = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"{path}: expected one {what}, found {count}")
    return stamped


#: An applicationId as Android takes one: two or more segments, each a letter then letters,
#: digits or underscores. So the id is safe in the patterns and replacements below.
_APP_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")


def stamp(android: Path, version: str) -> tuple[str, int, str]:
    """Write the release identity, *version* and its versionCode into *android*'s
    ``app/build.gradle`` and ``strings.xml``, and the checksum of the distribution its wrapper
    names into ``gradle-wrapper.properties``. Every file is read and checked before any is
    written, so a refusal leaves the project as it was."""
    code = version_code(version)
    app_id, app_name = release_identity(android)
    if not _APP_ID.match(app_id):
        raise ValueError(f"{app_id!r} is not an Android applicationId")
    dev_id, dev_name = app_id + DEV_ID_SUFFIX, app_name + DEV_NAME_SUFFIX
    unstamped = "is android/ a dev build, as `cap add` and its copy hook generate one?"

    gradle = android / "app" / "build.gradle"
    text = gradle.read_text(encoding="utf-8")
    if RELEASE_MARK in text:
        raise ValueError(f"{gradle}: already stamped for a release ({RELEASE_MARK})")
    text = _replace_once(
        text,
        rf'^([ \t]*)applicationId\s+"{re.escape(dev_id)}"[ \t]*$',
        rf'\g<1>{RELEASE_MARK}\n\g<1>applicationId "{app_id}"',
        f'applicationId "{dev_id}" line ({unstamped})',
        gradle,
    )
    text = _replace_once(
        text,
        r"^(\s*)versionCode\s+\d+\s*$",
        rf"\g<1>versionCode {code}",
        "versionCode line",
        gradle,
    )
    text = _replace_once(
        text,
        r'^(\s*)versionName\s+"[^"\n]*"\s*$',
        rf'\g<1>versionName "{version}"',
        "versionName line",
        gradle,
    )

    strings_file = android / "app" / "src" / "main" / "res" / "values" / "strings.xml"
    strings = strings_file.read_text(encoding="utf-8")
    for dev, release in zip(_string_lines(dev_id, dev_name), _string_lines(app_id, app_name)):
        if strings.count(dev) != 1:
            raise ValueError(
                f"{strings_file}: expected one {dev}, found {strings.count(dev)} ({unstamped})"
            )
        strings = strings.replace(dev, release)

    wrapper = android / "gradle" / "wrapper" / "gradle-wrapper.properties"
    props = wrapper.read_text(encoding="utf-8")
    if re.search(r"^distributionSha256Sum=", props, flags=re.MULTILINE):
        raise ValueError(f"{wrapper}: already holds a distributionSha256Sum")
    url = re.search(r"^distributionUrl=(\S+)$", props, flags=re.MULTILINE)
    name = url.group(1).rsplit("/", 1)[-1] if url else ""
    if name not in GRADLE_DISTRIBUTIONS:
        raise ValueError(
            f"{wrapper}: the wrapper names {name or 'no distribution'}, which has no checksum in"
            " GRADLE_DISTRIBUTIONS: add the one Gradle publishes beside it"
        )

    gradle.write_text(text, encoding="utf-8")
    strings_file.write_text(strings, encoding="utf-8")
    wrapper.write_text(
        props.rstrip("\n") + f"\ndistributionSha256Sum={GRADLE_DISTRIBUTIONS[name]}\n",
        encoding="utf-8",
    )
    return version, code, app_id


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: stamp_android.py <android-dir> <version>", file=sys.stderr)
        return 2
    try:
        version, code, app_id = stamp(Path(argv[0]), argv[1])
    except (OSError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"applicationId {app_id}, versionName {version}, versionCode {code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
