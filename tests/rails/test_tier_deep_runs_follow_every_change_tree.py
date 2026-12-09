# closest: web/src/test/tiers.test.ts; not extended because it reads tags, not what deep selects
# why: docs/architecture/testing.md#deep-runs-keep-every-reader-of-the-tree

from __future__ import annotations

import itertools
import json
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import route_census
import source_index

from tools.ci import tier, tier_desktop, tier_e2e, tier_web

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.quick


@pytest.fixture(scope="module")
def files() -> dict[str, tuple[str | None, bool]]:
    return tier_web.web_test_files(ROOT, source_index.web_files(), source_index.text)


def test_every_reader_of_the_tree_is_a_deep_file(files) -> None:
    readers = {p for p, (_, reads) in files.items() if reads}
    assert len(readers) > 100, "the census found almost no tree reader: the walk is wrong"
    quick = sorted(p for p in readers if files[p][0] != "deep")
    held = [p for p in quick if tier_web.held_rail(ROOT, p, source_index.text(ROOT / p))]
    assert sorted(set(quick) - set(held)) == [], (
        "a test that reads the source tree is deep (its tiers.txt line or tag), or a security"
        " rail held quick (`# security rail`, or a tag's `— a security rail ...`)"
    )


def _one_path_per_module(files) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(files):
        module = tier_web.module_of_path(path)
        assert module is not None, path
        out.setdefault(module, path)
    return out


def test_a_deep_run_of_any_web_module_takes_every_tree_rail(files) -> None:
    readers = sorted(p for p, (tier, reads) in files.items() if reads and tier == "deep")
    for module, sample in _one_path_per_module(files).items():
        chosen = set(tier_web.deep_files_for({module}, files))
        missing = [r for r in readers if r not in chosen]
        assert missing == [], f"a deep run of {module} (from {sample}) leaves out {missing[:3]}"


@pytest.mark.parametrize(
    "added",
    [
        "web/src/pages/aBrandNewPage/Thing.tsx",
        "web/src/ui/BrandNew.tsx",
        "web/src/lib/brandNew.ts",
        "web/src/newArea/index.ts",
        "web/src/main.tsx",
        "web/vitest.config.ts",
        "web/package.json",
    ],
)
def test_an_added_or_root_path_maps_to_a_module_that_takes_every_tree_rail(files, added) -> None:
    module = tier_web.module_of_path(added)
    assert module is not None and module.startswith("web"), added
    readers = {p for p, (tier, reads) in files.items() if reads and tier == "deep"}
    assert readers <= set(tier_web.deep_files_for({module}, files)), added


WHOLE_TREE_SAMPLES = [p if not p.endswith("/") else f"{p}aNewFile.yml" for p in tier_web.WHOLE_TREE]
WEB_ROOT_SAMPLES = ["web/package.json", "web/vite.config.ts", "web/vitest.config.ts"]
WEB_ROOT_SAMPLES.append("web/tsconfig.json")


def test_a_deep_run_of_a_page_or_lib_module_takes_its_areas_own_deep_tests(files) -> None:
    for area in ("web/pages", "web/lib"):
        own = {
            p
            for p, (tier, reads) in files.items()
            if tier == "deep" and not reads and tier_web.module_of_path(p) == area
        }
        assert own, f"no deep test of {area}'s own: the census is wrong"
        for module in (m for m in _one_path_per_module(files) if m.startswith(f"{area}/")):
            missing = sorted(own - set(tier_web.deep_files_for({module}, files)))
            assert missing == [], f"a deep run of {module} leaves out {missing[:3]}"


