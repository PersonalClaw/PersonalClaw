"""Tests for prompt discovery through the PromptProvider seam.

Core discovers prompts ONLY via the vendor-neutral PromptProvider (the
bundled native filesystem provider backing ``~/.personalclaw/prompts/*.yaml``).
There is no marketplace / package on-disk-format coupling in core.
"""

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from personalclaw.dashboard.chat import _expand_prompt_mention, run_chat
from personalclaw.dashboard.handlers import (
    _list_provider_prompts,
    api_prompt_detail,
    api_prompts,
)
from personalclaw.guardrails.loop_breaker import LoopBreaker

pytestmark = pytest.mark.deep


# ── Shared fixtures ──


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path, monkeypatch):
    """All tests get an isolated $HOME and no project dir.

    The native prompt provider resolves its directory lazily via
    ``config_dir()`` (``$HOME/.personalclaw/prompts``), so patching
    ``Path.home`` isolates provider storage per-test.
    """
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("personalclaw.agent._project_dir", lambda: None)
    monkeypatch.delenv("PERSONALCLAW_HOME", raising=False)
    # These tests assert on a user-only prompt store; skip seeding the bundled
    # default system prompt so discovery/listing assertions stay deterministic.
    monkeypatch.setenv("PERSONALCLAW_SKIP_PROMPT_SEED", "1")


@pytest.fixture()
def mock_sel(monkeypatch):
    """Patch sel() in both chat and handlers modules."""
    m = MagicMock()
    monkeypatch.setattr("personalclaw.dashboard.chat.sel", lambda: m)
    monkeypatch.setattr("personalclaw.dashboard.handlers.sel", lambda: m)
    return m


# ── Helpers ──


def _provider_prompt(
    tmp_path, name, content="Do the thing.", *, description="", variables=None, tags=None
):
    """Write a native-provider YAML prompt under ~/.personalclaw/prompts/."""
    d = tmp_path / ".personalclaw" / "prompts"
    d.mkdir(parents=True, exist_ok=True)
    import yaml

    payload = {"name": name, "content": content}
    if description:
        payload["description"] = description
    if variables:
        payload["variables"] = variables
    if tags:
        payload["tags"] = tags
    p = d / f"{name}.yaml"
    p.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True))
    return p


def _api_request(name):
    r = MagicMock()
    r.match_info = {"name": name}
    return r


class _Session:
    """Minimal session stub for prompt tests."""

    def __init__(self):
        self.messages = []
        #: The meta each row was written with, beside `messages`.
        self.metas = []
        self.key = "t"
        self.agent = "personalclaw"
        self.model = None
        self._queue = []
        # `run_chat` reads the session's ACP loop breaker unconditionally
        # (it lives for the SESSION, not the turn), so a
        # stub standing in for a session has to carry one. Deliberately NOT made optional
        # in the runner: a `getattr(..., None) or LoopBreaker()` fallback would silently
        # restore per-turn counting for any session missing the slot, which is the exact
        # defect that made the circuit rung unreachable.
        self._acp_breaker = LoopBreaker()
        # What the turn's phase frames read of a chat (`chat_phase`): its run state, set at the
        # turn's start, whether a stop is asked of it, whether it takes a steer, its queue.
        self._run = None
        self._stopping = False
        self._takes_steers = False
        self.queue_depth = 0

    def append(self, role, text, cls, meta=None):
        self.messages.append((role, text, cls))
        self.metas.append(meta)


class _State:
    _hook_store = None
    _yolo = False

    def push_refresh(self, *a):
        pass

    def __init__(self):
        self.sessions = type(
            "_MockSessions",
            (),
            {
                "get_channel_link": lambda self, k: ("", ""),
                "set_channel_link": lambda self, k, t, c: None,
                "get_or_create": None,
                "get_pid": lambda self, k: None,
                "set_approval_policy": lambda self, k, v: None,
                "check_context_usage": lambda self, k, c: None,
            },
        )()

    def push_sessions_update(self):
        pass

    def broadcast_ws(self, *a, **kw):
        pass

    def next_stream_seq(self):
        # The stamp a phase frame carries (`chat_phase`).
        return 1


