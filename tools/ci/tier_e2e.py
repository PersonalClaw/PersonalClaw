from __future__ import annotations

import ast
import functools
import json
import platform
import re
from pathlib import Path
from typing import Any

from . import tier_web

HALF = "e2e"
E2E = "e2e"
# why: docs/architecture/tooling.md#javascript-deep-runs
HARNESS = (
    "scripts/spa_dist_freshness.py",
    "src/personalclaw/llm/scripted.py",
    "src/personalclaw/llm/registry.py",
    "src/personalclaw/loop_watch.py",
    "src/personalclaw/tests_fixtures/",
)
PKG = "src/personalclaw/"
SERVER = "src/personalclaw/dashboard"
ROUTE_VERBS = {"add_get": 0, "add_post": 0, "add_put": 0, "add_delete": 0, "add_patch": 0}
ROUTE_VERBS["add_route"] = 1
WEB_CONTRACT = re.compile(
    r"schema|serializ|(^|/)auth(/|_|\.py$)|session|(^|/|_)ws(_|\.py$)|websocket|wire"
)
WEB = "web"
SPECS = "web/e2e"
SMOKE = "e2e/smoke.spec.ts"
ALONE = (
    ("idle", ("e2e/idleCost.spec.ts",)),
    ("stateful", ("e2e/staleWrite.spec.ts", "e2e/deployedArtifacts.spec.ts")),
)
PINNED = (
    ("matrix", ("e2e/surfaces.spec.ts", "e2e/surfaceMatrix.control.spec.ts")),
    ("visual", ("e2e/visual.spec.ts",)),
)
# why: docs/architecture/tooling.md#javascript-deep-runs
GATEWAY_WHOLE_TREE = ("pyproject.toml", "uv.lock", ".python-version")
NOT_HERE = "CI's e2e-pinned job runs them (a pull request's, or a dispatch of it for the branch)"
WORKERS = 2
PLAYWRIGHT = ("npx", "--no", "playwright")
NEEDS = ("playwright",)
# why: docs/architecture/tooling.md#only-what-the-clone-has-installed
BUILD_CHECK = (
    'PY=.venv/bin/python; [ -x "$PY" ] || PY=python3; '
    '"$PY" scripts/spa_dist_freshness.py check --require-stamp >&2 || '
    "{ echo 'tier: e2e: the web build is missing, stale or unstamped:"
    " run `make web-build` first' >&2; exit 2; }"
)
PIN_FILE = "e2e/visual-image.json"
PINNED_IMAGE = re.compile(r"mcr\.microsoft\.com/playwright@sha256:[0-9a-f]{64}")
# why: docs/architecture/tooling.md#only-what-the-clone-has-installed
IMAGE_CHECK = (
    '[ -n "$1" ] && docker image inspect "$1" >/dev/null 2>&1 || '
    "{ echo \"tier: e2e: the pinned browser image is not in this host's docker:"
    ' run \\`docker pull ${1:-the image web/$2 names}\\` first" >&2; exit 2; }'
)


def module_of_path(path: str) -> str | None:
    if path.startswith(f"{WEB}/") or tier_web.whole_tree(path, (*GATEWAY_WHOLE_TREE, *HARNESS)):
        return E2E
    if path.startswith(f"{SERVER}/"):
        return E2E
    if path.startswith(PKG):
        return E2E if path in web_surface(tier_web.ROOT) else None
    return None


@functools.lru_cache(maxsize=2)
def web_surface(root: Path) -> frozenset[str]:
    return _walk(Path(root))[0]


def web_routes(root: Path) -> frozenset[tuple[str, str]]:
    return _walk(Path(root))[1]


@functools.lru_cache(maxsize=2)
def _walk(root: Path) -> tuple[frozenset[str], frozenset[tuple[str, str]]]:
    files = sorted(q for q in (root / PKG).rglob("*.py") if "__pycache__" not in q.parts)
    registers: set[str] = set()
    handlers: set[str] = set()
    defines: dict[str, set[str]] = {}
    imports: dict[str, set[str]] = {}
    routes: set[tuple[str, str]] = set()
    for file in files:
        rel = file.relative_to(root).as_posix()
        tree = ast.parse(file.read_text(encoding="utf-8"))
        here = list(file.relative_to(root / "src").with_suffix("").parts)
        package = here[:-1]
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defines.setdefault(node.name, set()).add(rel)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                at = ROUTE_VERBS.get(node.func.attr)
                if at is None or len(node.args) <= at:
                    continue
                arg = node.args[at]
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    continue
                registers.add(rel)
                verb = node.func.attr
                routes.add(("*" if verb == "add_route" else verb[4:].upper(), arg.value))
                handler = node.args[at + 1] if len(node.args) > at + 1 else None
                if isinstance(handler, ast.Attribute):
                    handlers.add(handler.attr)
                elif isinstance(handler, ast.Name):
                    handlers.add(handler.id)
            elif isinstance(node, ast.Import):
                found |= {r for a in node.names if (r := _module_file(root, a.name))}
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package[: len(package) - (node.level - 1)]
                    module = ".".join([*base, *([node.module] if node.module else [])])
                else:
                    module = node.module or ""
                names = [module, *(f"{module}.{a.name}" for a in node.names)]
                found |= {r for name in names if (r := _module_file(root, name))}
        imports[rel] = found
    core = registers | {f for name in handlers for f in defines.get(name, ())}
    core |= {q.relative_to(root).as_posix() for q in files if q.is_relative_to(root / SERVER)}
    contracts = {i for f in core for i in imports[f] if WEB_CONTRACT.search(i[len(PKG) :])}
    return frozenset(core | contracts), frozenset(routes)


