"""The tool server an agent CLI starts is told its launch's own folder of the security log's spool.

A wrapped launch names its folder in the CLI's environment (``_launch_lock.py``), but the CLI starts
its tool server with the environment the client declares in ``session/new``, and a CLI is free to
give it no more (``acp.mcp_servers``). The server leaves a row the gateway did not take in that
folder, the only one of the spool its sandbox lets it write in, so it has to be told which. The
process reads the launch back from the wrap it was started through (``sandbox.held_launch``,
``AcpProcess.spool_launch``), and the client declares it with the server
(``AcpClient._core_mcp_servers``), as does each session a shared connection opens
(``AcpConnection.spool_launch``, ``open_acp_session_provider``). The rows themselves are followed
into the folder by ``test_an_agent_clis_tools_save_in_a_home_its_sandbox_fences``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from personalclaw import sandbox
from personalclaw.acp.client import AcpClient
from personalclaw.acp.mcp_servers import core_mcp_servers
from personalclaw.acp.session import AcpConnection
from personalclaw.acp.transport import AcpProcess
from personalclaw.config.loader import config_dir
from personalclaw.llm.acp_session_provider import open_acp_session_provider
from personalclaw.owner_only import AUDIT_SPOOL_LAUNCH_ENV

pytestmark = pytest.mark.quick


@pytest.fixture(autouse=True)
def _a_home_that_is_there():
    """Each test starts in a home that is there, since a launch gets a folder in no other."""
    config_dir()


class _Opened(Exception):
    """Raised by a stand-in ``session/new`` once it holds what it was sent."""


def _declared(server: dict) -> dict[str, str]:
    return {entry["name"]: entry["value"] for entry in server["env"]}


# closest: test_a_wrapped_launch_holds_its_lock_and_names_its_folder (test_each_launch_spools_into_its_own_folder.py); not extended because that one runs the launch, and this one reads its name back from the wrap  # noqa: E501
def test_a_launch_is_read_back_from_the_wrap_it_was_started_through():
    """A launch is read back from its own wrap, and from nothing that only looks like one."""
    launch = sandbox._make_a_launch()
    assert launch
    wrapped = sandbox._held(["/bin/true"], launch)
    assert sandbox.held_launch(wrapped) == launch
    assert sandbox.held_launch(["/bin/true"]) == ""
    assert sandbox.held_launch(sandbox._held(["/bin/true"], "")) == ""
    assert sandbox.held_launch([*wrapped[:5], "a" * 31, *wrapped[6:]]) == ""
    elsewhere = [*wrapped[:3], "/elsewhere/_launch_lock.py", *wrapped[4:]]
    assert sandbox.held_launch(elsewhere) == ""
    assert sandbox.held_launch([*wrapped[:6], "-", *wrapped[7:]]) == ""


# closest: test_core_spec_declares_the_isolated_home (test_acp_mcp_reachability.py); not extended because that one declares the home, and this one the launch's folder of the spool  # noqa: E501
def test_the_tool_server_is_declared_its_launchs_folder_and_no_other_name():
    """The declaration carries a launch's own name, and nothing that is not in its form."""
    launch = sandbox._make_a_launch()
    (server,) = core_mcp_servers(session_key="sk", spool_launch=launch)
    assert _declared(server)[AUDIT_SPOOL_LAUNCH_ENV] == launch
    for named in ("", "a" * 31, "A" * 32, launch + "0", "../" + launch[3:]):
        (server,) = core_mcp_servers(session_key="sk", spool_launch=named)
        assert AUDIT_SPOOL_LAUNCH_ENV not in _declared(server), named
    (server,) = core_mcp_servers(session_key="sk")
    assert AUDIT_SPOOL_LAUNCH_ENV not in _declared(server)


# closest: test_the_tool_server_is_declared_its_launchs_folder_and_no_other_name; not extended because this one goes through the process and the client a session/new is sent from  # noqa: E501
def test_session_new_declares_the_launch_the_cli_was_started_as(tmp_path):
    """The client declares the launch its process was started as, and none where it has none."""
    launch = sandbox._make_a_launch()
    cli = AcpProcess(command=["/bin/true"], work_dir=tmp_path)
    assert cli.spool_launch == ""
    cli._sandbox_handle = SimpleNamespace(argv=sandbox._held(["/bin/true"], launch))
    assert cli.spool_launch == launch
    client = SimpleNamespace(_session_key="sk", _extra_env=None, _transport=cli)
    (server,) = AcpClient._core_mcp_servers(client)  # type: ignore[arg-type]
    assert _declared(server)[AUDIT_SPOOL_LAUNCH_ENV] == launch
    cli._sandbox_handle = SimpleNamespace(argv=["/bin/true"])
    (server,) = AcpClient._core_mcp_servers(client)  # type: ignore[arg-type]
    assert AUDIT_SPOOL_LAUNCH_ENV not in _declared(server)


# closest: test_pooled_path_defaults_to_core (test_acp_mcp_reachability.py); not extended because that one's connection has no process, and this one's was started through a wrap  # noqa: E501
@pytest.mark.asyncio
async def test_a_concurrent_session_declares_the_launch_its_connection_was_started_as(tmp_path):
    """A session a shared connection opens declares the launch that connection runs in."""
    launch = sandbox._make_a_launch()
    cli = AcpProcess(command=["/bin/true"], work_dir=tmp_path)
    cli._sandbox_handle = SimpleNamespace(argv=sandbox._held(["/bin/true"], launch))
    connection = AcpConnection(None, None, transport=cli)
    assert connection.spool_launch == launch
    assert AcpConnection(None, None).spool_launch == ""
    sent: list[dict] = []

    async def new_session(params, *, session_files_dir=None):
        sent.append(params)
        raise _Opened

    connection.new_session = new_session  # type: ignore[method-assign]
    with pytest.raises(_Opened):
        await open_acp_session_provider(
            connection, runtime_id="acp:demo", cwd=tmp_path, session_key="sk"
        )
    (server,) = sent[0]["mcpServers"]
    assert _declared(server)[AUDIT_SPOOL_LAUNCH_ENV] == launch