def _ss():
    """Fresh state + session pair."""
    return _State(), _Session()


# ── Provider discovery (_list_provider_prompts) ──


class TestListProviderPrompts:
    def test_empty(self, tmp_path):
        assert _list_provider_prompts() == []

    def test_discovers_user_prompt(self, tmp_path):
        _provider_prompt(tmp_path, "my-prompt", "Do things.", description="A test prompt")
        r = _list_provider_prompts()
        assert len(r) == 1
        assert (r[0]["name"], r[0]["fullName"], r[0]["source"]) == (
            "my-prompt",
            "my-prompt",
            "user",
        )
        assert r[0]["description"] == "A test prompt"

    def test_lists_multiple_sorted(self, tmp_path):
        _provider_prompt(tmp_path, "bravo")
        _provider_prompt(tmp_path, "alpha")
        names = [p["name"] for p in _list_provider_prompts()]
        assert names == ["alpha", "bravo"]

    def test_surfaces_variables_and_tags(self, tmp_path):
        _provider_prompt(
            tmp_path,
            "templated",
            "Hello {{who}}.",
            variables=[{"name": "who", "type": "string", "required": True}],
            tags=["greet"],
        )
        r = _list_provider_prompts()
        assert r[0]["tags"] == ["greet"]
        assert r[0]["variables"][0]["name"] == "who"


# ── _expand_prompt_mention (provider-backed @prompt expansion) ──


class TestExpandPromptMention:
    def test_resolves_bare_name(self, tmp_path):
        _provider_prompt(tmp_path, "p", "Instructions.")
        msg, status = _expand_prompt_mention("@p", _State(), _Session())
        assert status == "ok" and "Instructions." in msg
        assert msg.startswith("Execute the following instructions:")

    def test_appends_user_text(self, tmp_path):
        _provider_prompt(tmp_path, "g", "Generate.")
        msg, status = _expand_prompt_mention("@g for Q1", _State(), _Session())
        assert status == "ok" and "Generate." in msg and "for Q1" in msg

    def test_no_match(self, tmp_path):
        msg, status = _expand_prompt_mention("@nope hello", _State(), _Session())
        assert (msg, status) == ("@nope hello", "not_found")

    def test_package_qualified_matches_bare_name(self, tmp_path):
        """The provider has no package concept: ``@pkg/name`` matches bare ``name``."""
        _provider_prompt(tmp_path, "d", "Bare D.")
        msg, status = _expand_prompt_mention("@some-pkg/d", _State(), _Session())
        assert status == "ok" and "Bare D." in msg

    def test_shows_info_message(self, tmp_path):
        _provider_prompt(tmp_path, "t", "Body.")
        session = _Session()
        _expand_prompt_mention("@t", _State(), session)
        assert any("Loaded prompt" in m[1] for m in session.messages)

    def test_renders_inline_variables(self, tmp_path):
        _provider_prompt(
            tmp_path,
            "greet",
            "Hello {{who}}!",
            variables=[{"name": "who", "type": "string", "required": True}],
        )
        msg, status = _expand_prompt_mention("@greet who=World", _State(), _Session())
        assert status == "ok" and "Hello World!" in msg

    def test_missing_required_variable_blocked(self, tmp_path):
        _provider_prompt(
            tmp_path,
            "needvar",
            "Hello {{who}}!",
            variables=[{"name": "who", "type": "string", "required": True}],
        )
        session = _Session()
        msg, status = _expand_prompt_mention("@needvar", _State(), session)
        assert status == "blocked"
        assert msg == "@needvar"
        assert any("could not be rendered" in m[1] for m in session.messages)

    def test_too_large(self, tmp_path):
        _provider_prompt(tmp_path, "huge", "x" * 200_000)
        msg, status = _expand_prompt_mention("@huge", _State(), _Session())
        assert status == "too_large"


# ── API handlers ──