def test_a_deep_run_of_a_module_takes_the_deep_tests_that_import_it(files) -> None:
    deep = sorted(p for p, (tier, reads) in files.items() if tier == "deep" and not reads)
    reach = tier_web.reached_modules(ROOT, deep, source_index.text)
    crossing = [(t, sorted(reach[t] - {tier_web.module_of_path(t)})) for t in deep]
    crossing = [(t, ms) for t, ms in crossing if ms]
    assert len(crossing) > 100, "the import walk found almost no cross-module importer"
    for test, modules in crossing:
        for module in modules:
            assert test in tier_web.deep_files_for({module}, files, reach), (module, test)
    terminal = "web/src/app/aRunInTerminalGoesOnlyWhereItWasAsked.test.tsx"
    seen = tier_web.reached_modules(ROOT, [terminal], source_index.text)[terminal]
    assert "web/pages/terminal" in seen, "the walk misses a page import"


def test_a_web_root_change_takes_every_deep_file(files) -> None:
    deep = {p for p, (tier, _) in files.items() if tier == "deep"}
    assert set(tier_web.deep_files_for({tier_web.WEB}, files)) == deep
    for path in [*WHOLE_TREE_SAMPLES, *WEB_ROOT_SAMPLES]:
        assert tier_web.module_of_path(path) == tier_web.WEB, path
        assert set(tier_web.select_deep([], [path], files)[1]) == deep, path


def test_the_module_map_reads_its_shapes() -> None:
    assert tier_web.module_of_path("web/src/pages/chat/ChatPage.tsx") == "web/pages/chat"
    assert tier_web.module_of_path("web/src/lib/buddy/machine.ts") == "web/lib/buddy"
    assert tier_web.module_of_path("web/src/lib/api.ts") == "web/lib"
    assert tier_web.module_of_path("web/src/ui/Button.tsx") == "web/ui"
    assert tier_web.module_of_path("web/src/test/sourceTree.ts") == "web"
    assert tier_web.module_of_path("web/e2e/chat.spec.ts") is None
    assert tier_web.module_of_path("src/personalclaw/config/loader.py") == tier_web.RAILS
    assert tier_web.module_of_path("docs/maintainers/aNewNote.md") is None
    for half in (tier_web, tier_desktop, tier_e2e):
        assert half.module_of_path("some/unknown/thing.bin") is None, half.__name__
    assert tier.unmapped(["some/unknown/thing.bin"]) == ["some/unknown/thing.bin"]
    for path in map(source_index.rel, source_index.web_files()):
        assert (tier_web.module_of_path(path) or tier_e2e.module_of_path(path)) is not None, path


def _sample(spec: str) -> str:
    assert not spec.startswith(":"), f"{spec}: a magic pathspec needs a sample of its own"
    return f"{spec}aNewFile.txt" if spec.endswith("/") else spec


UNLISTED = ["docs/maintainers/aNewNote.md", "tests/test_a_new_python_test.py", "aNewRootFile.txt"]


def test_any_change_takes_every_tree_rail(files) -> None:
    specs = tier_web.outside_inputs(ROOT)
    assert "src/" in specs, "web-unit's inputs name the API's sources the web tests read"
    rails = tier_web.tree_rails(files)
    assert len(rails) > 100, "the census found almost no deep tree rail"
    for path in [*map(_sample, specs), *UNLISTED]:
        _, chosen = tier_web.select_deep([], [path], files)
        assert set(rails) <= set(chosen), f"a change to {path} leaves out the tree rails"
    for path in UNLISTED:
        assert tier_web.select_deep([], [path], files) == (set(), rails), path
    assert tier_web.select_deep([], [], files) == (set(), [])


def test_a_desktop_change_or_a_file_the_desktop_tests_read_takes_its_deep_files() -> None:
    specs = tier_desktop.outside_inputs(ROOT)
    assert "web/src/" in specs, "desktop-unit's inputs name the web sources the shell loads"
    tiers = tier_desktop.desktop_test_files(ROOT)
    assert sorted(p for p, t in tiers.items() if t is None) == [], "a desktop test says its tier"
    for path in ["desktop/main.js", "desktop/aNewModule.js", *map(_sample, specs)]:
        assert tier_desktop.takes_deep([], [path], specs), path
    for path in WHOLE_TREE_SAMPLES:
        assert tier_desktop.module_of_path(path) == "desktop", path
        assert tier_desktop.takes_deep([], [path], specs), path
    assert tier_desktop.takes_deep(["desktop"], [], specs)
    assert not tier_desktop.takes_deep([], ["docs/maintainers/aNewNote.md"], specs)


