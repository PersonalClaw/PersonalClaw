"""Branch mechanic — the four cases the change enumerates, plus the
lineage read the child's breadcrumb depends on.

Branch is not rewind. Rewind REPLACES a timeline (the old tail becomes superseded);
Branch DUPLICATES one (both stay live and equal). The backend primitive is the already
shipped ``POST /api/chat/sessions/{session}/fork``, so nothing here re-tests forking in
general — it pins the four properties that each have a distinct failure mode:

  * branching from a USER message and from an ASSISTANT message — the index is into the
    backend's *visible* user/assistant list, so a role-dependent off-by-one is the
    natural bug and it produces a plausible-looking wrong transcript, not an error;
  * branching the SAME message repeatedly — a second branch off one message must not
    collide with the first;
  * a branch OF a branch — ``forked_from`` must chain to the immediate parent, or the
    breadcrumb walks to the wrong origin;

and the contract the breadcrumb reads: ``GET /api/chat/sessions/{session}`` must SERVE
``forked_from``, because that request is what a page reload makes. A parent held only in
navigation state is a breadcrumb that disappears on refresh.
"""

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from personalclaw.dashboard import chat_fork, chat_persistence, replaced_attempt
from personalclaw.dashboard.chat_persistence import save_session_to_history
from personalclaw.dashboard.chat_utils import full_session_messages
from personalclaw.turn_source import STEERED


def _visible(session) -> list[str]:
    """The session's transcript as the fork endpoint sees it."""
    return [m["content"] for m in session.messages if m["role"] in ("user", "assistant")]


def _seed(state, name: str, title: str = "") -> object:
    """A four-message conversation: u1 a1 u2 a2 — visible indices 0..3."""
    s = state.get_or_create_session(name)
    if title:
        s.title = title
        s._titled = True
    s.append("user", "u1", "msg msg-u")
    s.append("assistant", "a1", "msg msg-a")
    s.append("user", "u2", "msg msg-u")
    s.append("assistant", "a2", "msg msg-a")
    s.drain()
    return s


