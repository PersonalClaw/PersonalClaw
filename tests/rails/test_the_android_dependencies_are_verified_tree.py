"""The Android release build holds every library and plugin Gradle resolves to a committed sha256.

The release build (``.github/workflows/android-apk.yml``) regenerates ``mobile/android``, copies
``mobile/gradle-verification/verification-metadata.xml`` into its ``gradle/`` folder, and runs
Gradle with dependency verification strict, so a download whose bytes differ from the record, or
one the record doesn't hold, stops the build (docs/maintainers/mobile-release.md). The record was
written by Gradle on a runner and checked from a second network. This holds it to its shape: every
artifact is pinned by its sha256, and nothing stands in for a pin. No publisher's key is trusted,
since a trusted key would pass a signed artifact with no pin, including one the record has never
seen, and no artifact is trusted unverified. The build copies the record in after the
regeneration and runs Gradle strict.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.quick


ROOT = Path(__file__).resolve().parents[2]
RECORD = ROOT / "mobile" / "gradle-verification"
METADATA = RECORD / "verification-metadata.xml"
WORKFLOW = ROOT / ".github" / "workflows" / "android-apk.yml"
NS = {"g": "https://schema.gradle.org/dependency-verification"}
SHA256 = f"{{{NS['g']}}}sha256"
COPY = "cp mobile/gradle-verification/verification-metadata.xml mobile/android/gradle/"


def _root() -> ET.Element:
    return ET.parse(METADATA).getroot()


def test_the_record_verifies_metadata_and_trusts_no_key():
    config = _root().find("g:configuration", NS)
    assert config is not None, f"{METADATA.relative_to(ROOT)} has no configuration"
    assert config.findtext("g:verify-metadata", namespaces=NS) == "true"
    assert (
        config.findtext("g:verify-signatures", namespaces=NS) == "false"
    ), "keys stand in for pins"
    for kind in ("trusted-keys", "ignored-keys", "trusted-artifacts", "key-servers"):
        assert config.find(f"g:{kind}", NS) is None, f"the record has {kind}"
    assert not list(_root().iterfind(".//g:pgp", NS)), "an artifact is held to a key, not a pin"


def test_the_record_is_the_one_file_of_its_folder():
    held = sorted(p.name for p in RECORD.iterdir())
    assert held == ["verification-metadata.xml"], f"{RECORD.relative_to(ROOT)} holds {held}"


def test_every_artifact_is_pinned_by_a_sha256_alone():
    artifacts = list(_root().iterfind("g:components/g:component/g:artifact", NS))
    assert artifacts, "the record pins no artifact"
    for artifact in artifacts:
        name = artifact.get("name")
        checks = list(artifact)
        assert checks and all(c.tag == SHA256 for c in checks), f"{name} is not held to sha256"
        for check in checks:
            assert re.fullmatch(r"[0-9a-f]{64}", check.get("value") or ""), name
            assert not list(check), f"{name} also trusts another checksum"


def test_the_release_build_copies_the_record_in_and_runs_gradle_strict():
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]
    runs = [" ".join(str(s.get("run", "")).split()) for s in steps]
    added = next(i for i, r in enumerate(runs) if r == "npm run add:android --workspace mobile")
    copied = [i for i, r in enumerate(runs) if r == COPY]
    gradle = [i for i, r in enumerate(runs) if "./gradlew" in r]
    assert copied and gradle, "the build does not copy the record in, or runs no Gradle"
    assert added < copied[0] < gradle[0], "the record is not copied in between cap add and Gradle"
    for i in gradle:
        assert "--dependency-verification strict" in runs[i], runs[i]
        assert "--write-verification-metadata" not in runs[i], "the build rewrites its record"
    named = [r for r in runs if "verification-metadata" in r or "verification-keyring" in r]
    assert named == [COPY], f"another step touches the record: {named}"
