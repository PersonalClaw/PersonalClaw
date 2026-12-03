"""A vault reads nothing through a page swapped for a link, and never writes over one.

The knowledge and memory vaults take in edits made in their folder. They read each changed page
through a symbolic link, and stamped a refused edit back by replacing the link with a regular file,
so a page swapped for a link to a file outside the vault had that file's text taken into the store
or copied into the vault folder, which travels wherever the folder is synced or backed up.

The rule now (``memory_vault.read_page`` / ``write_page`` / ``remove_page``, the home's link
check): a vault opens a page without following a link, skips a linked page with its reason
recorded, never replaces a link when it writes, and removes nothing through one: a page behind a
linked folder, a linked tags folder's files and a linked page itself are left as they are.
Differential rows: the same edit made in the page itself is taken in.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from personalclaw.knowledge import maintenance
from personalclaw.knowledge import vault as kv
from personalclaw.knowledge.store import KnowledgeStore, knowledge_db_path
from personalclaw.memory_service import MemoryService
from personalclaw.memory_vault import MemoryVault
from personalclaw.vector_memory import VectorMemoryStore

pytestmark = [pytest.mark.security, pytest.mark.deep]

OUTSIDE = "text kept outside the vault, never meant for it"
INSIDE = "the owner's own edit"


def _later(path: Path) -> None:
    stamp = time.time() + 2
    os.utime(path, (stamp, stamp), follow_symlinks=True)


def _vault_texts(folder: Path) -> str:
    """Every regular file the vault folder holds (links are not read)."""
    texts: list[str] = []
    for directory, _dirs, files in os.walk(folder, followlinks=False):
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(texts)


def _swap_for_link(page: Path, outside: Path, old: str, new: str) -> Path:
    """Replace *page* by a link to a file outside the vault holding its text with *old* -> *new*."""
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text(page.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    page.unlink()
    os.symlink(outside, page)
    _later(outside)
    return outside


# ── the knowledge vault ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(h))
    maintenance.clear_passes()
    yield h
    maintenance.clear_passes()


@pytest.fixture
def store(home):
    s = KnowledgeStore(str(knowledge_db_path()))
    try:
        yield s
    finally:
        s.close()


def _knowledge_vault(store, home, mode):
    (home / "config.json").write_text(
        json.dumps({"knowledge": {"vault_mode": mode}}), encoding="utf-8"
    )
    v = kv.vault_for(store)
    assert v is not None
    return v


def _knowledge_page(v, store, item_id) -> Path:
    return v.path / f"items/{kv.page_basename(store.get_item(item_id))}.md"


@pytest.mark.parametrize("mode", ["two_way", "mirror"])
def test_the_knowledge_vault_takes_nothing_through_a_linked_page(store, home, tmp_path, mode):
    item = store.create_typed_item(item_type="note", title="Alpha", content="original body")
    v = _knowledge_vault(store, home, mode)
    v.sync_batch()
    page = _knowledge_page(v, store, item)
    outside = _swap_for_link(page, tmp_path / "outside" / "alpha.md", "original body", OUTSIDE)

    v.sync_batch()

    assert store.get_item(item)["content"].strip() == "original body"
    assert page.is_symlink(), "the link was replaced by a file"
    assert OUTSIDE not in _vault_texts(v.path)
    assert OUTSIDE in outside.read_text(encoding="utf-8"), "the linked file was written"


def test_the_knowledge_vault_records_why_a_linked_page_was_not_read(store, home, tmp_path):
    item = store.create_typed_item(item_type="note", title="Alpha", content="original body")
    v = _knowledge_vault(store, home, "two_way")
    v.sync_batch()
    _swap_for_link(
        _knowledge_page(v, store, item), tmp_path / "o" / "a.md", "original body", OUTSIDE
    )
    v.sync_batch()
    assert any("link" in detail for check, _key, detail in v.lint_flags() if "conflict" in check)


@pytest.mark.parametrize("mode", ["two_way", "mirror"])
def test_a_linked_page_is_not_written_over_when_its_item_changes(store, home, tmp_path, mode):
    item = store.create_typed_item(item_type="note", title="Alpha", content="original body")
    v = _knowledge_vault(store, home, mode)
    v.sync_batch()
    page = _knowledge_page(v, store, item)
    seen = page.stat().st_mtime
    outside = _swap_for_link(page, tmp_path / "outside" / "alpha.md", "original body", OUTSIDE)
    os.utime(outside, (seen, seen))  # the page reads as unchanged: only the projection reaches it
    store.update_item(item, content="a newer body from the app")

    v.sync_batch()

    assert page.is_symlink(), "the link was replaced by the projection"
    assert OUTSIDE in outside.read_text(encoding="utf-8"), "the linked file was written"


def _link_folder(folder: Path, outside: Path) -> Path:
    """Replace the vault *folder* by a link to *outside*, which holds a copy of its files."""
    shutil.copytree(folder, outside)
    shutil.rmtree(folder)
    os.symlink(outside, folder)
    return outside


def test_a_linked_tags_folder_keeps_its_files(store, home, tmp_path):
    item = store.create_typed_item(
        item_type="note", title="Alpha", content="original body", tags=["garden"]
    )
    v = _knowledge_vault(store, home, "two_way")
    v.sync_batch()
    assert (v.path / "tags" / "tag-garden.md").is_file()
    outside = _link_folder(v.path / "tags", tmp_path / "outside-tags")
    (outside / "plans.md").write_text(OUTSIDE, encoding="utf-8")
    store.update_item(item, content="a newer body from the app")

    v.sync_batch()

    assert (outside / "plans.md").read_text(encoding="utf-8") == OUTSIDE
    assert (outside / "tag-garden.md").is_file()


def test_a_removed_item_behind_a_linked_folder_removes_nothing_outside(store, home, tmp_path):
    item = store.create_typed_item(item_type="note", title="Alpha", content="original body")
    v = _knowledge_vault(store, home, "two_way")
    v.sync_batch()
    page = _knowledge_page(v, store, item)
    outside = _link_folder(page.parent, tmp_path / "outside-items")
    store.delete_item(item)

    v.sync_batch()

    assert (outside / page.name).is_file(), "a file outside the vault was removed"


def test_a_retitled_items_old_page_is_left_when_it_is_a_link(store, home, tmp_path):
    item = store.create_typed_item(item_type="note", title="Alpha", content="original body")
    v = _knowledge_vault(store, home, "two_way")
    v.sync_batch()
    page = _knowledge_page(v, store, item)
    seen = page.stat().st_mtime
    outside = _swap_for_link(page, tmp_path / "outside" / "alpha.md", "original body", OUTSIDE)
    os.utime(outside, (seen, seen))  # the page reads as unchanged: only the retitle reaches it
    store.update_item(item, title="Beta")

    v.sync_batch()

    assert _knowledge_page(v, store, item).is_file()
    assert page.is_symlink(), "the linked page was removed"
    assert OUTSIDE in outside.read_text(encoding="utf-8")


def test_the_knowledge_vault_takes_in_an_edit_made_in_the_page(store, home):
    item = store.create_typed_item(item_type="note", title="Alpha", content="original body")
    v = _knowledge_vault(store, home, "two_way")
    v.sync_batch()
    page = _knowledge_page(v, store, item)
    page.write_text(page.read_text(encoding="utf-8").replace("original body", INSIDE), "utf-8")
    _later(page)
    assert v.sync_batch()["absorbed"] == 1
    assert store.get_item(item)["content"].strip() == INSIDE


# ── the memory vault ────────────────────────────────────────────────────────────────────────


@pytest.fixture
def service(tmp_path):
    vs = VectorMemoryStore(db_path=tmp_path / "mem.db")
    vs.init()
    vs.embed_fn = lambda t: [1.0, 0.0, 0.0]
    return MemoryService.over_vector_store(vs)


def _value(service, key):
    row = service.get_semantic(key)
    return None if row is None else json.loads(row["value_json"])


@pytest.mark.parametrize("mode", ["two_way", "mirror"])
def test_the_memory_vault_takes_nothing_through_a_linked_page(service, tmp_path, mode):
    service.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
    vault = MemoryVault(service, tmp_path / "vault", mode=mode)
    vault.sync()
    page = vault.path / "facts/pref.editor.md"
    outside = _swap_for_link(page, tmp_path / "outside" / "editor.md", "\nvim", f"\n{OUTSIDE}")

    vault.sync()

    assert _value(service, "pref.editor") == "vim"
    assert page.is_symlink(), "the link was replaced by a file"
    assert OUTSIDE not in _vault_texts(vault.path)
    assert OUTSIDE in outside.read_text(encoding="utf-8"), "the linked file was written"


def test_the_memory_vault_prunes_nothing_behind_a_linked_folder(service, tmp_path):
    service.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
    vault = MemoryVault(service, tmp_path / "vault", mode="two_way")
    vault.sync()
    outside = _link_folder(vault.path / "facts", tmp_path / "outside-facts")
    assert service.delete_semantic("pref.editor")

    vault.sync()

    assert (outside / "pref.editor.md").is_file(), "a file outside the vault was removed"


def test_the_memory_vault_prunes_a_page_it_no_longer_writes(service, tmp_path):
    service.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
    vault = MemoryVault(service, tmp_path / "vault", mode="two_way")
    vault.sync()
    assert service.delete_semantic("pref.editor")
    vault.sync()
    assert not (vault.path / "facts" / "pref.editor.md").exists()


def test_the_memory_vault_takes_in_an_edit_made_in_the_page(service, tmp_path):
    service.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
    vault = MemoryVault(service, tmp_path / "vault", mode="two_way")
    vault.sync()
    page = vault.path / "facts/pref.editor.md"
    page.write_text(page.read_text(encoding="utf-8").replace("\nvim", "\nhelix"), "utf-8")
    assert vault.sync()["absorbed"] == 1
    assert _value(service, "pref.editor") == "helix"
