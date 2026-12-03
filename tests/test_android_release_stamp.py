"""The Android release build's stamp (``scripts/stamp_android.py``): the release's version
as versionName, a versionCode that only grows, and the Gradle wrapper held to its checksum."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.quick


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stamp_android.py"
_spec = importlib.util.spec_from_file_location("stamp_android", _SCRIPT)
assert _spec and _spec.loader
stamp_android = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stamp_android)

#: The lines of Capacitor 8.6's Android template the stamp rewrites, as `cap add` writes them.
_BUILD_GRADLE = """apply plugin: 'com.android.application'

android {
    defaultConfig {
        applicationId "dev.personalclaw.companion"
        versionCode 1
        versionName "1.0"
    }
}
"""
_WRAPPER = """distributionBase=GRADLE_USER_HOME
distributionUrl=https\\://services.gradle.org/distributions/gradle-8.14.3-all.zip
validateDistributionUrl=true
"""


def _android(tmp_path: Path, gradle: str = _BUILD_GRADLE, wrapper: str = _WRAPPER) -> Path:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "build.gradle").write_text(gradle)
    (tmp_path / "gradle" / "wrapper").mkdir(parents=True)
    (tmp_path / "gradle" / "wrapper" / "gradle-wrapper.properties").write_text(wrapper)
    return tmp_path


def test_each_release_in_order_has_a_larger_version_code():
    order = [
        "0.1.0",
        "0.4.2",
        "0.4.3-alpha",
        "0.4.3-alpha.1",
        "0.4.3-beta.1",
        "0.4.3-beta.2",
        "0.4.3-rc",
        "0.4.3-rc.1",
        "0.4.3-rc.32",
        "0.4.3",
        "0.4.4",
        "0.5.0",
        "0.9.9",
        "0.10.0",
        "0.999.999",
        "1.0.0-alpha",
        "1.0.0-rc.32",
        "1.0.0",
        "1.0.1",
        "1.1.0",
        "20.999.999",
    ]
    codes = [stamp_android.version_code(v) for v in order]
    assert codes == sorted(codes) and len(set(codes)) == len(codes)
    # ((major * 1000 + minor) * 1000 + patch) * 100 + stage: a minor or patch of 10 or more never
    # reaches the next major's codes, and the largest version fits under Google Play's cap.
    assert stamp_android.version_code("0.4.3") == 400399
    assert stamp_android.version_code("0.10.0") == 1000099
    assert stamp_android.version_code("1.0.0") == 100000099
    assert stamp_android.version_code("20.999.999") == 2099999999 <= 2_100_000_000


@pytest.mark.parametrize(
    "version",
    [
        "0.4",
        "v0.4.3",
        "0.4.3-dev.1",
        # A bare stage is its first, so a number 0 would share its code.
        "0.4.3-alpha.0",
        "0.4.3-rc.0",
        "0.4.3-alpha.33",
        "0.4.3-beta.33",
        "0.4.3-rc.33",
        "0.1000.0",
        "0.0.1000",
        "0.4.3+build",
        "21.0.0",
    ],
)
def test_a_version_with_no_place_in_the_order_has_no_version_code(version):
    with pytest.raises(ValueError):
        stamp_android.version_code(version)


def test_the_stamp_writes_the_version_and_the_wrappers_checksum(tmp_path):
    android = _android(tmp_path)
    assert stamp_android.main([str(android), "0.4.3"]) == 0
    gradle = (android / "app" / "build.gradle").read_text()
    assert "        versionCode 400399\n" in gradle
    assert '        versionName "0.4.3"\n' in gradle
    props = (android / "gradle" / "wrapper" / "gradle-wrapper.properties").read_text()
    assert props.endswith(
        "distributionSha256Sum="
        "ed1a8d686605fd7c23bdf62c7fc7add1c5b23b2bbc3721e661934ef4a4911d7c\n"
    )


@pytest.mark.parametrize(
    ("gradle", "wrapper", "said"),
    [
        (_BUILD_GRADLE.replace("        versionCode 1\n", ""), _WRAPPER, "one versionCode line"),
        (
            _BUILD_GRADLE.replace("versionName", 'versionName "2"\n        versionName'),
            _WRAPPER,
            "one versionName line",
        ),
        (_BUILD_GRADLE, _WRAPPER.replace("8.14.3", "8.99.0"), "no checksum"),
        (_BUILD_GRADLE, _WRAPPER + "distributionSha256Sum=00\n", "already holds"),
    ],
    ids=["no versionCode", "two versionNames", "an unknown distribution", "a checksum already"],
)
def test_a_template_the_stamp_does_not_know_stops_the_build(
    tmp_path, capsys, gradle, wrapper, said
):
    assert stamp_android.main([str(_android(tmp_path, gradle, wrapper)), "0.4.3"]) == 1
    assert said in capsys.readouterr().err
