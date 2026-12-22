"""A scheduled script's launcher checks the proof made under the secret it holds.

The launcher (``schedule_script._LAUNCHER_SRC``) runs inside the sandbox, where it cannot import
PersonalClaw, so it carries its gateway check by hand. It holds the home's internal secret alone
(the config ``run_script_sandboxed`` writes for it), so before each call back it asks the port for
its identity and checks the gateway's ``internal_proof``, made under that secret in
``home_gateway.INTERNAL_PROOF_CONTEXT`` (``dashboard.handlers_system._proof_for``). It never
reads the local secret, and never takes the gateway's ``proof`` (made under the local secret) in
its place. A hand copy drifts without a test: this pins it to the constants it copies.
"""

from __future__ import annotations

import pytest

from personalclaw import home_gateway
from personalclaw import schedule_script as ss
from personalclaw.owner_only import LOCAL_SECRET

pytestmark = pytest.mark.quick


def launcher_pin_failures(source: str) -> list[str]:
    """What is wrong with a launcher *source*'s gateway check, as sentences; ``[]`` when none."""
    failures: list[str] = []
    if f'"{home_gateway.INTERNAL_PROOF_CONTEXT}"' not in source:
        failures.append("it does not make its check in the internal proof's context")
    if 'said.get("internal_proof")' not in source:
        failures.append('it does not read the gateway\'s "internal_proof"')
    if home_gateway.PROOF_CONTEXT + "\\n" in source or f'"{home_gateway.PROOF_CONTEXT}"' in source:
        failures.append("it makes a check in the local proof's context")
    if 'said.get("proof")' in source or "said['proof']" in source or 'said["proof"]' in source:
        failures.append('it reads the gateway\'s "proof", made under the local secret')
    if LOCAL_SECRET in source or "local_secret" in source:
        failures.append("it reads the local secret")
    return failures


# closest: test_the_proof_is_made_over_the_same_context (tests/test_desktop_home_gateway_parity.py); not extended because it pins the desktop app's JS check, which holds the local secret  # noqa: E501
def test_the_launcher_checks_the_internal_proof_and_never_the_local_secret() -> None:
    assert launcher_pin_failures(ss._LAUNCHER_SRC) == []


# closest: test_the_launcher_checks_the_internal_proof_and_never_the_local_secret; not extended because it reads the real source, and a planted red fails on a copy  # noqa: E501
def test_planted_red_the_old_check_fails_the_pin() -> None:
    """A launcher that checks ``proof`` in the local proof's context fails the pin."""
    old = ss._LAUNCHER_SRC.replace(
        f'"{home_gateway.INTERNAL_PROOF_CONTEXT}"', f'"{home_gateway.PROOF_CONTEXT}"'
    ).replace('said.get("internal_proof")', 'said.get("proof")')
    assert old != ss._LAUNCHER_SRC, "the planted copy changed nothing"
    assert launcher_pin_failures(old) == [
        "it does not make its check in the internal proof's context",
        'it does not read the gateway\'s "internal_proof"',
        "it makes a check in the local proof's context",
        'it reads the gateway\'s "proof", made under the local secret',
    ]


# closest: test_planted_red_the_old_check_fails_the_pin; not extended because its copy plants a proof check, and this one a read of the local secret  # noqa: E501
def test_planted_red_a_launcher_that_reads_the_local_secret_fails_the_pin() -> None:
    reads = ss._LAUNCHER_SRC.replace(
        '_SECRET = _CFG.get("secret", "")',
        '_SECRET = open(os.path.join(_CFG["home"], "%s")).read()' % LOCAL_SECRET,
    )
    assert reads != ss._LAUNCHER_SRC, "the planted copy changed nothing"
    assert launcher_pin_failures(reads) == ["it reads the local secret"]


# closest: test_a_call_back_with_no_credential_is_refused_unsent (tests/test_schedule_script.py); not extended because it runs a script, and this reads what the gateway hands the launcher  # noqa: E501
def test_the_launcher_is_handed_the_internal_secret_alone() -> None:
    """The gateway side writes the launcher's config from ``mcp_core._internal_secret`` and from
    nothing that names the local secret."""
    import inspect

    writer = inspect.getsource(ss.run_script_sandboxed)
    assert "_internal_secret()" in writer
    assert LOCAL_SECRET not in writer and "local_secret" not in writer
