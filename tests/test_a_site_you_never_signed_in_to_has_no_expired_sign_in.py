"""A site you never signed in to has no expired sign-in.

The first browser task on a site makes a profile for it, with no sign-in in it. When that task
ended any way but finished, the next one read the profile as a sign-in that had expired, and
stopped to ask for one before it opened a page, on a site that may never ask. A profile that still
says it is new, with no sign-in ever recorded, is now none at all. Everything unclear about such a
file still reads as expired.

A finished run on a public page was the other half of it: it was recorded as a sign-in, good for two
weeks, and after that the next task stopped to ask for one. A record now says what it rests on:
whether a run really met the site's sign-in page. Without that a finished run records nothing, and
an old record that ran out counts as none. With it, the next task is asked about before it starts.

What is a sign-in page is read from its address, by whole parts of the path: an author's page is
none. A run that read nothing but such pages did nothing of its task, so it asks and is not done.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from personalclaw.action_providers import browse_provider as bp
from personalclaw.action_providers.base import ActionContext
from personalclaw.browse import handoff
from personalclaw.browse.loop import (
    PARK_LOGIN_REQUIRED,
    PARK_STEP_EXHAUSTED,
    PARK_STUCK,
    BrowseLoopResult,
    run_browse_loop,
)

pytestmark = [pytest.mark.quick]

START = "https://shop.example.test/lamps"
LOGIN = "https://shop.example.test/login"
#: What a step answers when it stops for a person.
ASKS = "needs_input"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


class _Runs(list):
    """The start pages of the runs that reached the browser. *parks* is what each stops for in turn,
    ``""`` and a run past its end for one that finishes, and *account* the loop's account of a run
    that finishes, when it matters. A run that stops is no failed one: it is ok, and parked."""

    parks: list[str]
    account: BrowseLoopResult | None


@pytest.fixture
def runs(monkeypatch) -> _Runs:
    """Only the browser and the loop are stood in for."""
    reached = _Runs()
    reached.parks, reached.account = [], None

    async def _open(_self, _cfg, _ctx, **_kw):
        return object(), object(), None

    async def _loop(**kw):
        reached.append(kw["start_url"])
        why = reached.parks[len(reached) - 1] if len(reached) <= len(reached.parks) else ""
        if why:
            return BrowseLoopResult(
                ok=True, goal=kw["goal"], final_url=kw["start_url"], parked=True, park_reason=why
            )
        if reached.account is not None:
            return reached.account
        return BrowseLoopResult(ok=True, goal=kw["goal"], final_url=kw["start_url"])

    monkeypatch.setattr(bp.BrowseActionProvider, "_open", _open)
    monkeypatch.setattr(bp, "run_browse_loop", _loop)
    return reached


def _task(start_url: str = START, *, answered: bool = False) -> Any:
    """One browser task, *answered* when a person's "I have signed in" started it again."""
    config = {
        "goal": "Check the lamp prices",
        "start_url": start_url,
        "cdp_url": "ws://127.0.0.1:9222/devtools/page/GATEWAYPROFILE",
    }
    ctx = ActionContext(event="manual")
    if answered:
        object.__setattr__(ctx, "answer", "I have signed in")
    return asyncio.run(bp.BrowseActionProvider().execute(config, ctx))


def _finished(result: Any) -> bool:
    return result.success is True and result.outcome != ASKS


def _profile(home: Path) -> tuple[Path, dict]:
    """The site's profile, as its file and what the file says."""
    for path in home.rglob("*.json"):
        said = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(said, dict) and "auth_state" in said:
            return path, said
    raise AssertionError("the first run left no profile, so this proves nothing")


def _rewrite(home: Path, changed: dict, *, without: tuple[str, ...] = ()) -> dict:
    path, said = _profile(home)
    said.update(changed)
    for key in without:
        said.pop(key, None)
    path.write_text(json.dumps(said), encoding="utf-8")
    return said


def _three_weeks_pass(home: Path) -> None:
    """Every time the profile holds, three weeks further back."""
    said = _profile(home)[1]
    keys = ("created_at", "last_login_at", "session_valid_until")
    _rewrite(home, {key: said[key] - 21 * 24 * 60 * 60.0 for key in keys if said.get(key)})


# closest: test_the_run_connects_to_its_own_tab_and_to_nothing_else (test_browse_grant.py); not extended because it is one run, and this fault is in what the second reads  # noqa: E501
def test_the_task_after_an_unfinished_one_runs_without_asking_for_a_sign_in(home, runs) -> None:
    """🔴 Red before: the second task stopped before it opened a page, and said that the saved
    sign-in had expired."""
    runs.parks = [PARK_STEP_EXHAUSTED]
    assert _task().outcome == ASKS, "the first run did not stop, so this proves nothing"
    assert handoff.session_state(START) == handoff.SESSION_ABSENT
    second = _task()
    assert runs == [START, START] and _finished(second), second.stdout


