"""Stamp a generated Android project (``mobile/android``) for a release build.

``cap add android`` writes the template's ``versionCode 1`` and ``versionName "1.0"`` into
``app/build.gradle``, and a Gradle wrapper that downloads its distribution with no checksum
(docs/maintainers/mobile-release.md). A release APK carries the release's version as its
versionName, and a versionCode derived from it that only grows from one release to the next, so
Android installs a newer release over an older one and refuses the reverse. The wrapper is held
to the checksum Gradle publishes for the distribution it names, so a changed download fails the
build instead of running in it.

    python3 -I mobile/scripts/stamp_android.py <android-dir> <version>

*version* is the release's version as ``scripts/release_tags.py`` yields it: ``X.Y.Z``, or
``X.Y.Z-alpha.N``, ``-beta.N`` or ``-rc.N``, where a bare stage (``-rc``) is its first and N
starts at 1, so no two spellings share a code. Any other prerelease is refused: it has no place
in the order.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

#: The checksum Gradle publishes beside each distribution the Capacitor template may name
#: (``https://services.gradle.org/distributions/<file>.sha256``). A template naming another one
#: stops the build until its checksum is added here.
GRADLE_DISTRIBUTIONS = {
    "gradle-8.14.3-all.zip": "ed1a8d686605fd7c23bdf62c7fc7add1c5b23b2bbc3721e661934ef4a4911d7c",
}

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


def _replace_once(text: str, pattern: str, replacement: str, what: str, path: Path) -> str:
    stamped, count = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"{path}: expected one {what}, found {count}")
    return stamped


def stamp(android: Path, version: str) -> tuple[str, int]:
    """Write *version* and its versionCode into *android*'s ``app/build.gradle``, and the
    checksum of the distribution its wrapper names into ``gradle-wrapper.properties``."""
    code = version_code(version)
    gradle = android / "app" / "build.gradle"
    text = gradle.read_text(encoding="utf-8")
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
    gradle.write_text(text, encoding="utf-8")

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
    wrapper.write_text(
        props.rstrip("\n") + f"\ndistributionSha256Sum={GRADLE_DISTRIBUTIONS[name]}\n",
        encoding="utf-8",
    )
    return version, code


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: stamp_android.py <android-dir> <version>", file=sys.stderr)
        return 2
    try:
        version, code = stamp(Path(argv[0]), argv[1])
    except (OSError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"versionName {version}, versionCode {code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