def test_any_change_takes_the_desktops_source_pins() -> None:
    pins = tier_desktop.tree_pins(ROOT)
    assert len(pins) >= 8, f"the desktop's source pins went missing: {pins}"
    for path in UNLISTED:
        (step,) = tier_desktop.plan("deep", [], [path], ROOT)
        assert list(step.paths) == pins and "source pins" in step.label, path
        assert step.argv[-len(pins) :] == tuple(p[len("desktop/") :] for p in pins), path
    assert tier_desktop.plan("deep", [], [], ROOT) == []
    (whole,) = tier_desktop.plan("deep", [], ["desktop/main.js"], ROOT)
    assert set(pins) <= set(_desktop_deep_top()) and whole.files == len(_desktop_deep_top())


def _desktop_deep_top() -> list[str]:
    tiers = tier_desktop.desktop_test_files(ROOT)
    return [p for p, t in tiers.items() if t == "deep" and not p.startswith(tier_desktop.BUILT)]


@pytest.mark.parametrize(
    ("note", "pin"),
    [
        ("source pin", True),
        ("Source pin: the tray's menu", True),
        ("electron", False),
        ("launches Electron", False),
        ("gateway", False),
        ("starts a gateway", False),
        ("security per PR", False),
        ("", True),
        ("slow", True),
    ],
)
def test_a_desktop_deep_file_with_no_known_reason_is_a_source_pin(note, pin) -> None:
    assert tier_desktop.is_pin(note) is pin, note


def test_a_deep_run_of_any_web_module_takes_the_browser_journeys(files) -> None:
    for module, sample in _one_path_per_module(files).items():
        assert tier_e2e.takes_deep([module], []), module
        assert tier_e2e.takes_deep([], [sample]), sample
    assert tier_e2e.takes_deep([], ["web/e2e/aNewJourney.spec.ts"])
    assert tier_e2e.module_of_path("web/e2e/chat.spec.ts") == "e2e"
    assert tier_e2e.module_of_path("web/e2e/visual-image.json") == "e2e", "the pinned browser"
    assert tier_e2e.module_of_path("web/src/pages/chat/ChatPage.tsx") == "e2e"
    for path in [*WHOLE_TREE_SAMPLES, *WEB_ROOT_SAMPLES, *tier_e2e.GATEWAY_WHOLE_TREE]:
        assert tier_e2e.takes_deep([], [path]), path
    assert not tier_e2e.takes_deep([], ["docs/maintainers/aNewNote.md"])
    assert not tier_e2e.takes_deep([], ["tests/test_a_new_python_test.py"])
    for path in tier_e2e.HARNESS:
        assert (ROOT / path).exists(), f"{path}: the harness list names a path that is gone"
        sample = f"{path}aNewFixture.json" if path.endswith("/") else path
        assert tier_e2e.takes_deep([], [sample]), sample


def test_a_change_to_the_gateways_web_facing_python_takes_the_journeys_and_no_other_does() -> None:
    from personalclaw.manifest_reference import canonical_route

    census = {(r["method"], r["path"]) for r in route_census.routes()}
    walked = {(m, canonical_route(p)) for m, p in tier_e2e.web_routes(ROOT)}
    assert len(census) > 100 and census <= walked, sorted(census - walked)[:5]
    surface = tier_e2e.web_surface(ROOT)
    for path in ["src/personalclaw/dashboard/routes.py", "src/personalclaw/dashboard/aNewOne.py"]:
        assert tier_e2e.takes_deep([], [path]), path
    for path in sorted(surface):
        assert tier_e2e.module_of_path(path) == "e2e", path
    package = sorted(map(source_index.rel, source_index.package_files()))
    rest = [q for q in package if q not in surface and not q.startswith(tier_e2e.SERVER)]
    assert rest and len(surface) < len(package) / 2, "the surface is most of the package"
    assert not tier_e2e.takes_deep([], rest[:20]), rest[:20]