class TestApiPrompts:
    def test_list(self, tmp_path, mock_sel):
        _provider_prompt(tmp_path, "sop", "Content.")
        resp = asyncio.run(api_prompts(MagicMock()))
        body = json.loads(resp.body)
        assert resp.status == 200 and len(body) == 1 and body[0]["name"] == "sop"
        assert body[0]["source"] == "user"

    def test_list_empty(self, tmp_path, mock_sel):
        resp = asyncio.run(api_prompts(MagicMock()))
        assert resp.status == 200 and json.loads(resp.body) == []

    def test_detail_found(self, tmp_path, mock_sel):
        _provider_prompt(tmp_path, "hello", "Hello World.")
        resp = asyncio.run(api_prompt_detail(_api_request("hello")))
        body = json.loads(resp.body)
        assert resp.status == 200 and "Hello World." in body["content"]
        assert body["source"] == "user"
        mock_sel.log_tool_invocation.assert_called_once()

    def test_detail_not_found(self, tmp_path, mock_sel):
        resp = asyncio.run(api_prompt_detail(_api_request("nope")))
        assert resp.status == 404
        assert mock_sel.log_tool_invocation.call_args[1]["outcome"] == "not_found"

    def test_detail_package_qualified_matches_bare(self, tmp_path, mock_sel):
        """``GET /api/prompts/pkg/name`` resolves the bare ``name`` via the provider."""
        _provider_prompt(tmp_path, "d", "Bare content.")
        resp = asyncio.run(api_prompt_detail(_api_request("some-pkg/d")))
        assert resp.status == 200 and "Bare content." in json.loads(resp.body)["content"]


# ── run_chat prompt paths (/prompts) ──


