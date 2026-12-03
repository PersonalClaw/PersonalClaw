"""A new install opens on Auto; an install that ran before keeps opening on Dark.

A browser with no look saved (a new one, a cleared one, the desktop app's gateway on a new port)
falls back to the install's start mode, which the gateway settles once and stamps into
``index.html`` (``appearance_start``). The page half is executed in
``web/src/app/theStoredThemeIsOnThePageBeforeItPaints.test.ts``; these rows pin the gateway half:
how an install is told apart, that the answer is kept, that it is settled before the run state it
reads is written, and where the document carries it.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from aiohttp import web

from personalclaw import appearance_start, self_update
from personalclaw.config.loader import config_dir

pytestmark = pytest.mark.quick


_INDEX = "<!doctype html><html><head><title>PersonalClaw</title></head><body></body></html>"


def _kept() -> dict:
    return json.loads((config_dir() / appearance_start.FILENAME).read_text(encoding="utf-8"))


def test_a_new_install_starts_on_auto_and_keeps_it():
    assert not self_update.read_run_state(), "premise: a new install has no run state"
    assert appearance_start.settle() == "auto"
    assert _kept()["mode"] == "auto"
    # Its own first start then writes the run state; a later start must not take that for one
    # that ran before.
    self_update.write_run_state("0.4.4")
    assert appearance_start.settle() == "auto"
    assert appearance_start.current() == "auto"


def test_an_install_that_ran_before_starts_on_dark_and_keeps_it():
    self_update.write_run_state("0.4.1")
    assert appearance_start.settle() == "dark"
    assert _kept()["mode"] == "dark"
    assert appearance_start.current() == "dark", "read back from the file"


@pytest.mark.parametrize("junk", ["{", '{"mode": "light"}', '["dark"]', '{"mode": ""}'])
def test_a_kept_answer_that_is_no_start_mode_is_settled_again(junk):
    (config_dir() / appearance_start.FILENAME).write_text(junk, encoding="utf-8")
    self_update.write_run_state("0.4.1")
    assert appearance_start.current() == ""
    assert appearance_start.settle() == "dark"


def test_an_unwritable_answer_still_answers_this_run(monkeypatch):
    import personalclaw.atomic_write as aw

    def refuse(*_a, **_k):
        raise OSError("read-only")

    monkeypatch.setattr(appearance_start, "_unkept", {})
    self_update.write_run_state("0.4.1")
    monkeypatch.setattr(aw, "atomic_write", refuse)
    assert appearance_start.settle() == "dark"
    assert appearance_start.current() == "dark"


def test_an_answer_is_its_own_homes_and_no_other_home_reads_it(monkeypatch, tmp_path):
    """A process holds no start mode of its own: another home (a test's, or a gateway moved to a
    new home) reads only its own file. A module-wide answer once stamped one test's "auto" into
    every later test's document."""
    monkeypatch.setattr(appearance_start, "_unkept", {})
    assert appearance_start.settle() == "auto"
    other = tmp_path / "another-home"
    other.mkdir()
    monkeypatch.setattr(appearance_start, "_path", lambda: other / appearance_start.FILENAME)
    assert appearance_start.current() == ""


@pytest.mark.asyncio
async def test_a_new_install_first_start_settles_auto_before_its_run_state_is_written():
    """The gateway's own start hook, on a new install: the run state it writes must not make the
    same start read the install as one that ran before."""
    from personalclaw.dashboard import lifecycle_hooks

    app = web.Application()
    lifecycle_hooks.register_lifecycle_hooks(app)
    (start,) = [h for h in app.on_startup if h.__name__ == "_record_running_version_startup"]
    assert not self_update.read_run_state(), "premise: a new install"
    await start(app)
    assert self_update.read_run_state().get("version"), "the hook wrote the run state"
    assert appearance_start.current() == "auto"
    assert _kept()["mode"] == "auto"


def test_the_real_index_html_is_stamped_though_its_script_names_the_tag():
    """index.html's inline script reads the tag by name, so the document mentions it before it has
    one. A guard on the bare name left every served document unstamped, so every browser with no
    theme saved opened on Auto, an install that ran before included."""
    from pathlib import Path

    real = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(
        encoding="utf-8"
    )
    assert appearance_start.META in real, "premise: the inline script names the tag"
    stamped = appearance_start.inject_meta(real, "dark")
    assert stamped.count('<meta name="pclaw-start-mode" content="dark">') == 1
    assert stamped.index('<meta name="pclaw-start-mode"') < stamped.index(
        "<script>"
    ), "before the script that reads it"


def test_the_meta_goes_first_in_head_once_and_only_as_a_start_mode():
    html = appearance_start.inject_meta(_INDEX, "dark")
    assert html.startswith(
        '<!doctype html><html><head><meta name="pclaw-start-mode" content="dark">'
    )
    assert appearance_start.inject_meta(html, "auto") == html
    for nothing in ("", "light", "sepia"):
        assert appearance_start.inject_meta(_INDEX, nothing) == _INDEX
    assert appearance_start.inject_meta("<p>no head</p>", "dark") == "<p>no head</p>"


@pytest.mark.asyncio
async def test_the_served_document_carries_the_install_start_mode(tmp_path, monkeypatch):
    import personalclaw.dashboard.handlers.core as core

    (tmp_path / "index.html").write_text(_INDEX, encoding="utf-8")
    monkeypatch.setattr(core, "_DIST_DIR", tmp_path)
    req = MagicMock(spec=web.Request)
    req.query = {}
    self_update.write_run_state("0.4.1")
    appearance_start.settle()
    html = (await core.index(req)).text
    assert '<meta name="pclaw-start-mode" content="dark">' in html
    head = html[html.index("<head>") : html.index("</head>")]
    assert head.count("pclaw-start-mode") == 1