WEB_QUICK = {"npm run test:web", "npm run test:web:quick"}
DESKTOP_WHOLE = "npm run test:desktop"
DESKTOP_SPLIT = {"npm run test:desktop:quick", "npm run test:desktop:security"}


def _security_gaps(runs: set[str]) -> list[str]:
    gaps = []
    if not runs & WEB_QUICK:
        gaps.append("the web's quick tests")
    if DESKTOP_WHOLE not in runs and not DESKTOP_SPLIT <= runs:
        gaps.append("the desktop's quick tests and SECURITY_PER_PR")
    return gaps


def test_the_security_tests_a_tier_holds_still_run_on_every_pull_request_and_queue_run() -> None:
    from tools.ci import catalogue

    cat = catalogue.load((ROOT / catalogue.CATALOGUE).read_text(encoding="utf-8"))
    for tier_name in ("change", "entry", "merge"):
        jobs = [j for j in cat.jobs if tier_name in j.tiers]
        runs = {" ".join(step.argv) for job in jobs for step in job.command}
        assert _security_gaps(runs) == [], f"the {tier_name} tier leaves out {_security_gaps(runs)}"
    assert _security_gaps({"npm run test:web", "npm run test:desktop:security"}) == [
        "the desktop's quick tests and SECURITY_PER_PR"
    ]
    assert _security_gaps({"npm run test:web:quick", *DESKTOP_SPLIT}) == []
    assert _security_gaps({"npm run test:desktop"}) == ["the web's quick tests"]


NPM_RUNS = {"run", "run-script", "test", "t"}
NPM_DIR_FLAGS = {"--prefix", "-C", "--workspace", "-w"}
MANAGERS = {"pnpm", "yarn", "bun", "bunx", "corepack"}
SHELLS = {"sh", "bash", "zsh"}
SEPARATORS = {";", "&&", "||", "|", "&", "{", "}", "(", ")"}
JS_ASKS = [tier.Ask("quick"), tier.Ask("deep", changed=("web/src/main.tsx", "desktop/main.js"))]


