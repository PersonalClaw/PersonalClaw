"""The Android icon set the release build copies in is committed whole.

The release build (``.github/workflows/android-apk.yml``) regenerates ``mobile/android`` and copies
``mobile/assets/android/res`` over it, so it runs no image tool: the set was generated once from
``mobile/assets`` with ``@capacitor/assets`` and committed (docs/maintainers/mobile-release.md).
A density the set lacks would ship Capacitor's template icon at that density with the brand's at
the others, and no build would say so. This holds the set to every file the generator writes:
the launcher icon, its round form and its adaptive layers at each density, the adaptive icon's
two descriptors, and the splash in each orientation, theme and density.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.quick


ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "mobile" / "assets" / "android" / "res"
DENSITIES = ("ldpi", "mdpi", "hdpi", "xhdpi", "xxhdpi", "xxxhdpi")
LAUNCHER = ("ic_launcher.png", "ic_launcher_round.png", "ic_launcher_foreground.png",
            "ic_launcher_background.png")  # fmt: skip


def expected() -> set[str]:
    """Every file ``@capacitor/assets generate --android`` writes, by its path under ``res``."""
    files = {f"mipmap-{d}/{name}" for d in DENSITIES for name in LAUNCHER}
    files |= {"mipmap-anydpi-v26/ic_launcher.xml", "mipmap-anydpi-v26/ic_launcher_round.xml"}
    files |= {"drawable/splash.png", "drawable-night/splash.png"}
    files |= {
        f"drawable-{orientation}{night}-{d}/splash.png"
        for orientation in ("port", "land")
        for night in ("", "-night")
        for d in DENSITIES
    }
    return files


def test_the_committed_icon_set_holds_every_file_the_generator_writes():
    assert RES.is_dir(), f"{RES.relative_to(ROOT)} is missing: the release build copies it in"
    held = {p.relative_to(RES).as_posix() for p in RES.rglob("*") if p.is_file()}
    missing = sorted(expected() - held)
    assert not missing, f"the committed icon set lacks {missing}"
    extra = sorted(held - expected())
    assert not extra, f"the committed icon set holds files the generator does not write: {extra}"


def test_no_committed_icon_is_empty():
    empty = sorted(p.relative_to(RES).as_posix() for p in RES.rglob("*") if p.is_file()
                   and p.stat().st_size == 0)  # fmt: skip
    assert not empty, f"empty files in the committed icon set: {empty}"


def test_the_release_build_copies_the_set_in_after_the_regeneration():
    workflow = (ROOT / ".github" / "workflows" / "android-apk.yml").read_text(encoding="utf-8")
    regenerated = workflow.find("npm run add:android --workspace mobile")
    copied = workflow.find("cp -R mobile/assets/android/res/. mobile/android/app/src/main/res/")
    assert regenerated != -1, "the release build no longer regenerates the Android project"
    assert copied > regenerated, "the release build does not copy the icon set in after `cap add`"