# closest: test_the_task_after_an_unfinished_one_runs_without_asking_for_a_sign_in; not extended because that first run ends unfinished, and this one finishes  # noqa: E501
def test_a_public_page_read_again_after_three_weeks_asks_nobody(home, runs) -> None:
    """🔴 Red before: the first run was recorded as a sign-in that is good for two weeks, so a weekly
    automation on a page anybody may read stopped every other week to ask for one."""
    assert _finished(_task())
    assert _profile(home)[1]["last_login_at"] == 0, "a public page was recorded as a sign-in"
    _three_weeks_pass(home)
    second = _task()
    assert runs == [START, START] and _finished(second), second.stdout


@pytest.mark.parametrize(
    "old",
    [
        {"auth_state": "active", "last_login_at": 100.0, "session_valid_until": 200.0},
        {"auth_state": "expired", "last_login_at": 100.0, "session_valid_until": 0.0},
        {"auth_state": "expired", "last_login_at": 0.0, "session_valid_until": 0.0},
    ],
    ids=["one that ran out", "one that says expired", "a new one read as expired"],
)
def test_an_old_record_of_a_public_page_stops_nobody_and_is_not_made_again(home, runs, old) -> None:
    """🔴 Red before: records from before this was kept brought the question back for good."""
    _task()
    _rewrite(home, old, without=("sign_in_page_met",))
    second = _task()
    assert runs == [START, START] and _finished(second), second.stdout
    said = _profile(home)[1]
    assert said["last_login_at"] <= 100.0 and not said.get("sign_in_page_met")


# closest: test_an_old_record_of_a_public_page_stops_nobody_and_is_not_made_again; not extended because that record lacks the word, and here it is written as text  # noqa: E501
@pytest.mark.parametrize(
    ("written", "asks"), [("false", False), ("true", True), ("perhaps", False)]
)
def test_whether_a_sign_in_page_was_met_is_read_by_the_word_written(home, runs, written, asks):
    """A record somebody wrote by hand may say it as text. A word that is neither counts as no, so
    the task runs, and asks when it meets the page."""
    assert _finished(_task())
    ran_out = {"auth_state": "expired", "last_login_at": 100.0, "session_valid_until": 0.0}
    _rewrite(home, {**ran_out, "sign_in_page_met": written})
    second = _task()
    assert (second.outcome == ASKS) is asks, f"written as {written!r}, and it asked: {not asks}"
    assert runs == ([START] if asks else [START, START])


# closest: test_a_public_page_read_again_after_three_weeks_asks_nobody; not extended because that site has no sign-in page  # noqa: E501
def test_a_sign_in_page_met_and_answered_is_a_sign_in_and_asks_first_once_it_ran_out(home, runs):
    """🔴 Red before: nothing said that the page had been met. The rest holds today's handoff."""
    runs.parks = [PARK_LOGIN_REQUIRED]
    assert _task().outcome == ASKS
    assert _finished(_task(answered=True))
    said = _profile(home)[1]
    assert said["sign_in_page_met"] is True and said["last_login_at"] > 0
    assert _finished(_task()), "a sign-in in its time was asked for again"
    _three_weeks_pass(home)
    fourth = _task()
    assert runs == [START] * 3, "the task started on a sign-in that had run out"
    assert fourth.outcome == ASKS and handoff.REASON_SESSION_EXPIRED in fourth.stdout


# closest: test_a_sign_in_page_met_and_answered_is_a_sign_in_and_asks_first_once_it_ran_out; not extended because here nobody ever signed in  # noqa: E501
def test_a_sign_in_page_met_and_not_answered_stops_the_next_task_before_it_starts(home, runs):
    """🔴 Red before: it was asked about as a sign-in that had expired, not as one that never was."""
    runs.parks = [PARK_LOGIN_REQUIRED]
    assert _task().outcome == ASKS
    second = _task()
    assert runs == [START], "the second task started"
    assert second.outcome == ASKS and handoff.REASON_NO_SESSION in second.stdout