def _module_file(root: Path, module: str) -> str | None:
    parts = module.split(".")
    if parts[0] != "personalclaw":
        return None
    base = root / "src" / Path(*parts)
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate.relative_to(root).as_posix()
    return None


def pinned_host() -> bool:
    return platform.system() == "Linux" and platform.machine() in ("x86_64", "AMD64")


def pinned_image(root: Path) -> str:
    """The image the pinned legs run in, by its digest (``web/e2e/visual-image.json``'s
    ``image``), or "" when the pin can't be read or names no digest-pinned Playwright image."""
    try:
        image = json.loads((Path(root) / WEB / PIN_FILE).read_text(encoding="utf-8"))["image"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return image if isinstance(image, str) and PINNED_IMAGE.fullmatch(image) else ""


def image_check(root: Path) -> Any:
    """The gate before the pinned legs: ``docker run`` pulls an image it lacks, so the legs run
    only when the pinned image is already here, and otherwise the half stops naming the pull."""
    from .tier import Step

    argv = ("sh", "-c", IMAGE_CHECK, "sh", pinned_image(root), PIN_FILE)
    return Step(HALF, "pinned browser image check", argv, f"{root}", 0, gate=True)


def takes_deep(modules: list[str], changed_paths: list[str]) -> bool:
    named = any(m == E2E or m == WEB or m.startswith(f"{WEB}/") for m in modules)
    return named or any(module_of_path(p) for p in changed_paths)


def _step(label: str, argv: list[str], cwd: str, files: list[str], named: bool = True) -> Any:
    from .tier import Step

    paths = tuple(files) if named else ()
    return Step(HALF, label, tuple(argv), cwd, len(files), paths=paths, needs=NEEDS)


def known_modules(root: Path) -> list[str]:
    return [E2E]


def plan(
    verb: str, modules: list[str], changed_paths: list[str], root: Path, cut: bool = False
) -> list[Any]:

    from .tier import Step

    root = Path(root)
    web = f"{root / WEB}"
    build = Step(HALF, "web build check", ("sh", "-c", BUILD_CHECK), f"{root}", 0, gate=True)
    if verb == "quick":
        argv = ["env", "PW_ONLY_SMOKE=1", "PCLAW_TIER=quick", *PLAYWRIGHT, "test"]
        argv.append("--project=smoke")
        argv.append("--no-deps")
        return [build, _step("playwright smoke", argv, web, [f"{WEB}/{SMOKE}"])]
    if not takes_deep(modules, changed_paths):
        return []
    shared = [*PLAYWRIGHT, "test", "--project=smoke", "--project=chromium"]
    shared += ["--grep-invert", "@visual", f"--workers={WORKERS}"]
    shared = ["env", "PW_STATEFUL_CHAIN=0", *shared]
    alone = {s for _, specs in (*ALONE, *PINNED) for s in specs}
    every = sorted(q.relative_to(root / WEB).as_posix() for q in (root / SPECS).glob("*.spec.ts"))
    rest = [f"{WEB}/{q}" for q in every if q not in alone and q != SMOKE]
    steps = [build, _step("playwright shared journeys", shared, web, rest, named=False)]
    for name, specs in ALONE:
        argv = [*PLAYWRIGHT, "test", *specs, f"--workers={WORKERS}"]
        files = [f"{WEB}/{s}" for s in specs]
        steps.append(_step(f"playwright {name} (alone)", argv, web, files))
    if pinned_host():
        steps.append(image_check(root))
        for name, specs in PINNED:
            argv = ["node", "e2e/run-pinned.mjs", "--", *specs]
            files = [f"{WEB}/{s}" for s in specs]
            steps.append(_step(f"playwright {name} (pinned)", argv, web, files))
    else:
        legs = " and ".join(name for name, _ in PINNED)
        note = f"tier: deep e2e: NOT RUN here: the {legs} legs need linux/amd64; {NOT_HERE}"
        label = f"playwright {legs} (pinned): NOT RUN here"
        steps.append(Step(HALF, label, ("echo", note), web, 0))
    return steps
