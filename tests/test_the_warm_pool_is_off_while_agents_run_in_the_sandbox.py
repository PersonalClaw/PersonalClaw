"""The warm pool is off while an agent runs its CLI in the sandbox, so its chats start cold.

A warm-pool process starts before any chat, so its CLI's tool server is told no chat: it learns
the chat that claims it from a file the claim writes in the home (``session_pid.tie_to_session``).
The home view does not show that file to a sandboxed process on macOS
(``sandbox._home_view_rules``), so a sandboxed one could name no chat in its PersonalClaw tool
calls (``mcp_core.UNNAMED_CALL``). So the pool asks its agent's provider whether its launch is
sandboxed, as the launch decides it (``AcpAgentProvider.runs_in_the_sandbox``), and when it is, it
fills and claims nothing and the log says so: the chat starts cold, and its CLI is told its chat
as it starts (``PERSONALCLAW_SESSION_KEY``, ``acp.transport.AcpProcess.spawn``). With the sandbox
off, the pool fills and claims.

It fails closed. Wherever this machine has a sandbox backend, the pool also stays off for a
provider whose launch it cannot ask (one that is not an ``AcpAgentProvider``), for a provider that
cannot be built, and when the backend check itself fails; the log says it can't check the agent's
sandbox setting. Where the machine has no backend, the start asks nothing, and the fill still asks
each warm process before it starts it.

macOS runs each CLI in its sandbox. For Linux the backend check is answered as Linux answers it
(``sandbox._probe_unshare``) and the CLI runs on the host, so only the gate is shown there.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import select
import subprocess
import sys
from typing import Any

import pytest
from test_a_sandbox_writes_in_the_home_only_where_it_works import homes, on_macos  # noqa: F401

from personalclaw import sandbox, session
from personalclaw.config import AppConfig
from personalclaw.llm.acp_agent import AcpAgentProvider, _factory
from personalclaw.mcp_core import UNNAMED_CALL
from personalclaw.session import SessionManager

#: The fixture the tests here take by name. Named once, so the import counts as used.
_FIXTURES = (homes,)
pytestmark = [pytest.mark.security, pytest.mark.quick]

#: The chat each case opens.
_CHAT = "dashboard:chat-1"

#: The log line the pool says itself off with.
_OFF = "Warm pool is off while agents run in the sandbox; chats start cold"

#: The stand-in CLI: a shell that starts its tool server once for each line it reads, and ends
#: when its input closes.
_CLI = 'while read line; do "$0" -B -c "$1"; done'


def _tool_server(src: str) -> str:
    """The stand-in tool server: one PersonalClaw tool call through the tool server's own
    dispatch (``mcp_core._call_as_its_session``), with the gateway's answer about the chat and the
    tool itself stood in for, so what it prints is which chat the call was made for."""
    return (
        "import json, sys\n"
        f"sys.path.insert(0, {src!r})\n"
        "from personalclaw import mcp_core, memory_writes\n"
        "mcp_core._turn_reach = lambda key: (memory_writes.PERSISTENT, False)\n"
        "mcp_core._aggregated_call_tool = (\n"
        "    lambda name, args: 'named ' + mcp_core._resolve_session_key()\n"
        ")\n"
        "print('result:' + json.dumps(mcp_core._call_as_its_session('memory_search', {})))\n"
    )


class _CliOfItsOwn(AcpAgentProvider):
    """An agent runtime whose CLI is :data:`_CLI`, launched as an agent CLI is
    (``AcpProcess.spawn``): through its sandbox tier's wrap inside ``sandbox_writes.serving_tools``,
    and told its chat only when it has one. Everything else is the real provider's. It keeps its
    process apart from the client's, so nothing in the session manager signals it, and it ends
    when its input closes."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(command=["stand-in-cli"], **kwargs)
        self._cli: subprocess.Popen[bytes] | None = None
        self._handle: Any = None
        self.told: str | None = None

    async def start(self) -> None:
        import personalclaw
        from personalclaw import sandbox_writes
        from personalclaw.sandbox_providers import resolve_provider
        from personalclaw.sandbox_providers.base import SandboxSpec

        src = os.path.dirname(os.path.dirname(personalclaw.__file__))
        argv = ["/bin/sh", "-c", _CLI, sys.executable, _tool_server(src)]
        with sandbox_writes.serving_tools():
            self._handle = resolve_provider(self._sandbox).wrap(
                SandboxSpec(mode=self._sandbox_mode), argv
            )
        env = {k: v for k, v in os.environ.items() if k != "PERSONALCLAW_SESSION_KEY"}
        if self._session_key:
            env["PERSONALCLAW_SESSION_KEY"] = self._session_key
        self.told = self._session_key or ""
        self._cli = subprocess.Popen(
            self._handle.argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )

    def call_a_tool(self) -> str:
        """Have the CLI's tool server make one call, and return what it answered."""
        cli = self._cli
        assert cli is not None and cli.stdin is not None and cli.stdout is not None
        cli.stdin.write(b"call\n")
        cli.stdin.flush()
        out = b""
        while b"\n" not in out.partition(b"result:")[2]:
            ready, _, _ = select.select([cli.stdout], [], [], 60)
            assert ready, ("the tool server answered nothing in 60 s", out)
            chunk = os.read(cli.stdout.fileno(), 65536)
            assert chunk, ("the CLI ended before its tool server answered", out)
            out += chunk
        return json.loads(out.partition(b"result:")[2].partition(b"\n")[0])

    async def shutdown(self) -> None:
        cli, self._cli = self._cli, None
        if cli is not None:
            assert cli.stdin is not None and cli.stdout is not None
            cli.stdin.close()
            cli.wait(timeout=60)
            cli.stdout.close()
        handle, self._handle = self._handle, None
        if handle is not None:
            handle.cleanup()

    @property
    def pid(self) -> int | None:
        return self._cli.pid if self._cli is not None else None

    def is_process_alive(self) -> bool:
        return self._cli is not None and self._cli.poll() is None

    @property
    def exit_code(self) -> int | None:
        return self._cli.returncode if self._cli is not None else None