# closest: test_a_sign_in_page_met_and_not_answered_stops_the_next_task_before_it_starts; not extended because that site has no sign-in to lose  # noqa: E501
def test_a_sign_in_page_met_in_its_time_ends_the_sign_in(home, runs) -> None:
    """🔴 Red before: the page left nothing behind, so each next task ran into it again until the two
    weeks were over."""
    runs.parks = [PARK_LOGIN_REQUIRED, "", PARK_LOGIN_REQUIRED]
    _task()
    assert _finished(_task(answered=True))
    assert _task().outcome == ASKS
    fourth = _task()
    assert runs == [START] * 3, "the next task ran into the sign-in page again"
    assert fourth.outcome == ASKS and handoff.REASON_SESSION_EXPIRED in fourth.stdout


# closest: test_a_sign_in_page_met_and_answered_is_a_sign_in_and_asks_first_once_it_ran_out; not extended because that page turns up during the run  # noqa: E501
def test_a_start_page_that_is_a_sign_in_page_counts_as_met(home, runs) -> None:
    """🔴 Red before: nothing said what the record rests on. The stop leaves nothing behind, and the
    run that finishes after the answer is recorded, with the page as its reason."""
    asked = _task(LOGIN)
    assert runs == [], "the sign-in page was opened without asking"
    assert asked.outcome == ASKS and handoff.REASON_NO_SESSION in asked.stdout
    assert not list(home.rglob("*.meta.json")), "a profile was made before any run"
    assert _finished(_task(LOGIN, answered=True))
    said = _profile(home)[1]
    assert said["sign_in_page_met"] is True and said["last_login_at"] > 0
    assert _finished(_task(LOGIN)), "a sign-in in its time was asked for again"


# closest: test_a_start_page_that_is_a_sign_in_page_counts_as_met; not extended because there is no profile on that site, and here a public page made one  # noqa: E501
def test_a_question_asked_before_a_run_leaves_nothing_for_the_sites_other_pages(home, runs) -> None:
    """🔴 Red before: the public page had been recorded as a sign-in, so nobody was asked at the
    sign-in page. Asking met no page, so the public page still runs after it."""
    assert _finished(_task())
    asked = _task(LOGIN)
    assert asked.outcome == ASKS and handoff.REASON_NO_SESSION in asked.stdout
    assert _profile(home)[1]["sign_in_page_met"] is False, "asking was recorded as a page met"
    third = _task()
    assert runs == [START, START] and _finished(third), third.stdout


class _Page:
    """A page at *url*, whatever address was asked for: the site may have sent the browser on."""

    def __init__(self, url: str) -> None:
        self.url = url

    async def html(self) -> str:
        return "<html><body><p>Lamps</p></body></html>"

    async def current_url(self) -> str:
        return self.url

    async def screenshot(self) -> str:
        return ""


class _Session:
    async def start(self) -> None:
        return None

    async def navigate(self, url: str) -> Any:
        return SimpleNamespace(ok=True, allowed=True, url=url, reason="", error="")


async def _says_done(_prompt: str) -> str:
    return "DONE"


def _account(*pages: str) -> BrowseLoopResult:
    """The real loop's account of a run from :data:`START` that read *pages*, a step each, and said
    that it was done."""
    read = [
        asyncio.run(
            run_browse_loop(
                goal="Check the lamp prices",
                start_url=START,
                session=_Session(),
                page=_Page(url),
                decide=_says_done,
                max_steps=1,
            )
        )
        for url in pages
    ]
    account = replace(read[-1], steps=tuple(step for one in read for step in one.steps))
    assert [step.url for step in account.steps] == list(pages), "the steps are not the pages read"
    return account


# closest: test_a_sign_in_page_met_and_not_answered_stops_the_next_task_before_it_starts; not extended because that model tried to sign in, and this one only read the page  # noqa: E501
@pytest.mark.parametrize("why", ["", PARK_STEP_EXHAUSTED, PARK_STUCK])
def test_a_run_that_read_nothing_but_sign_in_pages_asks_and_is_not_finished(home, runs, why):
    """🔴 Red before: the site sent the browser to its sign-in page, the model said so and was done,
    and the automation read as finished every time, with nothing of it done."""
    runs.account = replace(_account(LOGIN, LOGIN), parked=bool(why), park_reason=why)
    ended = _task()
    assert ended.outcome == ASKS and handoff.REASON_NO_SESSION in ended.stdout
    assert _profile(home)[1]["sign_in_page_met"] is True


