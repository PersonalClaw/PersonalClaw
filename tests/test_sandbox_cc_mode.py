"""Tests for sandbox 'cc' mode — routing, dir lists, and profile generation."""

import os
from unittest.mock import patch

import pytest

from personalclaw.sandbox import (
    _AGENT_DENIED_ENV_KEYS,
    _CC_DIRS,
    _CC_EXPOSE_FILES,
    _CC_FILES,
    _STANDARD_DIRS,
    _build_launcher_script,
    _build_seatbelt_profile,
    sandbox_exec_argv,
    wrap_argv,
)


class TestCcDirsList:
    def test_hides_aws(self):
        """CC mode hides .aws dir (only .aws/config selectively exposed)."""
        assert ".aws" in _CC_DIRS

    def test_hides_kube(self):
        assert ".kube" in _CC_DIRS

    def test_allows_ssh_via_flag(self):
        """CC mode doesn't list .ssh in dirs — hiding is via hide_ssh flag."""
        assert ".ssh" not in _CC_DIRS

    def test_hides_gnupg(self):
        assert ".gnupg" in _CC_DIRS

    def test_hides_more_than_standard(self):
        """CC hides .aws and .kube while standard does not."""
        assert ".aws" in _CC_DIRS
        assert ".aws" not in _STANDARD_DIRS
        assert ".kube" in _CC_DIRS
        assert ".kube" not in _STANDARD_DIRS


class TestCcExposeFiles:
    def test_exposes_aws_config(self):
        assert ".aws/config" in _CC_EXPOSE_FILES

    def test_does_not_expose_credentials(self):
        assert ".aws/credentials" not in _CC_EXPOSE_FILES


class TestCcFilesList:
    def test_has_npmrc(self):
        assert ".npmrc" in _CC_FILES

    def test_has_pypirc(self):
        assert ".pypirc" in _CC_FILES

    def test_has_netrc(self):
        assert ".netrc" in _CC_FILES

    def test_has_git_credentials(self):
        assert ".git-credentials" in _CC_FILES


class TestBuildLauncherScriptCcMode:
    def test_cc_mode_uses_cc_dirs(self):
        script = _build_launcher_script("cc")
        for d in _CC_DIRS:
            assert d in script, f"{d} should be in cc launcher script"

    def test_cc_mode_includes_expose_files(self):
        script = _build_launcher_script("cc")
        assert "EXPOSE_FILES" in script
        assert ".aws/config" in script

    def test_cc_mode_includes_sensitive_files(self):
        script = _build_launcher_script("cc")
        assert "SENSITIVE_FILES" in script
        for f in _CC_FILES:
            assert f in script, f"{f} should be in cc launcher script"

    def test_cc_mode_does_not_hide_ssh(self):
        script = _build_launcher_script("cc")
        assert "HIDE_SSH = False" in script

    def test_strict_mode_hides_ssh(self):
        script = _build_launcher_script("strict")
        assert "HIDE_SSH = True" in script

    def test_standard_mode_does_not_hide_ssh(self):
        script = _build_launcher_script("standard")
        assert "HIDE_SSH = False" in script

    def test_standard_mode_uses_standard_dirs(self):
        script = _build_launcher_script("standard")
        for d in _STANDARD_DIRS:
            assert d in script

    def test_standard_mode_no_expose_files(self):
        script = _build_launcher_script("standard")
        assert "EXPOSE_FILES = []" in script