async def _a_chats_call(mode: str) -> tuple[str, list[_CliOfItsOwn], _CliOfItsOwn]:
    """With a warm pool of one, the pool's agent at sandbox *mode*: open :data:`_CHAT`, have its
    CLI's tool server make one call, and return what it answered, every provider built (the
    start's probe included) and the chat's."""
    built: list[_CliOfItsOwn] = []

    def factory(session_key=None, agent=None, channel_id=None, cwd=None, **_kwargs):
        provider = _CliOfItsOwn(
            session_key=session_key or None, channel_id=channel_id, sandbox_mode=mode
        )
        built.append(provider)
        return provider

    cfg = AppConfig()
    cfg.session.pool_size = 1
    mgr = SessionManager(cfg, provider_factory=factory)
    try:
        await mgr.start_pool()
        fills = [t for t in mgr._background_tasks if t is not mgr._pool_health_task]
        await asyncio.wait_for(asyncio.gather(*fills), timeout=60)
        provider, _is_new, _resumed = await mgr.get_or_create(_CHAT)
        try:
            assert isinstance(provider, _CliOfItsOwn)
            answer = await asyncio.to_thread(provider.call_a_tool)
        finally:
            mgr.release(_CHAT)
    finally:
        await mgr.close_all()
    return answer, built, provider


# closest: test_claims_from_pool_when_agent_matches (test_session_pool.py); not extended because that one stands a mock in for the claimed process, and this one claims a CLI that runs in its sandbox and has its tool server make a call  # noqa: E501
@on_macos
@pytest.mark.asyncio
async def test_macos_a_chats_tool_call_names_its_chat_with_the_sandbox_on(homes, caplog):
    """While the pool's agent runs in the sandbox the pool is off: the chat starts cold, its CLI
    told its chat as it starts, and its tool server's call names that chat. The log says the pool
    is off, and no warm process was started."""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    answer, built, chat = await _a_chats_call("auto")
    assert answer == f"named {_CHAT}", ("unnamed" if UNNAMED_CALL in answer else "other", answer)
    assert UNNAMED_CALL not in answer
    assert chat.told == _CHAT
    assert [p.told for p in built if p.told is not None] == [_CHAT]
    assert _OFF in caplog.text