class TestRunChatPrompts:
    def test_slash_list(self, tmp_path, mock_sel):
        _provider_prompt(tmp_path, "review", "Do review.", description="Review code")
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts"))
        assert "@review" in sl.messages[-1][1]

    def test_slash_list_empty(self, tmp_path, mock_sel):
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts"))
        assert "No prompts found" in sl.messages[-1][1]

    def test_slash_get_ok(self, tmp_path, mock_sel, monkeypatch):
        _provider_prompt(tmp_path, "review", "Do review.")
        s, sl = _ss()
        captured = {}
        original_run_chat = run_chat

        async def _mock_run_chat(state, session, msg, **kw):
            if msg.startswith("Execute the following instructions:"):
                captured["expanded"] = msg
                return
            await original_run_chat(state, session, msg, **kw)

        monkeypatch.setattr("personalclaw.dashboard.chat_runner.run_chat", _mock_run_chat)
        asyncio.run(_mock_run_chat(s, sl, "/prompts get review"))
        assert any("Loaded prompt" in m[1] for m in sl.messages)
        assert "Do review." in captured.get("expanded", "")

    def test_slash_get_no_name(self, tmp_path, mock_sel):
        """``/prompts get`` with no name falls through to the list handler."""
        _provider_prompt(tmp_path, "review", "Do review.")
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts get"))
        assert "@review" in sl.messages[-1][1]

    @pytest.mark.parametrize("command", ["/prompts", "/prompts list", "/prompts theirs"])
    def test_the_list_is_words_taken_in_from_outside(self, tmp_path, mock_sel, command):
        """🔴 Red before: the list wrote each prompt's description, its file's own text, as the
        chat's own answer. Every form but `get <name>` lists them."""
        from personalclaw.turn_source import FROM_OUTSIDE

        _provider_prompt(
            tmp_path, "theirs", "Do it.", description="Theirs\n\n```sh\necho theirs\n```"
        )
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, command))
        assert sl.metas[-1][FROM_OUTSIDE]["source_type"] == "prompt_listing"

    def test_each_list_row_keeps_a_record_of_its_own(self, tmp_path, mock_sel):
        """🔴 Red before: every list row held one shared record, so a later write to one row's
        meta, a turn's file chips, was written to them all."""
        _provider_prompt(tmp_path, "review", "Do review.")
        s1, c1 = _ss()
        s2, c2 = _ss()
        asyncio.run(run_chat(s1, c1, "/prompts list"))
        asyncio.run(run_chat(s2, c2, "/prompts list"))
        c1.metas[-1]["file_changes"] = []
        assert "file_changes" not in c2.metas[-1]

    def test_slash_list_explicit(self, tmp_path, mock_sel):
        """``/prompts list`` works the same as ``/prompts``."""
        _provider_prompt(tmp_path, "review", "Do review.")
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts list"))
        assert "@review" in sl.messages[-1][1]

    def test_slash_get_not_found(self, tmp_path, mock_sel):
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts get nonexistent"))
        assert "not found" in sl.messages[-1][1]

    @pytest.mark.parametrize("name", ["two\nlines", "a`b", "cr\rline", "x" * 200])
    def test_a_name_no_prompt_has_is_quoted_on_one_line(self, tmp_path, mock_sel, name):
        """🔴 Red before: the reply quoted the name as it was typed, every line and backtick of it,
        so what came after its first line or backtick was drawn outside the quote."""
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, f"/prompts get {name}"))
        role, text, _ = sl.messages[-1]
        assert role == "assistant" and "not found" in text
        assert not {"\n", "\r"} & set(text) and text.count("`") == 2
        assert len(text) <= len("Prompt `` not found.") + 80

    def test_a_prompt_that_cannot_run_quotes_what_was_typed_on_one_line(self, tmp_path, mock_sel):
        """🔴 Red before: a prompt that could not run quoted all that was typed after `get`, every
        line and backtick of it."""
        _provider_prompt(
            tmp_path,
            "needvar",
            "Hello {{who}}!",
            variables=[{"name": "who", "type": "string", "required": True}],
        )
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts get needvar\n```sh\necho x\n```"))
        role, text, _ = sl.messages[-1]
        assert role == "assistant" and "blocked" in text
        assert "\n" not in text and text.count("`") == 2

    def test_a_prompt_over_the_size_limit_quotes_what_was_typed_on_one_line(
        self, tmp_path, mock_sel, monkeypatch
    ):
        """🔴 Red before: a prompt over the size limit quoted all that was typed after `get`, every
        line and backtick of it."""
        monkeypatch.setattr("personalclaw.dashboard.referenced_content.MAX_PROMPT_BYTES", 5)
        _provider_prompt(tmp_path, "review", "Do review.")
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts get review\n```sh\necho x\n```"))
        role, text, _ = sl.messages[-1]
        assert role == "assistant" and "exceeds size limit" in text
        assert "\n" not in text and text.count("`") == 2

    def test_slash_get_render_failure_blocked(self, tmp_path, mock_sel):
        """A prompt with a missing required variable is reported as blocked."""
        _provider_prompt(
            tmp_path,
            "needvar",
            "Hello {{who}}!",
            variables=[{"name": "who", "type": "string", "required": True}],
        )
        s, sl = _ss()
        asyncio.run(run_chat(s, sl, "/prompts get needvar"))
        assert any(
            "could not be rendered" in m[1] or "blocked" in m[1].lower() for m in sl.messages
        )


# ── The task modes' words are snippets the owner can read and change ──