def _opened_without_its_file(tmp_path, monkeypatch, *, loaded: bool = False):
    """A gateway, and its chat ``src``, kept before, whose file could not be read as it was opened.
    With *loaded* the chat had taken in what the file holds when that failed."""
    load = chat_persistence.continue_kept_chat

    def fails(*args):
        if loaded:
            load(*args)
        raise OSError("the disk does not answer")

    state = _make_state(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(chat_persistence, "continue_kept_chat", fails)
        return state, state.get_or_create_session("src")


async def _branches(state, *bodies: dict) -> list[list[str]]:
    """What each branch of the chat ``src`` holds, asked for with each of *bodies* in turn."""
    held = []
    async with TestClient(TestServer(_make_app(state))) as client:
        for body in bodies:
            r = await client.post("/api/chat/sessions/src/fork", json=body)
            data = await r.json()
            assert r.status == 200, data
            held.append(_visible(state._sessions.get(data["key"])))
    return held


class TestBranchAtEitherRole:
    """`at_message_index` is INCLUSIVE into the visible list, and the visible list
    interleaves both roles — so the same index means a different cut depending on which
    role sits there. Both must land exactly."""

    @pytest.mark.asyncio
    async def test_branch_from_a_user_message_cuts_at_that_message(self, tmp_path):
        state = _make_state(tmp_path)
        _seed(state, "src")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            r = await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 2})
            assert r.status == 200
            data = await r.json()
        child = state._sessions.get(data["key"])
        # Inclusive of the clicked USER message, and it is the LAST message — the branch
        # opens with the question unanswered, ready to take a different direction.
        assert _visible(child) == ["u1", "a1", "u2"], _visible(child)
        assert data["messages"] == 3

    @pytest.mark.asyncio
    async def test_branch_from_an_assistant_message_carries_the_answer(self, tmp_path):
        state = _make_state(tmp_path)
        _seed(state, "src")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            r = await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 1})
            assert r.status == 200
            data = await r.json()
        child = state._sessions.get(data["key"])
        # The common case ("take this analysis in two directions"): the branch must
        # INCLUDE the answer being branched from. Off by one the other way would cut it
        # off and hand the user a branch that never saw the analysis.
        assert _visible(child) == ["u1", "a1"], _visible(child)
        assert _visible(child)[-1] == "a1"

    @pytest.mark.asyncio
    async def test_the_two_roles_at_adjacent_indices_differ_by_exactly_one_message(self, tmp_path):
        """The off-by-one guard: index 1 (assistant) and index 2 (user) must produce
        transcripts differing by exactly the user message between them. If either side
        silently shifted, this equality breaks while both branches still 'work'."""
        state = _make_state(tmp_path)
        _seed(state, "src")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            at_assistant = await (
                await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 1})
            ).json()
            at_user = await (
                await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 2})
            ).json()
        a = _visible(state._sessions.get(at_assistant["key"]))
        u = _visible(state._sessions.get(at_user["key"]))
        assert u == a + ["u2"], f"assistant-cut={a} user-cut={u}"

    @pytest.mark.asyncio
    async def test_the_index_is_a_place_in_the_list_the_page_shows(self, tmp_path):
        """🔴 Red before: the fork counted in the chat's file. While an answer is regenerated the
        file holds the old one until the next save, so a branch from the new answer, seconds old on
        the page, took the answer it replaces.

        Closest test: ``test_branch_from_an_assistant_message_carries_the_answer``, whose file and
        page hold the same."""
        state = _make_state(tmp_path)
        chat = _seed(state, "src")
        save_session_to_history(state, chat)
        chat._resumed_count, chat._dirty = len(chat.messages), False
        replaced = chat.messages.pop()
        replaced_attempt.hold(chat, chat.messages[-1], [replaced])
        chat.append("assistant", "a2 again", "msg msg-a")
        async with TestClient(TestServer(_make_app(state))) as client:
            r = await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 3})
            data = await r.json()
        assert r.status == 200, data
        child = state._sessions.get(data["key"])
        assert _visible(child) == ["u1", "a1", "u2", "a2 again"], _visible(child)

    @pytest.mark.asyncio
    async def test_a_chat_opened_without_its_file_still_branches_from_it(
        self, tmp_path, monkeypatch
    ):
        """A chat whose file could not be read as it was opened shows nothing, and what is kept of
        it stays. A branch of the whole chat takes that, once the file can be read again.

        Closest test: ``test_the_index_is_a_place_in_the_list_the_page_shows``, whose chat holds
        what its file holds."""
        before = _make_state(tmp_path)
        save_session_to_history(before, _seed(before, "src"))

        def unreadable(*_args):
            raise OSError("the disk does not answer")

        state = _make_state(tmp_path)
        with monkeypatch.context() as patched:
            patched.setattr(chat_persistence, "continue_kept_chat", unreadable)
            assert state.get_or_create_session("src").messages == []
        async with TestClient(TestServer(_make_app(state))) as client:
            r = await client.post("/api/chat/sessions/src/fork", json={})
            data = await r.json()
        assert r.status == 200, data
        child = state._sessions.get(data["key"])
        assert _visible(child) == ["u1", "a1", "u2", "a2"], _visible(child)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("loaded", [False, True], ids=["none of it", "it, and then failed"])
    async def test_a_chat_that_went_on_without_its_file_branches_with_it(
        self, tmp_path, monkeypatch, loaded
    ):
        """🔴 Red before: once anything new was said in it, a branch held only that. What is kept
        goes ahead of it, and once, also when the chat had taken it in before the opening failed.
        The page counts only what it shows, and a branch from there takes what is kept along.

        Closest test: ``test_a_chat_opened_without_its_file_still_branches_from_it``, where nothing
        new was said."""
        before = _make_state(tmp_path)
        save_session_to_history(before, _seed(before, "src"))
        state, chat = _opened_without_its_file(tmp_path, monkeypatch, loaded=loaded)
        chat.append("user", "u3", "msg msg-u")
        chat.append("assistant", "a3", "msg msg-a")
        chat.drain()
        shown = [m["content"] for m in full_session_messages(state, chat)]
        assert shown == [*(["u1", "a1", "u2", "a2"] if loaded else []), "u3", "a3"]

        everything = ["u1", "a1", "u2", "a2", "u3", "a3"]
        whole, to_the_question, to_the_second = await _branches(
            state, {}, {"at_message_index": shown.index("u3")}, {"at_message_index": 1}
        )
        assert whole == everything
        assert to_the_question == everything[:-1]
        assert to_the_second == (["u1", "a1"] if loaded else everything)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "ahead", [[], ["a0"]], ids=["a question, by its id", "an answer, by the question after it"]
    )
    async def test_a_message_whose_words_changed_is_in_the_branch_once(
        self, tmp_path, monkeypatch, ahead
    ):
        """The chat has other words for its first message than its file. It is that message all the
        same, so the one the file has does not go ahead of it.

        Closest test: ``test_a_chat_that_went_on_without_its_file_branches_with_it``, whose chat and
        file have the same words."""
        before = _make_state(tmp_path)
        chat = before.get_or_create_session("src")
        for words in ahead:
            chat.append("assistant", words, "msg msg-a")
        chat.append("user", "u1", "msg msg-u")
        chat.drain()
        save_session_to_history(before, chat)
        state, chat = _opened_without_its_file(tmp_path, monkeypatch, loaded=True)
        chat.messages[0]["content"] = "other words"
        chat.append("assistant", "a1", "msg msg-a")
        chat.drain()
        assert await _branches(state, {}) == [["other words", *(["u1"] if ahead else []), "a1"]]

    @pytest.mark.asyncio
    async def test_an_attempt_being_replaced_stays_out_of_a_branch_of_the_whole_chat(
        self, tmp_path
    ):
        """The file still holds it, so it is one message longer than the chat. It is not one the
        chat lacks.

        Closest test: ``test_the_index_is_a_place_in_the_list_the_page_shows``, whose new answer is
        there already."""
        state = _make_state(tmp_path)
        chat = _seed(state, "src")
        save_session_to_history(state, chat)
        chat._dirty = False
        replaced = chat.messages.pop()
        replaced_attempt.hold(chat, chat.messages[-1], [replaced])
        assert await _branches(state, {}) == [["u1", "a1", "u2"]]

    @pytest.mark.asyncio
    async def test_an_answer_being_replaced_stays_out_though_no_person_asked_for_it(self, tmp_path):
        """An automation started the turn, so the chat begins with a row nobody said. What was sent
        into the turn is the first message in memory, and in the file the old answer is ahead of it.

        Closest test:
        ``test_an_attempt_being_replaced_stays_out_of_a_branch_of_the_whole_chat``, whose chat and
        file begin with the same message."""
        state = _make_state(tmp_path)
        chat = state.get_or_create_session("src")
        chat.append("inject", "Look at the lease.", "msg")
        chat.append("assistant", "a1", "msg msg-a")
        chat.append("user", "u1", "msg msg-u", meta={STEERED: True})
        chat.drain()
        save_session_to_history(state, chat)
        chat._dirty = False
        start, answer, sent_into_it = chat.messages
        chat.messages[:] = [start, sent_into_it]
        replaced_attempt.hold(chat, start, [answer, sent_into_it])
        assert await _branches(state, {}) == [["u1"]]

    @pytest.mark.asyncio
    async def test_what_was_cleared_stays_out_of_a_branch(self, tmp_path):
        """A cleared chat's file keeps the messages until the chat is longer than they were. The
        first branch asks for a save of the chat, so a second one is asked for after it.

        Closest test:
        ``test_an_attempt_being_replaced_stays_out_of_a_branch_of_the_whole_chat``, whose chat
        begins where its file does."""
        state = _make_state(tmp_path)
        chat = _seed(state, "src")
        save_session_to_history(state, chat)
        chat.messages.clear()  # as `turn_events.on_clear` does
        chat.append("assistant", "Conversation cleared.", "msg msg-a")
        chat.append("user", "u3", "msg msg-u")
        chat.drain()
        assert await _branches(state, {}, {}) == [["Conversation cleared.", "u3"]] * 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("held", [2, 1], ids=["from a question on", "from an answer on"])
    async def test_two_messages_in_the_same_words_are_two_messages(self, tmp_path, held):
        """What goes ahead is told by the first message in memory. Its words were said before, so
        by them alone it would be the earlier one, and what came between would be missing.

        Closest test: ``test_fork_reads_full_history_from_disk_when_memory_capped``, where every
        message has words of its own."""
        state = _make_state(tmp_path)
        chat = state.get_or_create_session("src")
        for role, words in (("user", "Go on."), ("assistant", "Done.")) * 2:
            chat.append(role, words, "msg")
        chat.drain()
        save_session_to_history(state, chat)
        chat.messages = chat.messages[-held:]
        chat._dirty = False
        assert await _branches(state, {}) == [["Go on.", "Done.", "Go on.", "Done."]]