@pytest.fixture
def linux_backend(monkeypatch):
    """The backend check answered as a Linux host that can sandbox answers it (``namespace``),
    and each launch left unwrapped, as no Linux launcher runs here."""
    real_probe = sandbox._probe_unshare
    sandbox.reset_backend()
    monkeypatch.setattr(sandbox, "_probe_unshare", lambda: True)
    monkeypatch.setattr(sandbox, "wrap_program_argv", lambda argv, mode="auto", **_kw: (argv, None))
    yield
    monkeypatch.setattr(sandbox, "_probe_unshare", real_probe)
    sandbox.reset_backend()


# closest: test_macos_a_chats_tool_call_names_its_chat_with_the_sandbox_on; not extended because that one runs the CLI in the macOS sandbox, and this one answers the backend check as Linux does  # noqa: E501
@pytest.mark.asyncio
async def test_linux_the_warm_pool_fills_and_claims_nothing_with_the_sandbox_on(
    homes, linux_backend, caplog
):
    """Not a red: on Linux a tie written after the launch is most likely still shown (the
    launcher hides what is in the home when it starts, ``sandbox_launcher._hide_unadmitted``).
    Here the CLI runs on the host, so without the gate the call names its chat through the tie,
    from a warm process the chat claimed. With the gate, with the backend check answered
    ``namespace``, no warm process is filled or claimed, the chat starts cold told its chat, and
    the call names it."""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    assert sandbox.detect_backend(config_mode="auto") == "namespace"
    answer, built, chat = await _a_chats_call("auto")
    assert answer == f"named {_CHAT}", answer
    assert [p.told for p in built if p.told is not None] == [_CHAT], [p.told for p in built]
    assert chat.told == _CHAT
    assert _OFF in caplog.text


# closest: test_claims_from_pool_when_agent_matches (test_session_pool.py); not extended because that one stands a mock in for the claimed process, and this one claims a real one and has its tool server make a call  # noqa: E501
@pytest.mark.asyncio
async def test_with_the_sandbox_off_a_warm_process_is_claimed_and_its_call_names_its_chat(
    homes, caplog
):
    """Must not break: with the pool's agent's sandbox off, the pool fills one warm process, the
    chat claims it, and its tool server names the chat through the tie. The log does not say the
    pool is off. (The claim then refills the pool, so a second warm process may have
    started by the time the manager closes.)"""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    answer, built, chat = await _a_chats_call("off")
    assert answer == f"named {_CHAT}", answer
    assert chat.told == ""
    assert chat is next(p for p in built if p.told is not None)
    assert _OFF not in caplog.text


def _an_entry(mode: str) -> Any:
    """The ``acp:<cli>`` entry the runtime's own factory reads (``acp_agent._factory``): a plain
    local object, its CLI ``stand-in-cli`` and its sandbox mode *mode*, for the factory case
    below."""

    class _Entry:
        """A stand-in ``acp:<cli>`` entry: what the factory reads, and no credential."""

        def __init__(self) -> None:
            self.name = "acp:stand-in"
            self.options = {"command": ["stand-in-cli"], "sandbox_mode": mode}
            self.credential = None
            self.model = None

    return _Entry()


# closest: test_with_the_sandbox_off_a_warm_process_is_claimed_and_its_call_names_its_chat; not extended because that one builds the test's own provider class, and this one the provider the acp:<cli> runtime's own factory builds, as the pool builds each warm process  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "off"])
async def test_the_pool_asks_the_provider_the_acp_runtimes_own_factory_builds(
    homes, monkeypatch, mode
):
    """The gate asks a provider that the ``acp:<cli>`` runtime's own factory built
    (``acp_agent._factory``), called as the pool calls its factory for each warm process
    (``SessionManager._pool_provider``), not a provider class of the test's own. That provider
    is an ``AcpAgentProvider`` with the builtin tier and the entry's mode, and it answers the
    sandbox for "auto" and not for "off". The entry is a stand-in with no credential, and the
    backend check answers each mode and records what the gate asked it."""

    entry: Any = _an_entry(mode)

    def factory(session_key=None, **kwargs):
        return _factory(entry=entry, session_key=session_key, **kwargs)

    asked: list[str] = []

    def detect_backend(config_mode="auto"):
        asked.append(config_mode)
        return "none" if config_mode == "off" else "sandbox-exec"

    monkeypatch.setattr(sandbox, "detect_backend", detect_backend)
    cfg = AppConfig()
    cfg.session.pool_size = 1
    mgr = SessionManager(cfg, provider_factory=factory)
    try:
        provider = mgr._pool_provider()
        try:
            assert isinstance(provider, AcpAgentProvider), type(provider)
            assert type(provider) is AcpAgentProvider, type(provider)
            assert (provider._sandbox, provider._sandbox_mode) == ("none", mode)
            asked.clear()
            assert session._runs_in_the_sandbox(provider) is (mode == "auto"), mode
            assert asked == [mode], asked
        finally:
            await provider.shutdown()
    finally:
        await mgr.close_all()


