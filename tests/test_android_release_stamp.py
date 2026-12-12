"""The Android release build's stamp (``scripts/stamp_android.py``): the release's version
as versionName, a versionCode that only grows, and the Gradle wrapper held to its checksum."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stamp_android.py"
_spec = importlib.util.spec_from_file_location("stamp_android", _SCRIPT)
assert _spec and _spec.loader
stamp_android = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stamp_android)

#: The lines of Capacitor 8.6's Android template the stamp rewrites, as `cap add` and its copy hook
#: (`mobile/scripts/androidDevIdentity.mjs`) leave them: a dev build's id and name.
_BUILD_GRADLE = """apply plugin: 'com.android.application'

android {
    namespace = "dev.personalclaw.companion"
    defaultConfig {
        applicationId "dev.personalclaw.companion.dev"
        versionCode 1
        versionName "1.0"
    }
}
"""
_STRINGS = """<?xml version='1.0' encoding='utf-8'?>
<resources>
    <string name="app_name">PersonalClaw Dev</string>
    <string name="title_activity_main">PersonalClaw Dev</string>
    <string name="package_name">dev.personalclaw.companion.dev</string>
    <string name="custom_url_scheme">dev.personalclaw.companion.dev</string>
</resources>
"""
#: The config `cap copy` writes into the project's assets: the app's own, the release identity.
_CONFIG = '{\n\t"appId": "dev.personalclaw.companion",\n\t"appName": "PersonalClaw"\n}\n'
_WRAPPER = """distributionBase=GRADLE_USER_HOME
distributionUrl=https\\://services.gradle.org/distributions/gradle-8.14.3-all.zip
validateDistributionUrl=true
"""


def _android(
    tmp_path: Path,
    gradle: str = _BUILD_GRADLE,
    wrapper: str = _WRAPPER,
    strings: str = _STRINGS,
    config: str | None = _CONFIG,
) -> Path:
    main = tmp_path / "app" / "src" / "main"
    (main / "res" / "values").mkdir(parents=True)
    (main / "assets").mkdir()
    (tmp_path / "app" / "build.gradle").write_text(gradle)
    (main / "res" / "values" / "strings.xml").write_text(strings)
    if config is not None:
        (main / "assets" / "capacitor.config.json").write_text(config)
    (tmp_path / "gradle" / "wrapper").mkdir(parents=True)
    (tmp_path / "gradle" / "wrapper" / "gradle-wrapper.properties").write_text(wrapper)
    return tmp_path


def _files(android: Path) -> dict[str, str]:
    return {
        str(p.relative_to(android)): p.read_text()
        for p in sorted(android.rglob("*"))
        if p.is_file()
    }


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


def test_the_stamp_gives_a_dev_build_the_release_identity(tmp_path, capsys):
    """Only a release build takes the release's id and name: every other build is a dev build,
    so it installs beside the release app and can never stand in the way of its update."""
    # closest: test_the_stamp_writes_the_version_and_the_wrappers_checksum; not extended because
    # it reads the version and wrapper lines, and this the id, the name and what the stamp says
    android = _android(tmp_path)
    assert stamp_android.main([str(android), "0.4.5"]) == 0
    gradle = (android / "app" / "build.gradle").read_text()
    assert (
        f"        {stamp_android.RELEASE_MARK}\n"
        '        applicationId "dev.personalclaw.companion"\n'
    ) in gradle
    assert ".dev" not in gradle and '    namespace = "dev.personalclaw.companion"\n' in gradle
    strings = (android / "app" / "src" / "main" / "res" / "values" / "strings.xml").read_text()
    assert strings == _STRINGS.replace("PersonalClaw Dev", "PersonalClaw").replace(
        "companion.dev", "companion"
    )
    assert "applicationId dev.personalclaw.companion" in capsys.readouterr().out


def test_the_stamp_writes_a_name_as_capacitor_escapes_it(tmp_path):
    # closest: test_the_stamp_gives_a_dev_build_the_release_identity; not extended because that
    # compares the whole strings.xml for the plain name, and this plants a name that needs escaping
    name = "Tom & Jerry's"
    xml = "Tom &amp; Jerry\\'s"
    android = _android(
        tmp_path,
        strings=_STRINGS.replace("PersonalClaw Dev", f"{xml} Dev"),
        config=_CONFIG.replace('"PersonalClaw"', json.dumps(name)),
    )
    assert stamp_android.main([str(android), "0.4.5"]) == 0
    strings = (android / "app" / "src" / "main" / "res" / "values" / "strings.xml").read_text()
    assert f'<string name="app_name">{xml}</string>' in strings
    # A backslash is escaped before the quotes are, so a quote's escape stays one.
    assert stamp_android.xml_name('a\\"b') == 'a\\\\\\"b'


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"gradle": _BUILD_GRADLE.replace("        versionCode 1\n", "")}, "one versionCode line"),
        (
            {
                "gradle": _BUILD_GRADLE.replace(
                    "versionName", 'versionName "2"\n        versionName'
                )
            },
            "one versionName line",
        ),
        ({"wrapper": _WRAPPER.replace("8.14.3", "8.99.0")}, "no checksum"),
        ({"wrapper": _WRAPPER + "distributionSha256Sum=00\n"}, "already holds"),
        # `cap add` with no copy hook: the release's id on a build that is not a release's.
        ({"gradle": _BUILD_GRADLE.replace("companion.dev", "companion")}, "a dev build"),
        ({"strings": _STRINGS.replace("PersonalClaw Dev", "PersonalClaw")}, "a dev build"),
        (
            {
                "gradle": _BUILD_GRADLE.replace(
                    "        applicationId",
                    f"        {stamp_android.RELEASE_MARK}\n        applicationId",
                )
            },
            "already stamped",
        ),
        ({"config": None}, "capacitor.config.json"),
        ({"config": '{"appId": "dev.personalclaw.companion"}'}, "no appId and appName"),
        # Capacitor writes a backslash into strings.xml as it is; Android reads it as an escape.
        (
            {"config": '{"appId": "dev.personalclaw.companion", "appName": "Claw\\\\Box"}'},
            "backslash",
        ),
    ],
    ids=[
        "no versionCode",
        "two versionNames",
        "an unknown distribution",
        "a checksum already",
        "the release id unstamped",
        "the release name unstamped",
        "stamped already",
        "no copied config",
        "a config with no name",
        "a name with a backslash",
    ],
)
def test_a_template_the_stamp_does_not_know_stops_the_build(tmp_path, capsys, change, said):
    android = _android(tmp_path, **change)
    before = _files(android)
    assert stamp_android.main([str(android), "0.4.3"]) == 1
    assert said in capsys.readouterr().err
    assert _files(android) == before, "a refused stamp writes nothing"
