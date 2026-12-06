"""PersonalClaw has one OAuth client, and nothing else builds a sign-in's parts (#3862).

A remote MCP server's sign-in and an app's both run on ``personalclaw.oauth_client``: PKCE, the
code exchange, renewal and the sign-ins in progress live there and nowhere else, so a fix to one
reaches every sign-in. The module imports nothing of PersonalClaw's, so it stays below everything
that signs in (the structural baseline records it outside the import cycle).

Test list first: the closest existing rail is ``tests/rails/test_one_request_body_reader.py``,
which holds every other module off the one function that owns a job, from source, the same way.
It is not extended because it is that function's rule and deep; this one names its own owner and
reads only the source index, so it stays quick.
"""

from __future__ import annotations

import ast
import re

import pytest
import source_index
from rails_repo import REPO

pytestmark = pytest.mark.quick

_CLIENT = REPO / "src" / "personalclaw" / "oauth_client.py"

#: What only the OAuth client may write: the PKCE parameters, and the token requests' grant types.
_ITS_OWN = re.compile(
    r"""["'](?:code_verifier|code_challenge_method)["']"""
    r"""|["']grant_type["']\s*:\s*["'](?:authorization_code|refresh_token)["']"""
)


def test_no_other_module_builds_a_sign_in():
    """🔴 Before: ``mcp_oauth`` built them, and an app's sign-in would have needed a copy."""
    found = [
        f"{source_index.rel(path)}: {hit.group(0)}"
        for path in source_index.package_files()
        if path != _CLIENT
        for hit in _ITS_OWN.finditer(source_index.text(path))
    ]
    assert found == [], "build these through personalclaw.oauth_client:\n  " + "\n  ".join(found)


def test_the_client_imports_nothing_of_personalclaws():
    named: list[str] = []
    for node in ast.walk(source_index.tree(_CLIENT)):
        if isinstance(node, ast.Import):
            named += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            named.append("personalclaw" if node.level else node.module or "")
    assert not [n for n in named if n.split(".")[0] == "personalclaw"], named