#: The log line the pool says itself off with when its provider is not one whose own launch the
#: gate can ask.
_UNCHECKED = (
    "Warm pool is off: PersonalClaw can't check this agent's sandbox setting; chats start cold"
)


class _HoldsAnAcpProvider:
    """A pool provider that holds an ``AcpAgentProvider`` and is not one, as a provider layer of
    its own would be. Its start launches nothing: it only says it was started."""

    def __init__(self, inner: AcpAgentProvider) -> None:
        self.inner = inner
        self.started = False
        self.shut = False

    async def start(self) -> None:
        self.started = True

    async def shutdown(self) -> None:
        self.shut = True
        await self.inner.shutdown()

    @property
    def pid(self) -> int | None:
        return None

    def is_process_alive(self) -> bool:
        return self.started and not self.shut

    @property
    def exit_code(self) -> int | None:
        return None


class _OfNoKnownType:
    """A pool provider of a type the gate does not know. Its start launches nothing: it only says
    it was started."""

    def __init__(self) -> None:
        self.started = False
        self.shut = False

    async def start(self) -> None:
        self.started = True

    async def shutdown(self) -> None:
        self.shut = True

    @property
    def pid(self) -> int | None:
        return None

    def is_process_alive(self) -> bool:
        return self.started and not self.shut

    @property
    def exit_code(self) -> int | None:
        return None


def _a_pool_factory(kind: str, built: list[Any]):
    """The pool's factory for *kind*: the ``acp:<cli>`` runtime's own at sandbox mode ``auto``
    (``acp``), a provider holding one at ``auto`` (``wrapper``) or at ``off`` (``wrapper-off``), a
    type the gate does not know (``unknown``), or one whose every build raises (``raises``). Each
    provider built goes to *built*."""

    def factory(session_key=None, **kwargs):
        if kind == "raises":
            raise RuntimeError("the pool's provider cannot be built")
        if kind == "unknown":
            provider: Any = _OfNoKnownType()
        else:
            mode = "off" if kind == "wrapper-off" else "auto"
            provider = _factory(entry=_an_entry(mode), session_key=session_key, **kwargs)
            if kind != "acp":
                provider = _HoldsAnAcpProvider(provider)
        built.append(provider)
        return provider

    return factory


def _backend(monkeypatch, answer: str) -> list[str]:
    """The backend check stood in, as the factory case stands it in: *answer* for every mode but
    ``off``, which answers ``none``; for ``raises``, every call raises. Returns the modes asked."""
    asked: list[str] = []

    def detect_backend(config_mode="auto"):
        asked.append(config_mode)
        if answer == "raises":
            raise RuntimeError("the backend check fails")
        return "none" if config_mode == "off" else answer

    monkeypatch.setattr(sandbox, "detect_backend", detect_backend)
    return asked


def _recording_starts_and_shutdowns(factory, started: list[Any], shut: list[Any]):
    """*factory*, with each provider's start and shutdown recorded on the provider itself: its
    start goes to *started* and launches nothing, and its shutdown goes to *shut* and still runs."""

    def recording(session_key=None, **kwargs):
        provider = factory(session_key=session_key, **kwargs)
        shutdown = provider.shutdown

        async def start() -> None:
            started.append(provider)

        async def shutdown_and_say_so() -> None:
            shut.append(provider)
            await shutdown()

        provider.start = start
        provider.shutdown = shutdown_and_say_so
        return provider

    return recording