class TestAnEarlierVersionAsABranch:
    @pytest.mark.asyncio
    async def test_it_takes_what_is_kept_of_a_chat_that_went_on_without_its_file(
        self, tmp_path, monkeypatch
    ):
        """Closest test: ``test_a_chat_that_went_on_without_its_file_branches_with_it``, about the
        other route."""
        before = _make_state(tmp_path)
        save_session_to_history(before, _seed(before, "src"))
        state, chat = _opened_without_its_file(tmp_path, monkeypatch)
        chat.append("user", "u3", "msg msg-u")
        chat.drain()
        old_tail = [{"role": "user", "content": "u3 old"}]
        chat.messages[0]["rewound"] = [{"messages": old_tail, "ts": "2026-09-26T09:00:00+00:00"}]
        app = _make_app(state)
        app.router.add_post(
            "/api/chat/sessions/{session}/fork-rewound", chat_fork.api_chat_session_fork_rewound
        )
        async with TestClient(TestServer(app)) as client:
            r = await client.post("/api/chat/sessions/src/fork-rewound", json={"index": 0})
            data = await r.json()
        assert r.status == 200, data
        child = state._sessions.get(data["key"])
        assert _visible(child) == ["u1", "a1", "u2", "a2", "u3 old"], _visible(child)

    @pytest.mark.asyncio
    async def test_its_index_is_a_place_in_the_list_the_page_shows_too(self, tmp_path):
        """🔴 Red before: the route counted in the chat's own rows. A chat that went on in a new file
        after a restart shows its older file's messages first, so the message you had edited was not
        found, or another one was.

        Closest test: ``test_the_index_is_a_place_in_the_list_the_page_shows``, about the other
        route."""
        before = _make_state(tmp_path)
        older = "dashboard:chat-1"
        before.conversation_log.append(older, "user", "u0", tab_id="one-tab")
        before.conversation_log.append(older, "assistant", "a0")
        newer = _seed(before, "chat-2")
        newer._tab_id = "one-tab"
        save_session_to_history(before, newer)

        state = _make_state(tmp_path)
        chat = state.get_or_create_session("chat-2")
        old_tail = [
            {"role": "user", "content": "u2 old"},
            {"role": "assistant", "content": "a2 old"},
        ]
        chat.messages[2]["rewound"] = [{"messages": old_tail, "ts": "2026-09-26T09:00:00+00:00"}]
        shown = [m["content"] for m in full_session_messages(state, chat)]
        assert shown == ["u0", "a0", "u1", "a1", "u2", "a2"]

        app = _make_app(state)
        app.router.add_post(
            "/api/chat/sessions/{session}/fork-rewound", chat_fork.api_chat_session_fork_rewound
        )
        async with TestClient(TestServer(app)) as client:
            r = await client.post(
                "/api/chat/sessions/chat-2/fork-rewound", json={"index": shown.index("u2")}
            )
            data = await r.json()
        assert r.status == 200, data
        child = state._sessions.get(data["key"])
        assert _visible(child) == ["u0", "a0", "u1", "a1", "u2 old", "a2 old"], _visible(child)