def _split(script: str) -> list[str]:
    lex = shlex.shlex(script, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    return list(lex)


def _words(argv: tuple[str, ...]) -> list[str]:
    words = list(argv)
    for i, word in enumerate(argv):
        if Path(word).name not in SHELLS:
            continue
        k, script = i + 1, False
        while k < len(argv) and argv[k][:1] in ("-", "+") and argv[k] != "--":
            script |= not argv[k].startswith("--") and "c" in argv[k][1:]
            k += 2 if argv[k] in ("-o", "+o") else 1
        if script and k < len(argv):
            words += ["&&", *_words(tuple(_split(argv[k])))]
    return words


def _scripts(where: Path) -> dict[str, str] | None:
    package = where / "package.json"
    if not package.is_file():
        return None
    return json.loads(package.read_text(encoding="utf-8")).get("scripts", {})


def _npm_script(script: str, where: Path, seen: frozenset) -> list[str]:
    scripts = _scripts(where)
    if not scripts or script not in scripts:
        return [f"npm run {script or '(none)'}: no such script"]
    key = (where.resolve(), script)
    if key in seen:
        return []
    found = []
    for name in (f"pre{script}", script, f"post{script}"):
        if name in scripts:
            found += _installs(("sh", "-c", scripts[name]), where, seen | {key})
    return found


def _npm(word: str, rest: list[str], cwd: Path, seen: frozenset) -> list[str]:
    plain, where, k = [], cwd, 0
    while k < len(rest) and rest[k] != "--":
        flag, _, value = rest[k].partition("=")
        if flag in NPM_DIR_FLAGS:
            if not value:
                k += 1
                value = rest[k] if k < len(rest) else ""
            where = cwd / value
        elif not rest[k].startswith("-"):
            plain.append(rest[k])
        k += 1
    if not plain or plain[0] not in NPM_RUNS:
        return [" ".join([word, *plain[:1]])]
    script = "test" if plain[0] in ("test", "t") else (plain[1:] or [""])[0]
    return _npm_script(script, where, seen)


def _installs(argv: tuple[str, ...], cwd: Path, seen: frozenset = frozenset()) -> list[str]:
    words = _words(argv)
    found = []
    for i, word in enumerate(words):
        rest = list(itertools.takewhile(lambda w: w not in SEPARATORS, words[i + 1 :]))
        name = Path(word).name
        if name == "npx":
            flags = list(itertools.takewhile(lambda w: w.startswith("-"), rest))
            if not {"--no", "--no-install"} & set(flags):
                found.append(" ".join([word, *rest[: len(flags) + 1]]))
        elif name == "npm":
            found += _npm(word, rest, cwd, seen)
        elif name == "make" or name in MANAGERS:
            found.append(" ".join([word, *rest[:1]]))
    return found


def test_no_planned_javascript_step_installs_or_downloads_a_package() -> None:
    for ask in JS_ASKS:
        for name, plan in tier.HALVES.items():
            if name == "py":
                continue
            for step in plan(ask, ROOT):
                where = f"{ask.verb} {name}: {step.label}"
                found = _installs(step.argv, ROOT / step.cwd)
                assert found == [], f"{where} would install or fetch a package: {found}"
                if {"npx", "npm"} & {Path(w).name for w in _words(step.argv)}:
                    assert step.needs, f"{where} runs a package tool but names none it needs"
    check, *_ = tier_e2e.plan("quick", [], [], ROOT)
    assert check.gate and "make web-build" in check.argv[-1], "a stale build stops the journeys"


def test_a_pinned_leg_runs_only_when_its_image_is_already_here(monkeypatch, tmp_path) -> None:
    """``docker run`` pulls an image it lacks, and the install check can't read into
    ``run-pinned.mjs``: on a pinned host a gate before the pinned legs stops the half instead,
    naming the pull, and an unreadable pin stops it too."""
    monkeypatch.setattr(tier_e2e, "pinned_host", lambda: True)
    steps = tier_e2e.plan("deep", [tier_e2e.E2E], [], ROOT)
    pinned = [i for i, step in enumerate(steps) if "e2e/run-pinned.mjs" in step.argv]
    assert pinned, "a pinned host plans the pinned legs"
    gate = steps[pinned[0] - 1]
    assert gate.gate and gate.argv[:3] == ("sh", "-c", tier_e2e.IMAGE_CHECK), gate
    image = json.loads((ROOT / "web" / tier_e2e.PIN_FILE).read_text(encoding="utf-8"))["image"]
    assert gate.argv[4] == image, "the gate checks the image the pin names"
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_text('#!/bin/sh\n[ "$1 $2 $3" = "image inspect ' + image + '" ]\n')
    (fake / "docker").chmod(0o755)
    env = {"PATH": f"{fake}:/usr/bin:/bin"}

    def check(argv: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(list(argv), env=env, capture_output=True, text=True, timeout=30)

    assert check(gate.argv).returncode == 0, "the image is here: the legs run"
    other = (*gate.argv[:4], f"mcr.microsoft.com/playwright@sha256:{'0' * 64}", gate.argv[5])
    missing = check(other)
    assert missing.returncode == 2 and f"docker pull {other[4]}" in missing.stderr, missing
    assert tier_e2e.pinned_image(tmp_path) == "", "no pin file, no image"
    unread = check((*gate.argv[:4], "", gate.argv[5]))
    assert unread.returncode == 2 and tier_e2e.PIN_FILE in unread.stderr, unread


def test_the_web_census_reads_every_test_file_vitest_runs() -> None:
    config = (ROOT / "web" / "vitest.config.ts").read_text(encoding="utf-8")
    globs = re.findall(r"include: \['src/\*\*/\*\.\{(\w+),(\w+)\}\.\{(\w+),(\w+)\}'\]", config)
    assert len(globs) == 1, "vitest's dom project names its files in one src/** glob"
    kinds, suffixes = globs[0][:2], globs[0][2:]
    for kind, suffix in itertools.product(kinds, suffixes):
        name = f"aNewFile.{kind}.{suffix}"
        assert tier_web.TEST_FILE.search(name), f"vitest runs {name}; the census skips it"
        path = ROOT / "web/src/lib" / name
        assert f"web/src/lib/{name}" in tier_web.web_test_files(ROOT, [path], lambda _p: "")
    assert not tier_web.TEST_FILE.search("aNewFile.ts")


PACKAGE_SCRIPTS = {
    "test": "vitest run",
    "test:deep": "PCLAW_TIER=deep vitest run",
    "build": "vite build",
    "test:fetch": "npx vitest run",
    "pretest:hooked": "npm ci",
    "test:hooked": "vitest run",
    "test:outer": "npm run e2e --workspace=web",
}
WORKSPACE_SCRIPTS = {"build": "vite build", "e2e": "npx playwright test"}


@pytest.fixture
def package(tmp_path: Path) -> Path:
    (tmp_path / "web").mkdir()
    for where, scripts in ((tmp_path, PACKAGE_SCRIPTS), (tmp_path / "web", WORKSPACE_SCRIPTS)):
        (where / "package.json").write_text(json.dumps({"scripts": scripts}), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("argv", "found"),
    [
        (("npx", "vitest", "run"), ["npx vitest"]),
        (("env", "PCLAW_TIER=quick", "npx", "vitest", "run"), ["npx vitest"]),
        (("npx", "-y", "playwright", "test"), ["npx -y playwright"]),
        (("/usr/local/bin/npx", "playwright"), ["/usr/local/bin/npx playwright"]),
        (("npm", "ci"), ["npm ci"]),
        (("npm", "--prefix", "web", "install"), ["npm install"]),
        (("npm", "exec", "--", "vitest"), ["npm exec"]),
        (("npm", "create", "vite@latest"), ["npm create"]),
        (("npm", "init", "vite"), ["npm init"]),
        (("npm", "cit"), ["npm cit"]),
        (("npm", "update"), ["npm update"]),
        (("npm", "isnt", "vitest"), ["npm isnt"]),
        (("make", "quick"), ["make quick"]),
        (("pnpm", "install"), ["pnpm install"]),
        (("yarn",), ["yarn"]),
        (("bunx", "vitest"), ["bunx vitest"]),
        (("corepack", "enable"), ["corepack enable"]),
        (("sh", "-c", "check >/dev/null 2>&1 || make web-build"), ["make web-build"]),
        (("sh", "-c", "npm ci && npm run build"), ["npm ci"]),
        (("sh", "-ec", "npm ci"), ["npm ci"]),
        (("bash", "-lc", "npx vitest run"), ["npx vitest"]),
        (("bash", "-o", "pipefail", "-c", "npm ci"), ["npm ci"]),
        (("npm", "run", "test:fetch"), ["npx vitest"]),
        (("npm", "run", "test:hooked"), ["npm ci"]),
        (("npm", "run", "test:outer"), ["npx playwright"]),
        (("npm", "run", "test:gone"), ["npm run test:gone: no such script"]),
        (("npm", "run", "build", "--workspace", "nowhere"), ["npm run build: no such script"]),
        (("npx", "--no", "playwright", "test"), []),
        (("npm", "run", "test:deep", "--", "--maxWorkers=2", "src/i.test.ts"), []),
        (("npm", "run", "build", "--workspace", "web"), []),
        (("npm", "test"), []),
        (("sh", "-c", "check || { echo 'run `make web-build` first' >&2; exit 2; }"), []),
    ],
)
def test_the_install_check_finds_each_way_a_step_could_install(package, argv, found) -> None:
    assert _installs(argv, package) == found, argv