async def _the_pool_stays_off(kind: str, caplog, line: str, other: str) -> None:
    """With a warm pool of one built from *kind*'s factory: the gate says the pool's agent counts
    as in the sandbox (``SessionManager._pool_agent_runs_in_the_sandbox``) and the log says *line*
    once and never *other*. start_pool then builds and fills nothing: the gate's one probe is all
    that is built (none where the build raises), and it is never started and is shut down, an
    ``AcpAgentProvider`` probe as much as one of the test's own classes."""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    built: list[Any] = []
    started: list[Any] = []
    shut: list[Any] = []
    factory = _a_pool_factory(kind, built)
    if kind == "acp":
        factory = _recording_starts_and_shutdowns(factory, started, shut)
    cfg = AppConfig()
    cfg.session.pool_size = 1
    mgr = SessionManager(cfg, provider_factory=factory)
    try:
        assert await mgr._pool_agent_runs_in_the_sandbox() is True, kind
        assert caplog.text.count(line) == 1, kind
        await mgr.start_pool()
        fills = [t for t in mgr._background_tasks if t is not mgr._pool_health_task]
        await asyncio.wait_for(asyncio.gather(*fills), timeout=60)
        assert mgr._warm_pool.qsize() == 0, kind
        assert caplog.text.count(line) == 1, kind
        assert other not in caplog.text, kind
        assert len(built) == (0 if kind == "raises" else 1), (kind, len(built))
        held = [p for p in built if isinstance(p, (_HoldsAnAcpProvider, _OfNoKnownType))]
        assert [p for p in held if p.started] == [], kind
        assert [p for p in held if not p.shut] == [], kind
        assert started == [], kind
        assert shut == (built if kind == "acp" else []), kind
    finally:
        await mgr.close_all()


# closest: test_the_pool_asks_the_provider_the_acp_runtimes_own_factory_builds; not extended because that one asks the module's gate about one provider, and this one has the manager's gate and the pool start for a provider holding one and for a type the gate does not know  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, answer",
    [
        ("wrapper", "sandbox-exec"),
        ("wrapper", "namespace"),
        ("unknown", "sandbox-exec"),
        ("unknown", "namespace"),
    ],
    ids=["wrapper-sandbox-exec", "wrapper-namespace", "unknown-sandbox-exec", "unknown-namespace"],
)
async def test_with_a_sandbox_backend_the_pool_is_off_for_a_provider_it_cannot_ask(
    homes, monkeypatch, caplog, kind, answer
):
    """Fail closed: where the backend check answers a backend for ``auto``, the pool
    stays off for a pool provider that is not an ``AcpAgentProvider``, a provider holding one
    included, and the log says it can't check that agent's sandbox setting. The backend check is
    asked for mode ``auto`` only."""
    asked = _backend(monkeypatch, answer)
    await _the_pool_stays_off(kind, caplog, _UNCHECKED, _OFF)
    assert asked and set(asked) == {"auto"}, asked


# closest: test_with_a_sandbox_backend_the_pool_is_off_for_a_provider_it_cannot_ask; not extended because that one has the backend check answer, and this one has it raise  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["wrapper", "unknown"])
async def test_with_the_backend_check_raising_the_pool_is_off_for_a_provider_it_cannot_ask(
    homes, monkeypatch, caplog, kind
):
    """Fail closed: a backend check that raises is no ``none``, so the pool stays off
    for a pool provider that is not an ``AcpAgentProvider``, and the log says why."""
    _backend(monkeypatch, "raises")
    await _the_pool_stays_off(kind, caplog, _UNCHECKED, _OFF)


# closest: test_with_a_sandbox_backend_the_pool_is_off_for_a_provider_it_cannot_ask; not extended because that one builds a provider, and this one has the build raise  # noqa: E501
@pytest.mark.asyncio
async def test_with_a_sandbox_backend_a_pool_provider_that_cannot_be_built_keeps_the_pool_off(
    homes, monkeypatch, caplog
):
    """Fail closed: where the backend check answers a backend, a pool provider whose build raises
    leaves the gate nothing to ask, so the pool stays off and the log says why."""
    _backend(monkeypatch, "sandbox-exec")
    await _the_pool_stays_off("raises", caplog, _UNCHECKED, _OFF)