class TestBuildSeatbeltProfileCcMode:
    def test_cc_does_not_deny_aws(self):
        """CC seatbelt does NOT deny .aws — macOS needs full .aws access for
        credential_process and SSO token caches. LLM deny patterns provide
        the security layer instead."""
        profile = _build_seatbelt_profile("cc")
        assert ".aws" not in profile

    def test_cc_denies_kube(self):
        profile = _build_seatbelt_profile("cc")
        assert ".kube" in profile

    def test_cc_denies_sensitive_files(self):
        profile = _build_seatbelt_profile("cc")
        assert ".npmrc" in profile
        assert ".netrc" in profile
        assert ".git-credentials" in profile
        assert ".personalclaw/.env" in profile
        assert "literal" in profile

    def test_cc_reads_ssh_and_changes_none_of_it(self):
        """ssh and git still read the keys and settings in ~/.ssh; no level writes there, since it
        says who may sign in to this computer (`owner_only.sign_in_places`)."""
        lines = [ln for ln in _build_seatbelt_profile("cc").splitlines() if _names_ssh(ln)]
        assert lines and all(_refuses_writes_alone(ln) for ln in lines), lines

    def test_strict_denies_ssh(self):
        profile = _build_seatbelt_profile("strict")
        assert ".ssh" in profile

    def test_standard_reads_ssh_and_changes_none_of_it(self):
        lines = [ln for ln in _build_seatbelt_profile("standard").splitlines() if _names_ssh(ln)]
        assert lines and all(_refuses_writes_alone(ln) for ln in lines), lines


def _names_ssh(line: str) -> bool:
    """Whether a profile's line names ~/.ssh: by its path, or by the pattern that names it in any
    case of its letters."""
    from personalclaw.sandbox_writes import _any_case

    return ".ssh" in line or _any_case(".ssh") in line


def _refuses_writes_alone(line: str) -> bool:
    """Whether a profile's line refuses writes and no other operation: a read stays allowed."""
    from personalclaw.sandbox_writes import WRITE_OPS

    return line.startswith(("(deny file-write* (", f"(deny {WRITE_OPS} ("))


class TestWrapArgvCcMode:
    @pytest.fixture(autouse=True)
    def _resolvable_enforcement_bins(self):
        """These cases FORCE the macOS backend on whatever host runs them, and the wrap now
        refuses to build an argv whose own enforcement binaries it cannot resolve — so on a
        Linux leg (no ``sandbox-exec``) the forced backend would raise. What they measure is
        the generated seatbelt PROFILE, which is platform-independent, so the resolution is
        stubbed to keep them running on every leg rather than narrowed to darwin.
        """
        with patch(
            "personalclaw.sandbox._resolve_enforcement_bin",
            side_effect=lambda name: f"/usr/bin/{name}",
        ):
            yield

    @patch("personalclaw.sandbox.detect_backend", return_value="sandbox-exec")
    def test_cc_mode_routes_to_sandbox(self, _mock_backend):
        wrapped, cleanup = wrap_argv(["echo", "hi"], mode="cc")
        assert len(wrapped) > 2
        assert cleanup is not None
        os.unlink(cleanup)

    def test_off_mode_no_sandbox(self):
        wrapped, cleanup = wrap_argv(["echo", "hi"], mode="off")
        assert wrapped == ["echo", "hi"]
        assert cleanup is None

    @patch("personalclaw.sandbox.detect_backend", return_value="sandbox-exec")
    def test_cc_seatbelt_does_not_deny_aws(self, _mock_backend):
        """CC seatbelt does NOT deny .aws on macOS — full access needed."""
        wrapped, cleanup = wrap_argv(["echo", "hi"], mode="cc")
        assert cleanup is not None
        try:
            content = open(cleanup).read()
            assert ".aws" not in content
        finally:
            os.unlink(cleanup)

    @patch("personalclaw.sandbox.detect_backend", return_value="sandbox-exec")
    def test_cc_seatbelt_profile_reads_ssh_and_changes_none_of_it(self, _mock_backend):
        """The CC profile denies no read of ~/.ssh: only writes there."""
        wrapped, cleanup = wrap_argv(["echo", "hi"], mode="cc")
        assert cleanup is not None
        try:
            content = open(cleanup).read()
            lines = [ln for ln in content.splitlines() if _names_ssh(ln) and "deny" in ln]
            assert lines and all(_refuses_writes_alone(ln) for ln in lines), lines
        finally:
            os.unlink(cleanup)