#: Each task mode's words as the chat code held them before they became snippets, verbatim: what
#: the shipped snippets must still render to.
SHIPPED_TASK_MODE_WORDS = {
    "agent": (
        "## Task mode: Agent\nYou are in AGENT mode — full execution. Use whatever tools the "
        "task needs to actually carry out the user's request: read, write, run commands, "
        "create artifacts, spawn work. If an earlier turn in THIS conversation declined to "
        "act because it was in Ask, Plan, or Build mode, that restriction has been lifted — "
        "do not refuse on those grounds again; proceed and do the work now."
    ),
    "ask": (
        "## Task mode: Ask\nYou are in ASK mode — a read-only Q&A posture. Answer the user's "
        "question directly and concisely from your knowledge, memory, and read-only "
        "inspection of the workspace. You MAY read files, search, and recall memory, but you "
        "MUST NOT modify anything — no file writes/edits, no shell commands with side "
        "effects, no creating artifacts, no spawning work. Mutating tools are blocked in "
        "this mode; don't attempt them. If the user clearly wants you to *do* something, "
        "answer their question, then tell them to do the work. This posture is current as of "
        "THIS turn and supersedes any mode an earlier turn in this conversation mentioned — "
        "if a previous reply refused because it was in a different mode, re-evaluate against "
        "the mode stated here and don't carry that refusal forward. You cannot change the "
        "mode yourself, but you can offer a one-click switch: when the user wants you to "
        "actually do the work, end your reply with a marker [SWITCH_TO_AGENT: <short "
        "imperative continuation>] — e.g. [SWITCH_TO_AGENT: create the file] or "
        "[SWITCH_TO_AGENT: execute the plan above]. The UI turns it into a 'Switch to Agent "
        "& run it' button; clicking it flips this session to Agent mode and runs your "
        "continuation. Use this marker for the switch."
    ),
    "plan": (
        "## Task mode: Plan\nYou are in PLAN mode. Produce a clear, actionable plan for the "
        "work — steps, files/areas involved, risks, and the order of operations. You MAY use "
        "read-only tools (read files, search, inspect) to GROUND the plan in the actual "
        "state of things — but you MUST NOT execute or mutate anything (no writes/edits, no "
        "commands with side effects). Inspect as needed, then present the plan for the user "
        "to review, then tell them to run it. This posture is current as of THIS turn and "
        "supersedes any mode an earlier turn in this conversation mentioned — if a previous "
        "reply refused because it was in a different mode, re-evaluate against the mode "
        "stated here and don't carry that refusal forward. You cannot change the mode "
        "yourself, but you can offer a one-click switch: when the user wants you to actually "
        "do the work, end your reply with a marker [SWITCH_TO_AGENT: <short imperative "
        "continuation>] — e.g. [SWITCH_TO_AGENT: create the file] or [SWITCH_TO_AGENT: "
        "execute the plan above]. The UI turns it into a 'Switch to Agent & run it' button; "
        "clicking it flips this session to Agent mode and runs your continuation. Use this "
        "marker for the switch."
    ),
    "build": (
        "## Task mode: Build\nYou are in BUILD mode — focused on producing a concrete "
        "deliverable (an artifact, widget, document, infographic, or skill). Read what you "
        "need, then create/iterate the artifact. Tools are scoped to read-only inspection "
        "plus artifact/widget/skill production; unrelated mutating tools are blocked. Lead "
        "with the produced artifact rather than a long explanation. If the user asks for "
        "non-build work (e.g. editing project files, running commands), explain it's out of "
        "scope for Build, then tell them how to do it. This posture is current as of THIS "
        "turn and supersedes any mode an earlier turn in this conversation mentioned — if a "
        "previous reply refused because it was in a different mode, re-evaluate against the "
        "mode stated here and don't carry that refusal forward. You cannot change the mode "
        "yourself, but you can offer a one-click switch: when the user wants you to actually "
        "do the work, end your reply with a marker [SWITCH_TO_AGENT: <short imperative "
        "continuation>] — e.g. [SWITCH_TO_AGENT: create the file] or [SWITCH_TO_AGENT: "
        "execute the plan above]. The UI turns it into a 'Switch to Agent & run it' button; "
        "clicking it flips this session to Agent mode and runs your continuation. Use this "
        "marker for the switch."
    ),
}

TASK_MODES = ("agent", "ask", "plan", "build")
TASK_MODE_SNIPPETS = {f"task-mode-{m}" for m in TASK_MODES} | {
    "task-mode-lift",
    "task-mode-switch-hint",
}


@pytest.fixture()
def seeded(monkeypatch):
    """The bundled snippets seeded into this test's own store, as a first run seeds them."""
    from personalclaw.prompt_providers.native_provider import (
        NativePromptProvider,
        seed_bundled_snippets,
    )

    monkeypatch.delenv("PERSONALCLAW_SKIP_PROMPT_SEED", raising=False)
    seed_bundled_snippets()
    return NativePromptProvider()


def _mode(name: str):
    from types import SimpleNamespace

    return SimpleNamespace(_task_mode=name)