# closest: test_with_a_sandbox_backend_the_pool_is_off_for_a_provider_it_cannot_ask; not extended because that one holds a provider at mode auto, and this one pins what the rule costs: a held provider whose entry says off  # noqa: E501
@pytest.mark.asyncio
async def test_with_a_sandbox_backend_a_wrapper_whose_entry_says_off_keeps_the_pool_off(
    homes, monkeypatch, caplog
):
    """The cost of failing closed: nothing is read from a provider the gate cannot ask, so a
    provider holding one whose entry says ``off`` keeps the pool off where this machine has a
    backend, though its own launch would run unsandboxed. Its chats start cold."""
    _backend(monkeypatch, "sandbox-exec")
    await _the_pool_stays_off("wrapper-off", caplog, _UNCHECKED, _OFF)


# closest: test_the_pool_asks_the_provider_the_acp_runtimes_own_factory_builds; not extended because that one asks the module's gate, and this one the manager's, with the log line it says  # noqa: E501
@pytest.mark.asyncio
async def test_with_the_sandbox_on_the_managers_gate_says_so_for_an_acp_provider(
    homes, monkeypatch, caplog
):
    """For the ``acp:<cli>`` runtime's own provider at mode ``auto``, with the backend check
    answering ``sandbox-exec``, the manager's gate answers yes and the log says the pool is off
    while agents run in the sandbox, not the unchecked line."""
    _backend(monkeypatch, "sandbox-exec")
    await _the_pool_stays_off("acp", caplog, _OFF, _UNCHECKED)


# closest: test_with_the_sandbox_off_a_warm_process_is_claimed_and_its_call_names_its_chat; not extended because that one runs an AcpAgentProvider with its own mode off, and this one a provider the gate cannot ask on a machine with no sandbox backend  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["wrapper", "unknown"])
async def test_with_no_sandbox_backend_the_pool_fills_with_no_probe_for_a_provider_it_cannot_ask(
    homes, monkeypatch, caplog, kind
):
    """Where the backend check answers ``none`` for ``auto``, the pool works for a pool provider
    that is not an ``AcpAgentProvider``. No probe is built: the only provider built is the warm
    process, started and in the pool, and the log says neither line."""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    _backend(monkeypatch, "none")
    built: list[Any] = []
    cfg = AppConfig()
    cfg.session.pool_size = 1
    mgr = SessionManager(cfg, provider_factory=_a_pool_factory(kind, built))
    try:
        await mgr.start_pool()
        fills = [t for t in mgr._background_tasks if t is not mgr._pool_health_task]
        await asyncio.wait_for(asyncio.gather(*fills), timeout=60)
        assert len(built) == 1, (kind, len(built))
        assert built[0].started is True, kind
        assert mgr._warm_pool.qsize() == 1, kind
        assert _OFF not in caplog.text, kind
        assert _UNCHECKED not in caplog.text, kind
    finally:
        await mgr.close_all()


# closest: test_with_no_sandbox_backend_the_pool_fills_with_no_probe_for_a_provider_it_cannot_ask; not extended because that one fills the pool with a provider the gate cannot ask, and this one has the fill ask an AcpAgentProvider whose own launch runs in the sandbox  # noqa: E501
@pytest.mark.asyncio
async def test_with_no_sandbox_backend_the_fill_asks_an_acp_provider_before_it_starts_it(
    homes, monkeypatch, caplog
):
    """Where the pool's own check for a sandbox backend (``session._no_sandbox_backend``) finds
    none, the start builds no probe, so the fill asks each warm process before it starts it. An
    ``AcpAgentProvider`` whose own launch still runs in the sandbox is never started and is shut
    down, the pool stays off and empty, and the log says the pool is off while agents run in the
    sandbox, once."""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    monkeypatch.setattr(session, "_no_sandbox_backend", lambda: True)
    _backend(monkeypatch, "sandbox-exec")
    built: list[Any] = []
    started: list[Any] = []
    shut: list[Any] = []
    factory = _recording_starts_and_shutdowns(_a_pool_factory("acp", built), started, shut)
    cfg = AppConfig()
    cfg.session.pool_size = 1
    mgr = SessionManager(cfg, provider_factory=factory)
    try:
        await mgr.start_pool()
        fills = [t for t in mgr._background_tasks if t is not mgr._pool_health_task]
        await asyncio.wait_for(asyncio.gather(*fills), timeout=60)
        assert caplog.text.count(_OFF) == 1
        assert _UNCHECKED not in caplog.text
        assert started == []
        assert mgr._warm_pool.qsize() == 0
        assert len(built) == 1, len(built)
        assert isinstance(built[0], AcpAgentProvider), type(built[0])
        assert shut == built
        await mgr._fill_warm_pool()
        assert len(built) == 1, len(built)
        assert started == []
    finally:
        await mgr.close_all()