class TestAgentDeniedEnvKeys:
    """Sandboxed agents (cc/strict) must not see credentials that loader.py
    propagates into os.environ for trusted children. The launcher script and
    sandbox-exec wrapper both scrub these keys."""

    def test_default_set_includes_slack_tokens(self):
        assert "SLACK_BOT_TOKEN" in _AGENT_DENIED_ENV_KEYS
        assert "SLACK_APP_TOKEN" in _AGENT_DENIED_ENV_KEYS
        assert "PERSONALCLAW_OWNER_ID" in _AGENT_DENIED_ENV_KEYS

    def test_cc_launcher_scrubs_agent_creds(self):
        """cc launcher script's ENV_PREFIXES list contains the cred keys."""
        script = _build_launcher_script("cc")
        for key in _AGENT_DENIED_ENV_KEYS:
            assert key in script, f"{key} should appear in cc launcher ENV_PREFIXES"

    def test_strict_launcher_scrubs_agent_creds(self):
        script = _build_launcher_script("strict")
        for key in _AGENT_DENIED_ENV_KEYS:
            assert key in script

    def test_standard_launcher_does_not_scrub_agent_creds(self):
        """Standard mode is for trusted subprocess wrappers (git, aws CLI,
        kubectl). They legitimately need Slack tokens for things like cron
        scripts. Only cc/strict (LLM-controlled agents) scrub them."""
        script = _build_launcher_script("standard")
        # Tokens should NOT appear in the standard launcher's ENV_PREFIXES.
        # We check by looking for the key inside the JSON-encoded list right
        # after "ENV_PREFIXES = " — substring on the whole script would also
        # match comments, so be precise.
        line = next(ln for ln in script.splitlines() if ln.startswith("ENV_PREFIXES = "))
        for key in _AGENT_DENIED_ENV_KEYS:
            assert key not in line, f"{key} should NOT be in standard ENV_PREFIXES"

    # Both cases below call the macOS backend directly, which now REFUSES to build a wrap
    # whose own enforcement binaries it cannot resolve — so on a Linux leg (no `sandbox-exec`)
    # the call raises. What they measure is the `env -u` scrub, which is platform-independent,
    # so the resolution is stubbed to keep them running on every leg. The real resolution is
    # asserted in `test_sandbox_argv.py::TestSandboxExecArgv`.
    @patch(
        "personalclaw.sandbox._resolve_enforcement_bin", side_effect=lambda name: f"/usr/bin/{name}"
    )
    def test_cc_sandbox_exec_scrubs_agent_creds(self, _stub_bins, monkeypatch):
        """sandbox-exec (macOS) cc path emits env -u for cred keys present in env."""
        monkeypatch.setenv("SLACK_BOT_TOKEN", "fake-bot-token-secret")
        monkeypatch.setenv("PERSONALCLAW_OWNER_ID", "U123")
        argv, cleanup = sandbox_exec_argv(["echo", "hi"], sandbox_level="cc")
        try:
            assert "-u" in argv and "SLACK_BOT_TOKEN" in argv
            assert "PERSONALCLAW_OWNER_ID" in argv
        finally:
            if cleanup:
                os.unlink(cleanup)

    @patch(
        "personalclaw.sandbox._resolve_enforcement_bin", side_effect=lambda name: f"/usr/bin/{name}"
    )
    def test_standard_sandbox_exec_does_not_scrub_agent_creds(self, _stub_bins, monkeypatch):
        monkeypatch.setenv("SLACK_BOT_TOKEN", "fake-bot-token-secret")
        argv, cleanup = sandbox_exec_argv(["echo", "hi"], sandbox_level="standard")
        try:
            assert "SLACK_BOT_TOKEN" not in argv
        finally:
            if cleanup:
                os.unlink(cleanup)

    @patch("personalclaw.sandbox.detect_backend", return_value="namespace")
    def test_cc_namespace_launcher_hides_aws_exposes_config(self, _mock_backend):
        wrapped, cleanup = wrap_argv(["echo", "hi"], mode="cc")
        assert cleanup is not None
        try:
            content = open(cleanup).read()
            assert "HIDE_SSH = False" in content
            assert ".aws" in content
            assert "EXPOSE_FILES" in content
            assert ".aws/config" in content
        finally:
            os.unlink(cleanup)