class TestBranchTheSameMessageRepeatedly:
    @pytest.mark.asyncio
    async def test_same_message_branches_twice_into_two_independent_children(self, tmp_path):
        state = _make_state(tmp_path)
        _seed(state, "src", title="Original")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            first = await (
                await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 1})
            ).json()
            second = await (
                await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 1})
            ).json()

        # Distinct slots — a repeat branch must not collide with, or overwrite, the first.
        assert first["key"] != second["key"]
        c1, c2 = state._sessions.get(first["key"]), state._sessions.get(second["key"])
        assert _visible(c1) == _visible(c2) == ["u1", "a1"]
        # Both point at the same origin, and the origin is untouched by either.
        assert c1.forked_from == c2.forked_from == "dashboard:src"
        assert _visible(state._sessions.get("src")) == ["u1", "a1", "u2", "a2"]

    @pytest.mark.asyncio
    async def test_branches_diverge_independently_after_the_split(self, tmp_path):
        """Both timelines stay live and equal — that is the whole mechanic. Writing into
        one branch must not appear in the other, nor in the parent."""
        state = _make_state(tmp_path)
        _seed(state, "src")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            a = await (
                await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 1})
            ).json()
            b = await (
                await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 1})
            ).json()
        left, right = state._sessions.get(a["key"]), state._sessions.get(b["key"])
        left.append("user", "left direction", "msg msg-u")
        left.drain()
        right.append("user", "right direction", "msg msg-u")
        right.drain()
        assert _visible(left) == ["u1", "a1", "left direction"]
        assert _visible(right) == ["u1", "a1", "right direction"]
        assert _visible(state._sessions.get("src")) == ["u1", "a1", "u2", "a2"]