# closest: test_a_run_that_read_nothing_but_sign_in_pages_asks_and_is_not_finished; not extended because that run's profile is still there when it ends  # noqa: E501
def test_a_profile_removed_during_the_run_does_not_lose_the_page_it_met(home, runs, monkeypatch):
    """🔴 Red before: the run read as finished. Its end makes the profile again, with the page met
    and no sign-in, so the next task is asked before it starts."""
    runs.account = _account(LOGIN)
    under_way = bp.run_browse_loop

    async def _loses_its_profile(**kw):
        _profile(home)[0].unlink()
        return await under_way(**kw)

    monkeypatch.setattr(bp, "run_browse_loop", _loses_its_profile)
    ended = _task()
    assert ended.outcome == ASKS and handoff.REASON_NO_SESSION in ended.stdout
    assert _profile(home)[1]["sign_in_page_met"] is True
    assert _task().outcome == ASKS and runs == [START]


@pytest.mark.parametrize("pages", [(START, LOGIN), (LOGIN, START)], ids=["last", "on the way"])
def test_a_run_that_also_read_another_page_finishes_with_its_notes(home, runs, pages) -> None:
    """A run that did its work and passed a sign-in page keeps its result. 🔴 Red before: it was
    recorded as a sign-in, and its row did not say where it ended. No cut takes that away."""
    runs.account = _account(*pages)
    assert _finished(_task())
    assert _profile(home)[1]["last_login_at"] == 0, "it was recorded as a sign-in"
    said = " Its last page was a sign-in page."
    for notes in ([], ["two lamps"], ["n" * 5000]):
        row = bp.BrowseActionProvider._done_sentence(replace(runs.account, notes=notes))
        assert row.endswith(said) is (pages[-1] == LOGIN), row[-80:]


# closest: test_a_run_that_read_nothing_but_sign_in_pages_asks_and_is_not_finished; not extended because nobody had ever signed in there  # noqa: E501
def test_a_sign_in_found_dead_at_the_end_of_a_run_is_said_to_have_ended(home, runs) -> None:
    """🔴 Red before: the run read as finished. The person did sign in on this machine, so the
    question says that the sign-in is over, and not that there never was one. The sign-in is one
    from before the word was kept, so the word in the end is this run's."""
    runs.parks = [PARK_LOGIN_REQUIRED]
    _task()
    assert _finished(_task(answered=True))
    _rewrite(home, {}, without=("sign_in_page_met",))
    assert handoff.session_state(START) == handoff.SESSION_FRESH
    runs.account = _account(LOGIN)
    ended = _task()
    assert ended.outcome == ASKS and handoff.REASON_SESSION_EXPIRED in ended.stdout
    assert _profile(home)[1]["sign_in_page_met"] is True
    assert handoff.session_state(START) == handoff.SESSION_EXPIRED


# closest: test_a_run_that_read_nothing_but_sign_in_pages_asks_and_is_not_finished; not extended because these steps differ in what they did  # noqa: E501
def test_a_click_on_the_sign_in_page_changes_nothing_and_an_address_opened_does(home, runs) -> None:
    """🔴 Red before, the click: it read as finished. A NAVIGATE stands under the address it was
    asked for: the run read a public page, opened the sign-in page from there, and was done."""
    read = _account(LOGIN, LOGIN)
    first, last = read.steps
    runs.account = replace(read, steps=(replace(first, action=f"NAVIGATE {LOGIN}"), last))
    assert _finished(_task())
    runs.account = replace(read, steps=(replace(first, action="CLICK 1"), last))
    assert _task().outcome == ASKS


# closest: test_a_run_that_read_nothing_but_sign_in_pages_asks_and_is_not_finished; not extended because this run sent a form  # noqa: E501
def test_a_run_that_sent_a_form_is_not_judged_by_its_pages() -> None:
    """The step that sent it stands under the page that came of it. Nor is one judged that started
    on a sign-in page: it was asked about before it ran."""
    account = _account(LOGIN)
    judge = bp.BrowseActionProvider._read_only_sign_in_pages
    assert account.visited_urls == (START,), "the start is not kept as it was asked for"
    assert judge(account, START) is True, "the control: nothing but the sign-in page was read"
    assert judge(replace(account, submissions=("a form",)), START) is False
    assert judge(account, LOGIN) is False


def test_a_finished_run_that_ended_on_a_sign_in_page_is_never_a_sign_in(home, runs) -> None:
    """🔴 Red before: it was recorded as one, though the site still asked for it at the end."""
    runs.parks = [PARK_LOGIN_REQUIRED]
    _task()
    runs.account = _account(START, LOGIN)
    assert _finished(_task(answered=True))
    assert _profile(home)[1]["last_login_at"] == 0