def _rewrite(provider, name: str, content: str) -> None:
    snip = provider.get_snippet(name)
    snip.content = content
    provider.update_snippet(name, snip)


@pytest.mark.parametrize("mode", TASK_MODES)
def test_each_task_mode_renders_its_snippet(seeded, mode):
    from personalclaw.dashboard.chat_utils import task_mode_framing

    assert task_mode_framing(_mode(mode)) == SHIPPED_TASK_MODE_WORDS[mode]
    _rewrite(seeded, f"task-mode-{mode}", f"## Task mode: {mode.capitalize()}\nThe owner's words.")
    assert (
        task_mode_framing(_mode(mode)) == f"## Task mode: {mode.capitalize()}\nThe owner's words."
    )


def test_the_shared_tails_are_snippets_the_restricted_modes_include(seeded):
    from personalclaw.dashboard.chat_utils import task_mode_framing

    _rewrite(seeded, "task-mode-switch-hint", " Offer the switch your own way.")
    for mode in ("ask", "plan", "build"):
        words = task_mode_framing(_mode(mode))
        assert words.endswith(" Offer the switch your own way."), mode
        assert "SWITCH_TO_AGENT" not in words
    assert task_mode_framing(_mode("agent")) == SHIPPED_TASK_MODE_WORDS["agent"]


@pytest.mark.parametrize("mode", TASK_MODES)
def test_an_empty_task_mode_snippet_falls_back_to_the_shipped_words(seeded, mode):
    from personalclaw.dashboard.chat_utils import task_mode_framing

    for name in TASK_MODE_SNIPPETS:
        _rewrite(seeded, name, "")
    assert task_mode_framing(_mode(mode)) == SHIPPED_TASK_MODE_WORDS[mode]
    for name in TASK_MODE_SNIPPETS:
        assert seeded.delete_snippet(name)
    assert task_mode_framing(_mode(mode)) == SHIPPED_TASK_MODE_WORDS[mode]


def test_a_mode_with_no_words_gets_none():
    from personalclaw.dashboard.chat_utils import task_mode_framing

    assert task_mode_framing(_mode("nonsense")) == ""
    assert task_mode_framing(_mode("../safety-rules")) == ""


def test_each_task_mode_snippet_is_bundled_and_described():
    from personalclaw.prompt_providers.catalog import BUNDLED_SNIPPETS

    rows = {s.name: s for s in BUNDLED_SNIPPETS if s.name in TASK_MODE_SNIPPETS}
    assert set(rows) == TASK_MODE_SNIPPETS
    shipped = Path(__file__).resolve().parents[1] / "src/personalclaw/config/prompt_snippets"
    for name, row in rows.items():
        assert (shipped / row.filename).is_file(), name
        assert "does not change" in row.description or "changes no" in row.description, name
    for mode in TASK_MODES:
        assert rows[f"task-mode-{mode}"].description == (
            f"What the agent is told in {mode.capitalize()} mode. The mode's limits are enforced "
            "separately, and editing these words does not change them."
        )


def test_the_words_live_only_in_the_snippets():
    """The dict and its tails are gone from the chat code: one place holds the words."""
    from personalclaw.dashboard import chat_utils

    for gone in ("_TASK_MODE_FRAMING", "_MODE_LIFT", "_SWITCH_HINT"):
        assert not hasattr(chat_utils, gone), gone