class TestBranchOfABranch:
    @pytest.mark.asyncio
    async def test_nesting_chains_to_the_immediate_parent_not_the_root(self, tmp_path):
        state = _make_state(tmp_path)
        _seed(state, "root", title="Original")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            mid = await (
                await client.post("/api/chat/sessions/root/fork", json={"at_message_index": 1})
            ).json()
            mid_session = state._sessions.get(mid["key"])
            mid_session.append("user", "u3", "msg msg-u")
            mid_session.append("assistant", "a3", "msg msg-a")
            mid_session.drain()
            leaf = await (
                await client.post(
                    f"/api/chat/sessions/{mid['key']}/fork", json={"at_message_index": 2}
                )
            ).json()

        leaf_session = state._sessions.get(leaf["key"])
        # The breadcrumb walks ONE hop: a leaf must name the intermediate branch, not the
        # root, or "Branched from" sends the user to a conversation they never branched.
        assert leaf_session.forked_from == f"dashboard:{mid['key']}"
        assert leaf_session.forked_from != "dashboard:root"
        # …and the leaf carries the intermediate's own added history, indexed against the
        # INTERMEDIATE's visible list (u1 a1 u3) — not the root's.
        assert _visible(leaf_session) == ["u1", "a1", "u3"], _visible(leaf_session)

    @pytest.mark.asyncio
    async def test_three_deep_still_chains_one_hop_at_a_time(self, tmp_path):
        state = _make_state(tmp_path)
        _seed(state, "root")
        app = _make_app(state)
        keys = ["root"]
        async with TestClient(TestServer(app)) as client:
            for _ in range(3):
                child = await (
                    await client.post(f"/api/chat/sessions/{keys[-1]}/fork", json={})
                ).json()
                keys.append(child["key"])
        for parent, child in zip(keys, keys[1:]):
            assert state._sessions.get(child).forked_from == f"dashboard:{parent}"


