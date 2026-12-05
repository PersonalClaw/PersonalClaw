"""node-gyp builds nothing while the lock overrides its tar to 8.

The root ``package.json`` overrides tar to exactly 8.0.2 for the three build tools that unpack
with it, ``@capacitor/cli``, ``app-builder-lib`` and ``node-gyp``, past their ``^7.5`` ranges,
because tar 8.0.2 fixes every advisory the audit waived for their tar 7. Two of the three call
tar 8 the way it works. node-gyp 12's default header download does not: it pipes the download
into ``tar.extract({strip, cwd, filter, onwarn})`` with neither ``file`` nor ``input``, and tar
8's ``extract`` returns a promise that rejects with "extract needs input or file". Upstream's
open fix is nodejs/node-gyp#3396. Once a node-gyp release carries it, the override and this test
are re-derived together.

Until then node-gyp must never start. It starts in two ways, and this holds both:

- ``@electron/rebuild``, which electron-builder runs over the desktop app, builds the desktop
  app's production and optional dependencies that hold native code. So the desktop app has no
  production or optional dependency, the tracked tree has no ``binding.gyp``, and the lock holds
  no dependent of node-gyp (in any dependency field) but ``@electron/rebuild``.
- ``npm ci`` runs a package's install scripts, and runs ``node-gyp rebuild`` for one that ships a
  ``binding.gyp`` with no install script of its own; npm then finds the lock's node-gyp, the one
  on tar 8. The lock marks every such package ``hasInstallScript``, so the packages it marks are
  held to the ones read here, by name and version, each with what its script does.

It also holds the override to its shape. Exactly 8.0.2 under each of the three tools, no tar
override anywhere else in the block, at any depth, and no package in the lock depending on tar
but the three, at the versions whose calls were read. npm applies a tool's override to the
tool's whole subtree, so a new tar consumer under one of them, or another copy of a tool, would be
moved to 8 with no one reading how it calls tar; it shows here instead. Each check is shown red
by a plant below.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.quick

_REPO = Path(__file__).resolve().parents[1]

#: The build tools whose tar the root package.json overrides, and the version they take.
_TOOLS = ("@capacitor/cli", "app-builder-lib", "node-gyp")
_TAR = "8.0.2"

#: The versions of the three whose tar calls were read against tar 8: the lock's only dependents
#: of tar.
_TAR_DEPENDENTS = ("@capacitor/cli@8.6.0", "app-builder-lib@26.18.1", "node-gyp@12.4.0")

#: The one dependent of node-gyp the lock may hold.
_REBUILD = "node_modules/@electron/rebuild"

_DEPENDENCY_FIELDS = ("dependencies", "optionalDependencies", "peerDependencies", "devDependencies")

#: Every package the lock marks ``hasInstallScript``, by name and version ("" is the root), and
#: what its script does. None runs node-gyp.
_INSTALL_SCRIPTS = {
    "": "postinstall: sh scripts/install_git_hooks.sh",
    "electron-winstaller@5.4.0": "install: node ./script/select-7z-arch.js",
    "esbuild@0.25.12": "postinstall: node install.js, which places its prebuilt binary",
    "esbuild@0.28.2": "postinstall: node install.js, which places its prebuilt binary",
    "fsevents@2.3.3": (
        "none: 2.3.3's package holds a prebuilt fsevents.node, no install script and no"
        " binding.gyp; the lock's mark comes from the registry's record, which lists one"
    ),
}


def _name(key: str) -> str:
    """The package name of a lock ``packages`` key ("" for the root)."""
    return key.rpartition("node_modules/")[2]


def _ident(key: str, entry: Mapping[str, Any]) -> str:
    """``name@version`` of a lock ``packages`` entry, or "" for the root."""
    return f"{_name(key)}@{entry.get('version')}" if key else ""


def override_problems(overrides: Mapping[str, Any]) -> list[str]:
    """The root ``overrides`` block's tar entries, against exactly 8.0.2 under each tool and none
    anywhere else, at any depth."""
    bad: list[str] = []
    for tool in _TOOLS:
        scoped = overrides.get(tool)
        got = scoped.get("tar") if isinstance(scoped, Mapping) else None
        if got != _TAR:
            bad.append(f'overrides["{tool}"]["tar"] is {got!r}, not exactly "{_TAR}"')

    def walk(block: Mapping[str, Any], path: tuple[str, ...]) -> None:
        for key, value in block.items():
            if key == "tar" or key.startswith("tar@"):
                if not (key == "tar" and len(path) == 1 and path[0] in _TOOLS):
                    where = "".join(f'["{p}"]' for p in (*path, key))
                    bad.append(f"a tar override outside the three build tools: overrides{where}")
            elif isinstance(value, Mapping):
                walk(value, (*path, key))

    walk(overrides, ())
    return bad


def node_gyp_problems(
    desktop: Mapping[str, Any], tracked: Iterable[str], lock: Mapping[str, Any]
) -> list[str]:
    """What would make node-gyp start under the override: a desktop production or optional
    dependency, a tracked ``binding.gyp``, a node-gyp dependent other than ``@electron/rebuild``,
    or a package with an install script this file has not read.
    """
    bad: list[str] = []
    for field in ("dependencies", "optionalDependencies"):
        if desktop.get(field):
            bad.append(f"desktop/package.json has {field}: {sorted(desktop[field])}")
    bad += [
        f"{path} is tracked"
        for path in sorted(tracked)
        if path == "binding.gyp" or path.endswith("/binding.gyp")
    ]
    for key, entry in (lock.get("packages") or {}).items():
        if not isinstance(entry, Mapping):
            continue
        if key != _REBUILD:
            for field in _DEPENDENCY_FIELDS:
                if "node-gyp" in (entry.get(field) or {}):
                    bad.append(f"{key or '(the root)'} depends on node-gyp ({field})")
        if entry.get("hasInstallScript") and _ident(key, entry) not in _INSTALL_SCRIPTS:
            bad.append(
                f"{key or '(the root)'} ({_ident(key, entry)}) has an install script this test"
                " has not read"
            )
    return bad


def tar_dependent_problems(lock: Mapping[str, Any]) -> list[str]:
    """The lock's dependents of tar, by name and version, against exactly the three build tools at
    the versions read. Two copies of one tool count as two."""
    found = [
        _ident(key, entry)
        for key, entry in (lock.get("packages") or {}).items()
        if isinstance(entry, Mapping)
        and any("tar" in (entry.get(field) or {}) for field in _DEPENDENCY_FIELDS)
    ]
    want = set(_TAR_DEPENDENTS)
    bad = [f"{ident or '(the root)'} depends on tar" for ident in sorted(set(found) - want)]
    bad += [
        f"{ident} is in the lock {found.count(ident)} times"
        for ident in sorted(want)
        if found.count(ident) > 1
    ]
    bad += [f"{ident} no longer depends on tar" for ident in sorted(want - set(found))]
    return bad


def _json(path: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((_REPO / path).read_text(encoding="utf-8"))
    return loaded


def _tracked() -> list[str]:
    """Every path git tracks in the repository."""
    out = subprocess.run(
        ["git", "-C", str(_REPO), "ls-files", "-z"], capture_output=True, check=True
    ).stdout
    return [path for path in out.decode("utf-8").split("\0") if path]


def test_the_tar_override_is_exactly_8_0_2_under_the_three_build_tools_alone() -> None:
    assert override_problems(_json("package.json").get("overrides") or {}) == []


def test_the_three_build_tools_are_the_only_dependents_of_tar() -> None:
    problems = tar_dependent_problems(_json("package-lock.json"))
    assert problems == [], (
        "the tar override reaches every package under the three tools: read how a new"
        f" dependent calls tar before it moves to 8, then re-derive this test: {problems}"
    )


def test_node_gyp_has_nothing_to_build_while_its_tar_is_overridden() -> None:
    lock = _json("package-lock.json")
    assert (lock.get("packages") or {}).get(
        _REBUILD
    ), "@electron/rebuild is gone from the lock: re-derive this test and the node-gyp override"
    problems = node_gyp_problems(_json("desktop/package.json"), _tracked(), lock)
    assert problems == [], (
        "node-gyp could start, and its header download fails on tar 8 until a node-gyp release"
        f" carries nodejs/node-gyp#3396: {problems}"
    )


_GOOD_OVERRIDES = {tool: {"tar": _TAR} for tool in _TOOLS}


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({**_GOOD_OVERRIDES, "node-gyp": {"tar": "^8.0.2"}}, id="a-range"),
        pytest.param({**_GOOD_OVERRIDES, "app-builder-lib": {}}, id="a-tool-left-out"),
        pytest.param(
            {k: v for k, v in _GOOD_OVERRIDES.items() if k != "@capacitor/cli"}, id="a-tool-gone"
        ),
        pytest.param({**_GOOD_OVERRIDES, "tar": _TAR}, id="unscoped"),
        pytest.param({**_GOOD_OVERRIDES, "tar@<8": _TAR}, id="unscoped-ranged"),
        pytest.param({**_GOOD_OVERRIDES, "some-new-tool": {"tar": _TAR}}, id="a-fourth-tool"),
        pytest.param(
            {**_GOOD_OVERRIDES, "electron-builder": {"app-builder-lib": {"tar": "7.5.21"}}},
            id="a-deeper-override",
        ),
        pytest.param(
            {**_GOOD_OVERRIDES, "node-gyp": {"tar": _TAR, "tar@7": _TAR}},
            id="a-ranged-key-in-a-tool",
        ),
    ],
)
def test_a_planted_override_out_of_shape_is_refused(overrides: dict[str, Any]) -> None:
    assert override_problems(_GOOD_OVERRIDES) == []
    assert override_problems(overrides)


_GOOD_LOCK = {
    "packages": {
        "": {"hasInstallScript": True},
        _REBUILD: {"dependencies": {"node-gyp": "^12.2.0"}},
        "node_modules/esbuild": {"version": "0.25.12", "hasInstallScript": True},
        "web/node_modules/esbuild": {"version": "0.28.2", "hasInstallScript": True},
        "node_modules/fsevents": {"version": "2.3.3", "hasInstallScript": True},
    }
}


@pytest.mark.parametrize(
    ("desktop", "tracked", "lock"),
    [
        pytest.param(
            {"dependencies": {"left-pad": "1.3.0"}}, [], _GOOD_LOCK, id="desktop-dependency"
        ),
        pytest.param(
            {"optionalDependencies": {"fsevents": "2.3.3"}}, [], _GOOD_LOCK, id="desktop-optional"
        ),
        pytest.param({}, ["native/addon/binding.gyp"], _GOOD_LOCK, id="a-binding-gyp"),
        pytest.param({}, ["binding.gyp"], _GOOD_LOCK, id="a-root-binding-gyp"),
        pytest.param(
            {},
            [],
            {
                "packages": {
                    **_GOOD_LOCK["packages"],
                    "node_modules/prebuild-install": {"optionalDependencies": {"node-gyp": "^10"}},
                }
            },
            id="another-node-gyp-dependent",
        ),
        pytest.param(
            {},
            [],
            {
                "packages": {
                    **_GOOD_LOCK["packages"],
                    "": {"hasInstallScript": True, "peerDependencies": {"node-gyp": "*"}},
                }
            },
            id="the-root-as-a-dependent",
        ),
        pytest.param(
            {},
            [],
            {
                "packages": {
                    **_GOOD_LOCK["packages"],
                    "web": {"devDependencies": {"node-gyp": "^12.4.0"}},
                }
            },
            id="a-workspace-dev-dependent",
        ),
        pytest.param(
            {},
            [],
            {
                "packages": {
                    **_GOOD_LOCK["packages"],
                    "node_modules/better-sqlite3": {"version": "12.0.0", "hasInstallScript": True},
                }
            },
            id="a-new-install-script",
        ),
        pytest.param(
            {},
            [],
            {
                "packages": {
                    **_GOOD_LOCK["packages"],
                    "node_modules/x/node_modules/fsevents-ish": {"hasInstallScript": True},
                }
            },
            id="a-nested-install-script",
        ),
        pytest.param(
            {},
            [],
            {
                "packages": {
                    **_GOOD_LOCK["packages"],
                    "node_modules/chokidar/node_modules/fsevents": {
                        "version": "1.2.13",
                        "hasInstallScript": True,
                    },
                }
            },
            id="another-version-of-a-read-package",
        ),
    ],
)
def test_a_planted_way_for_node_gyp_to_start_is_refused(
    desktop: dict[str, Any], tracked: list[str], lock: dict[str, Any]
) -> None:
    assert node_gyp_problems({}, ["desktop/package.json", "src/gyp.txt"], _GOOD_LOCK) == []
    assert node_gyp_problems(desktop, tracked, lock)


_GOOD_TAR_LOCK = {
    "packages": {
        "": {"devDependencies": {"electron-builder": "^26"}},
        **{
            f"node_modules/{ident.rpartition('@')[0]}": {
                "version": ident.rpartition("@")[2],
                "dependencies": {"tar": "^7.5.3"},
            }
            for ident in _TAR_DEPENDENTS
        },
        "node_modules/tar": {"version": _TAR},
    }
}


@pytest.mark.parametrize(
    "lock",
    [
        pytest.param(
            {
                "packages": {
                    **_GOOD_TAR_LOCK["packages"],
                    "node_modules/@electron/get": {
                        "version": "4.0.0",
                        "dependencies": {"tar": "^7.4.0"},
                    },
                }
            },
            id="a-new-dependent-under-a-tool",
        ),
        pytest.param(
            {
                "packages": {
                    **_GOOD_TAR_LOCK["packages"],
                    "web/node_modules/archiver": {"optionalDependencies": {"tar": "^7"}},
                }
            },
            id="a-new-optional-dependent",
        ),
        pytest.param(
            {
                "packages": {
                    **_GOOD_TAR_LOCK["packages"],
                    "": {"devDependencies": {"tar": _TAR}},
                }
            },
            id="the-root-takes-tar",
        ),
        pytest.param(
            {
                "packages": {
                    k: v
                    for k, v in _GOOD_TAR_LOCK["packages"].items()
                    if k != "node_modules/node-gyp"
                }
            },
            id="a-tool-no-longer-takes-tar",
        ),
        pytest.param(
            {
                "packages": {
                    **_GOOD_TAR_LOCK["packages"],
                    "node_modules/electron-builder/node_modules/app-builder-lib": {
                        "version": "24.13.3",
                        "dependencies": {"tar": "^6.1.12"},
                    },
                }
            },
            id="an-older-copy-of-a-tool",
        ),
        pytest.param(
            {
                "packages": {
                    **_GOOD_TAR_LOCK["packages"],
                    "desktop/node_modules/node-gyp": {
                        "version": "12.4.0",
                        "dependencies": {"tar": "^7.5.4"},
                    },
                }
            },
            id="a-second-copy-of-a-tool-at-the-same-version",
        ),
    ],
)
def test_a_planted_tar_dependent_out_of_shape_is_refused(lock: dict[str, Any]) -> None:
    assert tar_dependent_problems(_GOOD_TAR_LOCK) == []
    assert tar_dependent_problems(lock)