@pytest.mark.parametrize(
    ("path", "is_one"),
    [
        ("/authors/jane", False),
        ("/blog/sso-explained", False),
        ("/session/newest", False),
        ("/new/session", False),
        ("/lamps?next=/login", False),
        ("/", False),
        ("/auth/start", True),
        ("/oauth/start", True),
        ("/oauth2/v2.0/start", True),
        ("/session/new", True),
        ("/en/Login/", True),
        ("/login.php", True),
        ("/users/sign_in", True),
        ("/authwall", True),
        ("/realms/shop/login-actions/authenticate", True),
        ("/wp-login.php", True),
        ("/docs/oauth2", True),
    ],
)
def test_a_sign_in_page_is_told_by_whole_parts_of_its_path(path, is_one) -> None:
    """🔴 Red before, the first three: each has the beginning of a sign-in address in it. And
    ``/wp-login.php``, which was none."""
    assert handoff.looks_like_login_url(f"https://shop.example.test{path}") is is_one


def test_a_task_that_starts_on_an_authors_page_is_not_asked_for_a_sign_in(home, runs) -> None:
    """🔴 Red before: ``/authors`` begins as ``/auth`` does, so it was asked before it ran."""
    author = "https://shop.example.test/authors/jane"
    assert _finished(_task(author)) and runs == [author]


#: A sign-in recorded long ago: with no time, one that ran out, and one that outlasts this test.
SIGNED_IN = {"last_login_at": 100.0}
RAN_OUT = {**SIGNED_IN, "session_valid_until": 200.0}
IN_ITS_TIME = {**SIGNED_IN, "session_valid_until": 4102444800.0}
MET = {"sign_in_page_met": True}
NO_WORD = ("auth_state",)


@pytest.mark.parametrize(
    ("changed", "without", "reads", "in_banner"),
    [
        ({}, NO_WORD, handoff.SESSION_EXPIRED, True),
        (IN_ITS_TIME, NO_WORD, handoff.SESSION_FRESH, False),
        ({"auth_state": "something else"}, (), handoff.SESSION_EXPIRED, True),
        ({"auth_state": "something else", **IN_ITS_TIME}, (), handoff.SESSION_FRESH, False),
        ({"auth_state": "active"}, (), handoff.SESSION_EXPIRED, None),
        (SIGNED_IN, (), handoff.SESSION_EXPIRED, None),
        ({"auth_state": "expired"}, (), handoff.SESSION_ABSENT, False),
        ({"auth_state": "expired", **MET}, (), handoff.SESSION_EXPIRED, True),
        ({"auth_state": "active", **RAN_OUT}, (), handoff.SESSION_ABSENT, None),
        ({"auth_state": "active", **RAN_OUT, **MET}, (), handoff.SESSION_EXPIRED, None),
        (MET, (), "needed", False),
        ({"sign_in_page_met": "perhaps"}, (), handoff.SESSION_ABSENT, False),
    ],
    ids=[
        "it does not say how it stands",
        "it does not say, with a sign-in in its time",
        "it says a word nobody knows",
        "it says a word nobody knows, with a sign-in in its time",
        "it says active, with no sign-in recorded",
        "it says new, with a sign-in and no time",
        "it says expired",
        "it says expired, and the page was met",
        "its time is over",
        "its time is over, and the page was met",
        "it is new, and the page was met",
        "it is new, and says of the page a word nobody knows",
    ],
)
def test_what_each_profile_reads_as(home, runs, changed, without, reads, in_banner) -> None:
    """What the next task does with each, and whether the banner names the site, which goes with it.
    ``None`` is a profile whose banner is not in question."""
    _task()
    said = _rewrite(home, changed, without=without)
    assert handoff.session_state(START) == reads
    if in_banner is not None:
        assert said["site"] and (said["site"] in str(handoff.expired_sites())) is in_banner


def test_a_profile_that_cannot_be_read_still_reads_as_expired(home, runs) -> None:
    """Green before and after."""
    _task()
    _profile(home)[0].write_text("{", encoding="utf-8")
    assert handoff.session_state(START) == handoff.SESSION_EXPIRED


# closest: test_what_each_profile_reads_as; not extended because it reads one verdict, and this follows the next two tasks  # noqa: E501
@pytest.mark.parametrize("unreadable", [True, False], ids=["it cannot be read", "it has no word"])
def test_an_unclear_profile_asks_once_and_not_again(home, runs, unreadable) -> None:
    """🔴 Red before: it asked at every task until one was recorded as a sign-in, and again once that
    ran out. The question leaves a clear record, and that proves no sign-in."""
    _task()
    if unreadable:
        _profile(home)[0].write_text("{", encoding="utf-8")
    else:
        _rewrite(home, {}, without=NO_WORD)
    assert _task().outcome == ASKS
    third = _task()
    assert runs == [START, START] and _finished(third), third.stdout
