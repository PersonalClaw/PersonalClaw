"""Check a Gradle dependency-verification record against the public repositories, over this network.

The Android release build holds every library and plugin Gradle resolves to
``mobile/gradle-verification/verification-metadata.xml`` (docs/maintainers/mobile-release.md).
That record is written by Gradle on a runner, so a refreshed one is checked from a second network
before it is committed: this streams every artifact the record pins by sha256 from Google's Maven
repository, Maven Central and the Gradle plugin portal, hashes it, and compares. Nothing it
downloads is written to disk or run. Each request is a line of the log.

    python3 -I mobile/scripts/check_gradle_record.py <verification-metadata.xml> <downloads.log>

Exit status 0 when every pinned artifact matches, 1 when one differs or is found nowhere.
Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import TextIO

NS = {"g": "https://schema.gradle.org/dependency-verification"}
#: The repositories the Capacitor template's build resolves from, in the order it asks them.
REPOSITORIES = (
    "https://dl.google.com/dl/android/maven2",
    "https://repo.maven.apache.org/maven2",
    "https://plugins.gradle.org/m2",
)


def pinned(metadata: str) -> dict[tuple[str, str, str, str], str]:
    """Every artifact the record pins by sha256: (group, name, version, file) to its digest."""
    pins = {}
    for component in ET.parse(metadata).getroot().iterfind("g:components/g:component", NS):
        gav = (component.get("group"), component.get("name"), component.get("version"))
        for artifact in component.iterfind("g:artifact", NS):
            for check in artifact.iterfind("g:sha256", NS):
                pins[(*gav, artifact.get("name"))] = check.get("value")
    return pins


def _get(url: str, log: TextIO) -> bytes | None:
    request = urllib.request.Request(url, headers={"User-Agent": "gradle-record-check"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            data = response.read()
    except urllib.error.HTTPError as exc:
        print(f"{exc.code} {url}", file=log, flush=True)
        return None
    print(f"200 {len(data)} {hashlib.sha256(data).hexdigest()} {url}", file=log, flush=True)
    return data


def fetch(group: str, name: str, version: str, file: str, log: TextIO) -> bytes | None:
    """The artifact's bytes from the first repository that has it. A Gradle module may name its
    file differently from the path it is published at, so a miss reads the module's own record."""
    for repository in REPOSITORIES:
        folder = f"{repository}/{group.replace('.', '/')}/{name}/{version}"
        data = _get(f"{folder}/{file}", log)
        if data is not None:
            return data
        module = _get(f"{folder}/{name}-{version}.module", log)
        if module is None:
            continue
        for variant in json.loads(module).get("variants", []):
            for entry in variant.get("files", []):
                if entry.get("name") == file and entry.get("url") != file:
                    data = _get(f"{folder}/{entry['url']}", log)
                    if data is not None:
                        return data
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_gradle_record.py <verification-metadata.xml> <downloads.log>")
        return 2
    pins = pinned(argv[0])
    bad = 0
    with open(argv[1], "w", encoding="utf-8") as log:
        for (group, name, version, file), want in sorted(pins.items()):
            data = fetch(group, name, version, file, log)
            if data is None:
                print(f"found nowhere: {group}:{name}:{version} {file}")
                bad += 1
            elif hashlib.sha256(data).hexdigest() != want:
                print(f"differs: {group}:{name}:{version} {file}: the record has {want}")
                bad += 1
    print(f"{len(pins) - bad} of {len(pins)} pinned artifacts match the public repositories")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