# closest: test_with_no_sandbox_backend_the_fill_asks_an_acp_provider_before_it_starts_it; not extended because that one has the start skip its probe on a machine with no backend, and this one has a backend and a fill that runs in a reload before the start asks again  # noqa: E501
@pytest.mark.asyncio
async def test_in_a_reload_the_fill_asks_an_acp_provider_before_the_start_asks_again(
    homes, monkeypatch, caplog
):
    """Where the backend check answers a backend, a reload clears the pool's off state, then shuts
    down the old provider's chats before the start asks again. A fill that runs then (a refill
    scheduled before the reload can) asks each warm process before it starts it: an
    ``AcpAgentProvider`` whose own launch runs in the sandbox is never started and is shut down,
    the pool stays off and empty, the start then builds nothing more, and the log says the pool is
    off while agents run in the sandbox, once."""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    _backend(monkeypatch, "sandbox-exec")
    built: list[Any] = []
    started: list[Any] = []
    shut: list[Any] = []
    factory = _recording_starts_and_shutdowns(_a_pool_factory("acp", built), started, shut)
    reloaded = AppConfig()
    reloaded.session.pool_size = 1
    monkeypatch.setattr(AppConfig, "load", staticmethod(lambda: reloaded))
    monkeypatch.setattr(AppConfig, "create_provider_factory", lambda self: factory)
    cfg = AppConfig()
    cfg.session.pool_size = 1
    mgr = SessionManager(cfg, provider_factory=factory)
    in_the_window: list[int] = []

    class _AnOldChat:
        """A chat of the provider the reload replaces. The reload shuts it down after it lets go
        of the pool's lock and before the start asks again, and a fill runs then."""

        def __init__(self) -> None:
            self.provider = self

        async def shutdown(self) -> None:
            in_the_window.append(len(built))
            await mgr._fill_warm_pool()

    old_chat: Any = _AnOldChat()
    mgr._sessions["dashboard:old-chat"] = old_chat
    try:
        await mgr.reload_provider_factory()
        assert in_the_window == [0], in_the_window
        assert caplog.text.count(_OFF) == 1, "the pool did not say it is off, once"
        assert _UNCHECKED not in caplog.text
        assert started == []
        assert mgr._warm_pool.qsize() == 0
        assert len(built) == 1, len(built)
        assert isinstance(built[0], AcpAgentProvider), type(built[0])
        assert shut == built
        await mgr._fill_warm_pool()
        assert len(built) == 1, len(built)
        assert started == []
    finally:
        await mgr.close_all()


# closest: test_with_a_sandbox_backend_the_pool_is_off_for_a_provider_it_cannot_ask; not extended because that one has the start ask first, and this one a fill that runs before any start has asked, as a refill after a reload can  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["wrapper", "unknown"])
async def test_with_a_sandbox_backend_a_refill_starts_no_provider_it_cannot_ask(
    homes, monkeypatch, caplog, kind
):
    """Where the backend check answers a backend, a fill that runs before the start has asked
    still asks each warm process before it starts it. A pool provider that is not an
    ``AcpAgentProvider`` is never started and is shut down, the pool stays off and empty, and the
    log says it can't check that agent's sandbox setting, once."""
    caplog.set_level(logging.INFO, logger="personalclaw.session")
    _backend(monkeypatch, "sandbox-exec")
    built: list[Any] = []
    cfg = AppConfig()
    cfg.session.pool_size = 1
    mgr = SessionManager(cfg, provider_factory=_a_pool_factory(kind, built))
    try:
        await mgr._fill_warm_pool()
        assert caplog.text.count(_UNCHECKED) == 1, kind
        assert _OFF not in caplog.text, kind
        assert mgr._warm_pool.qsize() == 0, kind
        assert len(built) == 1, (kind, len(built))
        assert built[0].started is False, kind
        assert built[0].shut is True, kind
        await mgr._fill_warm_pool()
        assert len(built) == 1, (kind, len(built))
    finally:
        await mgr.close_all()