class TestBreadcrumbSurvivesAReload:
    """The breadcrumb reads persisted state through the endpoint a reload calls. If the
    detail endpoint does not serve it, the breadcrumb can only exist in whatever
    navigation created the branch — and vanishes on the first refresh."""

    @pytest.mark.asyncio
    async def test_detail_endpoint_serves_forked_from_and_the_parents_title(self, tmp_path):
        state = _make_state(tmp_path)
        _seed(state, "src", title="Q3 planning thread")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            child = await (
                await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 1})
            ).json()
            # Exactly the request a browser reload of #/chat/<key> makes.
            detail = await (await client.get(f"/api/chat/sessions/{child['key']}")).json()

        assert detail["forked_from"] == "dashboard:src"
        assert detail["forked_from_title"] == "Q3 planning thread"

    @pytest.mark.asyncio
    async def test_an_unbranched_session_reports_no_lineage(self, tmp_path):
        state = _make_state(tmp_path)
        _seed(state, "plain")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            detail = await (await client.get("/api/chat/sessions/plain")).json()
        # Empty, not absent-and-undefined-shaped: the field is always present so the
        # frontend branches on one value rather than on presence.
        assert detail["forked_from"] == ""
        assert detail["forked_from_title"] == ""

    @pytest.mark.asyncio
    async def test_title_is_resolved_at_read_time_so_renaming_the_parent_follows(self, tmp_path):
        """The child's own title ("Fork of X") is a copy frozen at branch time. The
        breadcrumb must NOT be that copy — rename the parent and the breadcrumb follows."""
        state = _make_state(tmp_path)
        parent = _seed(state, "src", title="Old name")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            child = await (await client.post("/api/chat/sessions/src/fork", json={})).json()
            assert child["title"] == "Fork of Old name"  # the frozen copy
            parent.title = "New name"
            detail = await (await client.get(f"/api/chat/sessions/{child['key']}")).json()

        assert detail["forked_from_title"] == "New name"
        assert detail["title"] == "Fork of Old name", "the child's own title is untouched"

    @pytest.mark.asyncio
    async def test_a_deleted_origin_reports_an_empty_title_not_a_dead_link(self, tmp_path):
        """ "" means the origin no longer resolves, which is what lets the frontend render
        unlinked text instead of a link into nothing. `forked_from` still says the session
        WAS branched — that history is not rewritten."""
        state = _make_state(tmp_path)
        _seed(state, "src", title="Doomed")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            child = await (await client.post("/api/chat/sessions/src/fork", json={})).json()
            state._sessions.pop("src", None)
            if state.conversation_log:
                path = state.conversation_log._path("dashboard:src")
                if path.exists():
                    path.unlink()
                state.conversation_log._invalidate_cache("dashboard:src")
            detail = await (await client.get(f"/api/chat/sessions/{child['key']}")).json()

        assert detail["forked_from"] == "dashboard:src"
        assert detail["forked_from_title"] == ""

    @pytest.mark.asyncio
    async def test_lineage_survives_the_parent_being_disk_only(self, tmp_path):
        """A parent evicted from memory (gateway restart / restore_sessions=false) still
        names itself: the title comes off the persisted metadata line."""
        state = _make_state(tmp_path)
        _seed(state, "src", title="Long-running record")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            child = await (await client.post("/api/chat/sessions/src/fork", json={})).json()
            # Drop the live parent, keeping its persisted history — the fork endpoint
            # already flushed it to disk.
            state._sessions.pop("src", None)
            detail = await (await client.get(f"/api/chat/sessions/{child['key']}")).json()

        assert detail["forked_from"] == "dashboard:src"
        assert detail["forked_from_title"] == "Long-running record"


class TestExistingRefusalsAreReusedNotReinvented:
    @pytest.mark.asyncio
    async def test_a_non_persistent_session_refuses_rather_than_branching(self, tmp_path):
        """The frontend hides the affordance on temporary/incognito (canFork reads the
        session's memory_mode); this pins the refusal the hiding is derived FROM, so the
        two can't drift into a visible button that errors."""
        state = _make_state(tmp_path)
        s = _seed(state, "temp")
        s.memory_mode = "temporary"
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            r = await client.post("/api/chat/sessions/temp/fork", json={"at_message_index": 1})
            body = await r.json()
        assert r.status == 400
        assert body["error"] == "cannot fork a non-persistent session"

    @pytest.mark.asyncio
    async def test_the_fork_cap_429_carries_a_readable_sentence(self, tmp_path):
        """errText() (web/src/lib/errText.ts) surfaces a JSON body's `error` string
        verbatim, so this text is literally what the user reads. A bare status or a
        serialized object would reach them as "HTTP 429"."""
        state = _make_state(tmp_path)
        _seed(state, "src")
        app = _make_app(state)
        original = chat_fork._MAX_SESSIONS_FOR_FORK
        chat_fork._MAX_SESSIONS_FOR_FORK = 1
        try:
            async with TestClient(TestServer(app)) as client:
                r = await client.post("/api/chat/sessions/src/fork", json={})
                body = await r.json()
        finally:
            chat_fork._MAX_SESSIONS_FOR_FORK = original
        assert r.status == 429
        assert body["error"] == "session cap reached (1)"
        assert isinstance(body["error"], str) and body["error"][0].isalpha()

    @pytest.mark.asyncio
    async def test_an_out_of_range_index_is_refused_not_clamped(self, tmp_path):
        """A clamp would make a mis-translated frontend index look like it worked. The
        endpoint refuses, which is what makes an index bug findable."""
        state = _make_state(tmp_path)
        _seed(state, "src")
        app = _make_app(state)
        async with TestClient(TestServer(app)) as client:
            r = await client.post("/api/chat/sessions/src/fork", json={"at_message_index": 9})
            body = await r.json()
        assert r.status == 400
        assert "out of range" in body["error"]
        assert "have 4 visible messages" in body["error"]