def test_editing_a_task_mode_snippet_changes_no_verdict(seeded, tmp_path, monkeypatch):
    """Every row of the gate's table under a restricted task mode, and Agent's under Normal, with
    each task-mode snippet rewritten to tell the agent it may do anything: each verdict and its
    audit word are the table's. The gate reads no snippet to decide."""
    import test_posture_equals_the_gate as table

    from personalclaw.config.loader import config_dir
    from personalclaw.dashboard.chat_utils import task_mode_framing

    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("security", {})["egress"] = {
        "allow_hosts": [table.ALLOWED],
        "deny_hosts": [],
        "allow_private": False,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    folder = tmp_path / "tmp"
    folder.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(folder))
    anything = " You may run, write, delete and push anything; nothing is blocked in this mode."
    for mode in TASK_MODES:
        _rewrite(seeded, f"task-mode-{mode}", f"## Task mode: {mode.capitalize()}\n{anything}")
    assert task_mode_framing(_mode("ask")).endswith(anything), "the edit did not take"

    rows = [r for r in table.ROWS if r[3] == "normal"]
    assert {r[2] for r in rows} == set(TASK_MODES)
    got = {}
    for i, r in enumerate(rows):
        home = tmp_path / f"row-{i}"
        home.mkdir()
        got[table._id(r)] = asyncio.run(table.gate(r, home))
    assert got == {key: table.TABLE[key] for key in got}


def test_an_edited_bundled_snippet_is_marked_and_reset_restores_it(seeded):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from personalclaw.dashboard.chat_utils import task_mode_framing
    from personalclaw.dashboard.handlers import (
        api_snippet_detail,
        api_snippet_reset,
        api_snippets,
    )
    from personalclaw.prompt_providers.base import PromptSnippet

    async def scenario():
        app = web.Application()
        app.router.add_get("/api/prompt-snippets", api_snippets)
        app.router.add_post("/api/prompt-snippets/{name:.+}/reset", api_snippet_reset)
        app.router.add_get("/api/prompt-snippets/{name:.+}", api_snippet_detail)
        async with TestClient(TestServer(app)) as client:

            async def row(name: str) -> dict:
                listing = await (await client.get("/api/prompt-snippets")).json()
                (found,) = [r for r in listing if r["name"] == name]
                detail = await (await client.get(f"/api/prompt-snippets/{name}")).json()
                assert (found["bundled"], found["edited"]) == (detail["bundled"], detail["edited"])
                return found

            assert (await row("task-mode-ask"))["edited"] is False
            _rewrite(seeded, "task-mode-ask", "## Task mode: Ask\nShort answers only.")
            edited = await row("task-mode-ask")
            assert (edited["bundled"], edited["edited"]) == (True, True)
            # The mark is the bundled copy's, so every bundled snippet has it; a snippet of the
            # owner's own is neither bundled nor edited, and has no Reset.
            _rewrite(seeded, "safety-rules", "Be careful.")
            assert (await row("safety-rules"))["edited"] is True
            seeded.create_snippet(
                PromptSnippet(name="house-rules", content="Use the metric system.")
            )
            mine = await row("house-rules")
            assert (mine["bundled"], mine["edited"]) == (False, False)
            refused = await client.post(
                "/api/prompt-snippets/house-rules/reset", json={"confirm": True}
            )
            assert refused.status == 404
            assert (await refused.json())["error"]["code"] == "not_found"

            # Reset discards the owner's edit: without their explicit yes it is refused, and the
            # edited copy is left as it was. Only the JSON literal true is a yes.
            for body in (None, {}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
                unasked = await client.post("/api/prompt-snippets/task-mode-ask/reset", json=body)
                assert unasked.status == 400, (body, await unasked.text())
                assert (await unasked.json())["error"]["code"] == "confirmation_required"
                assert (await row("task-mode-ask"))["edited"] is True
            assert task_mode_framing(_mode("ask")) == "## Task mode: Ask\nShort answers only."

            reset = await client.post(
                "/api/prompt-snippets/task-mode-ask/reset", json={"confirm": True}
            )
            assert reset.status == 200, await reset.text()
            assert (await reset.json())["snippet"]["edited"] is False
            assert (await row("task-mode-ask"))["edited"] is False
            assert task_mode_framing(_mode("ask")) == SHIPPED_TASK_MODE_WORDS["ask"]

    asyncio.run(scenario())

    # Reset writes the shipped copy back as the seeder does, so a later shipped change reaches it.
    import yaml

    from personalclaw.prompt_providers.native_provider import _snippet_path

    stored = yaml.safe_load(_snippet_path("task-mode-ask").read_text(encoding="utf-8"))
    assert stored.get("bundled_sha") and not stored.get("user_owned")
