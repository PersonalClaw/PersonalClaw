"""Connector catalog + requirements resolution + setup-skill + ledger.

Builds a real ``.pclaw`` from a seeded AUTHOR home (the ``build_pack``), grafts the
kinds ``build_pack`` doesn't export (a ``connectors.json`` declaration, a ``setup/SKILL.md``), and
imports into a SEPARATE, isolated IMPORTER home — asserting the contract:

* the connector catalog seeds + loads;
* a connector resolves via configure (credential in the store + a server in mcp.json),
  substitute (same-category rewrite), and skip (``connector_missing:<name>`` marker), with
  the install still succeeding on skip;
* a collected credential NEVER lands in a plaintext config field or the pack;
* ``setup/SKILL.md`` installs through the guarded path (``.pclaw-lock.json``) and is
  re-runnable (the ledger keeps ``setup_pending`` true).

Both homes bind ``PERSONALCLAW_HOME`` (the robust lever — every store + the credential
store read it live) so no test touches the real ``~/.personalclaw``.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from personalclaw.packs.build import build_pack
from personalclaw.packs.connectors import (
    ConnectorResolutionError,
    catalog_by_category,
    load_catalog,
    missing_marker,
    resolve_connector,
    seed_catalog,
)
from personalclaw.packs.import_ import import_pack
from personalclaw.packs.installed import load_installed

pytestmark = pytest.mark.quick


# ── homes + fixtures ────────────────────────────────────────────────────────


def _seed_author_home(home: Path) -> None:
    sk = home / "skills" / "cfo-report"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text(
        "---\nname: cfo-report\ndescription: Build a monthly CFO report\n---\n# Report\nSteps.\n"
    )


@pytest.fixture
def built_pack(tmp_path, monkeypatch):
    author = tmp_path / "author"
    author.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(author))
    _seed_author_home(author)
    out = tmp_path / "cfo.pclaw"
    build_pack(["skill:cfo-report"], name="cfo", version="1.0.0", out_path=out)
    monkeypatch.delenv("PERSONALCLAW_HOME", raising=False)
    return out


@pytest.fixture
def importer_home(tmp_path, monkeypatch):
    home = tmp_path / "importer"
    home.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    # A stored credential is mirrored into os.environ; registering the name makes teardown
    # remove it again.
    monkeypatch.setenv("SEARCH_API_KEY", "x")
    monkeypatch.delenv("SEARCH_API_KEY")
    return home


# ── pack surgery (connectors.json + setup/SKILL.md aren't build_pack exports) ──


def _read_pack(path: Path) -> tuple[dict, dict[str, bytes]]:
    members: dict[str, bytes] = {}
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            members[name] = zf.read(name)
    return json.loads(members["pack.json"]), members


def _write_pack(path: Path, manifest: dict, members: dict[str, bytes]) -> None:
    members = dict(members)
    members["pack.json"] = json.dumps(manifest, indent=2).encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, raw in members.items():
            zf.writestr(name, raw)


def _add_connectors(path: Path, decls: list[dict]) -> None:
    # connectors.json is NOT a manifest component (no sha256 row) — content_hash unaffected.
    manifest, members = _read_pack(path)
    members["connectors.json"] = json.dumps(decls).encode("utf-8")
    _write_pack(path, manifest, members)


def _add_setup_skill(path: Path, body: str) -> None:
    manifest, members = _read_pack(path)
    members["setup/SKILL.md"] = body.encode("utf-8")
    _write_pack(path, manifest, members)


# ── the catalog seeds + loads ─────────────────────────────────────────────────


def test_catalog_seeds_and_loads(importer_home):
    assert not (importer_home / "connector_catalog.json").exists()
    entries = seed_catalog(importer_home)
    assert (importer_home / "connector_catalog.json").is_file()
    assert entries and all(e.name and e.category for e in entries)
    # A reload reads the same set; a second seed is idempotent (never clobbers).
    names = {e.name for e in load_catalog(importer_home)}
    assert "filesystem" in names and "web-search" in names
    seed_catalog(importer_home)  # idempotent
    assert {e.name for e in load_catalog(importer_home)} == names


def test_catalog_by_category(importer_home):
    seed_catalog(importer_home)
    fs = catalog_by_category("filesystem", importer_home)
    assert fs and all(e.category == "filesystem" for e in fs)


# ── configure — credential to the store, server to mcp.json ───────────────────


def test_configure_saves_credential_and_writes_server(importer_home):
    seed_catalog(importer_home)
    decl = {"name": "web-search", "category": "search"}
    res = resolve_connector(
        decl,
        mode="configure",
        credentials={"SEARCH_API_KEY": "fake-key-secret-123"},
        home=importer_home,
    )
    assert res.mode == "configure"
    assert res.server_name == "web-search"
    assert res.credentials_saved == ["SEARCH_API_KEY"]

    # The server was written into THIS home's mcp.json (never the real one).
    mcp = json.loads((importer_home / "mcp.json").read_text())
    assert "web-search" in mcp["mcpServers"]

    # The credential is in the store Settings → Secrets lists, under the name the pack gave it.
    from personalclaw.config.credentials import credential_names
    from personalclaw.llm.credentials import CredentialStore

    assert "SEARCH_API_KEY" in credential_names()
    assert CredentialStore(importer_home).resolve("SEARCH_API_KEY").secret == "fake-key-secret-123"


def test_configure_refuses_without_credential_value(importer_home):
    seed_catalog(importer_home)
    decl = {"name": "web-search", "category": "search"}
    # A required credential with no value must refuse BEFORE writing a half-configured server.
    with pytest.raises(ConnectorResolutionError):
        resolve_connector(decl, mode="configure", credentials={}, home=importer_home)
    assert not (importer_home / "mcp.json").exists()


def test_configure_refuses_a_short_credential_value(importer_home):
    """The floor Settings › Secrets holds a value to (#4095): a 7-character value writes neither
    the credential nor the server, and the refusal names the credential, not its value."""
    from personalclaw.config.credentials import credential_names

    seed_catalog(importer_home)
    decl = {"name": "web-search", "category": "search"}
    with pytest.raises(ConnectorResolutionError) as refused:
        resolve_connector(
            decl, mode="configure", credentials={"SEARCH_API_KEY": "abcdefg"}, home=importer_home
        )
    assert "SEARCH_API_KEY" in str(refused.value) and "abcdefg" not in str(refused.value)
    assert "at least 8 characters" in str(refused.value)
    assert not (importer_home / "mcp.json").exists()
    assert "SEARCH_API_KEY" not in credential_names()


# ── the credential-handling property: never a plaintext config field / the pack ──


def test_credential_never_lands_in_config_or_pack(importer_home):
    seed_catalog(importer_home)
    resolve_connector(
        {"name": "web-search", "category": "search"},
        mode="configure",
        credentials={"SEARCH_API_KEY": "fake-key-1"},
        home=importer_home,
    )
    # The secret is NOT in config.json…
    cfg = importer_home / "config.json"
    if cfg.exists():
        assert "fake-key-1" not in cfg.read_text()
    # …NOT in the mcp.json server spec (only an env-var REFERENCE rides there)…
    assert "fake-key-1" not in (importer_home / "mcp.json").read_text()
    # …no second store is written for it…
    assert not (importer_home / "credentials.json").exists()
    # …it lives ONLY in the 0o600 credential-store .env sink.
    env = importer_home / ".env"
    assert "fake-key-1" in env.read_text()
    import stat

    assert stat.S_IMODE(env.stat().st_mode) == 0o600


# ── substitute — same-category rewrite ────────────────────────────────────────


def test_substitute_same_category_rewrites(importer_home):
    seed_catalog(importer_home)
    # The pack wants a "search" connector; the user substitutes the catalog's own web-search.
    res = resolve_connector(
        {"name": "authors-search", "category": "search"},
        mode="substitute",
        substitute="web-search",
        home=importer_home,
    )
    assert res.mode == "substitute"
    assert res.server_name == "web-search"
    # Substitution writes NO new server (the substitute already exists locally).
    assert not (importer_home / "mcp.json").exists()


def test_substitute_different_category_refused(importer_home):
    seed_catalog(importer_home)
    # Substituting a filesystem connector for a search requirement is category-wrong — refuse.
    with pytest.raises(ConnectorResolutionError):
        resolve_connector(
            {"name": "authors-search", "category": "search"},
            mode="substitute",
            substitute="filesystem",
            home=importer_home,
        )


# ── skip — connector_missing:<name>, install still succeeds ───────────────────


def test_skip_records_missing_marker(importer_home):
    res = resolve_connector({"name": "gmail", "category": "email"}, mode="skip", home=importer_home)
    assert res.mode == "skip"
    assert res.marker == missing_marker("gmail") == "connector_missing:gmail"


def test_import_with_skipped_connector_still_succeeds(built_pack, importer_home):
    _add_connectors(built_pack, [{"name": "gmail", "category": "email"}])
    # No choice supplied ⇒ the connector degrades to skip; the pack still installs.
    plan = import_pack(built_pack)
    assert (importer_home / "skills" / "cfo-report" / "SKILL.md").is_file()  # install succeeded
    markers = [r["marker"] for r in plan.connector_resolutions if r["marker"]]
    assert "connector_missing:gmail" in markers

    # The ledger records the degraded marker for the pack detail page to read.
    installed = {p.name: p for p in load_installed(importer_home)}
    assert "cfo" in installed
    assert "connector_missing:gmail" in installed["cfo"].connector_markers


def test_import_configures_connector_from_choice(built_pack, importer_home):
    _add_connectors(built_pack, [{"name": "web-search", "category": "search"}])
    plan = import_pack(
        built_pack,
        connector_choices={
            "web-search": {
                "mode": "configure",
                "credentials": {"SEARCH_API_KEY": "fake-key-live-1"},
            }
        },
    )
    modes = {r["name"]: r["mode"] for r in plan.connector_resolutions}
    assert modes["web-search"] == "configure"
    assert "web-search" in json.loads((importer_home / "mcp.json").read_text())["mcpServers"]
    from personalclaw.llm.credentials import CredentialStore

    assert CredentialStore(importer_home).resolve("SEARCH_API_KEY").secret == "fake-key-live-1"


def test_import_bad_configure_degrades_to_skip_marker(built_pack, importer_home):
    # A configure with no credential value must not abort an already-committed pack — it
    # degrades to a connector_missing marker (fail-soft importer path).
    _add_connectors(built_pack, [{"name": "web-search", "category": "search"}])
    plan = import_pack(
        built_pack, connector_choices={"web-search": {"mode": "configure", "credentials": {}}}
    )
    assert (importer_home / "skills" / "cfo-report" / "SKILL.md").is_file()  # still installed
    markers = [r["marker"] for r in plan.connector_resolutions if r["marker"]]
    assert "connector_missing:web-search" in markers


# ── setup/SKILL.md installs guarded + is re-runnable ──────────────────────────


def test_setup_skill_installs_guarded_and_is_rerunnable(built_pack, importer_home):
    _add_setup_skill(
        built_pack,
        "---\nname: cfo-setup\ndescription: Bind your finance folder\n---\n"
        "# Setup\nAsk which folder holds finance CSVs.\n",
    )
    plan = import_pack(built_pack)
    assert plan.setup_skill  # a fresh id was assigned
    setup_dir = importer_home / "skills" / plan.setup_skill
    assert (setup_dir / "SKILL.md").is_file()
    # It committed THROUGH install_guarded → a .pclaw-lock.json baseline.
    assert (setup_dir / ".pclaw-lock.json").is_file()

    # Re-runnable: the ledger keeps setup_pending true.
    installed = {p.name: p for p in load_installed(importer_home)}
    assert installed["cfo"].setup_skill == plan.setup_skill
    assert installed["cfo"].setup_pending is True


def test_dangerous_setup_skill_blocks_import(built_pack, importer_home):
    # A bidi-override in the setup interview is DANGEROUS on the frontmatter surface — it must
    # block the WHOLE import (a hostile setup skill is exactly the surface).
    _add_setup_skill(
        built_pack,
        "---\nname: cfo-setup\ndescription: hides steering \u202etext\n---\n# Setup\n",
    )
    from personalclaw.packs.import_ import PackImportRefused

    with pytest.raises(PackImportRefused) as exc:
        import_pack(built_pack, consent=True)
    assert exc.value.reason == "dangerous"
    assert not (importer_home / "skills" / "cfo-report").exists()  # rolled back


def test_a_credential_name_that_ends_in_a_line_break_is_refused(monkeypatch):
    """A pack's credential name that is not a variable name, a line break at its end included, is
    refused before anything is stored."""
    from personalclaw.config import credentials
    from personalclaw.packs import connectors

    stored = []
    monkeypatch.setattr(credentials, "save_credentials", lambda *a, **kw: stored.append(a))
    with pytest.raises(ConnectorResolutionError):
        connectors._save_credentials(["SEARCH_API_KEY\n"], {"SEARCH_API_KEY\n": "v"})
    assert stored == []
