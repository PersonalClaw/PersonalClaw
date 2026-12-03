"""Tests for personalclaw.sel — Security Event Log."""

import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from personalclaw.sel import SecurityEvent, SecurityEventLog, _infer_source, sel

pytestmark = pytest.mark.quick


@pytest.fixture(autouse=True)
def reset_singleton():
    """Reset the SEL singleton between tests."""
    SecurityEventLog._instance = None
    SecurityEventLog._initialized = False
    yield
    SecurityEventLog._instance = None
    SecurityEventLog._initialized = False


@pytest.fixture
def sel_dir(tmp_path):
    """Provide a temp directory for SEL storage."""
    return tmp_path


@pytest.fixture
def log(sel_dir):
    """Create a fresh SEL instance in a temp dir."""
    return SecurityEventLog(base_dir=sel_dir)


def _make_event(**overrides) -> SecurityEvent:
    """Build a SecurityEvent with sensible defaults for edge-case tests."""
    base = {
        "event_id": "extras-evt-0001",
        "timestamp": "2026-05-13T00:00:00+00:00",
        "event_type": "tool_invocation",
        "caller_identity": "dashboard:abc",
        "agent": "personalclaw",
        "source": "dashboard",
        "operation": "execute_bash",
    }
    base.update(overrides)
    return SecurityEvent(**base)


class TestHmacKeyManagement:
    def test_creates_key_file_on_first_init(self, sel_dir):
        SecurityEventLog(base_dir=sel_dir)
        key_path = sel_dir / "sel_hmac.key"
        assert key_path.exists()
        assert len(key_path.read_bytes()) == 32

    def test_key_file_permissions(self, sel_dir):
        SecurityEventLog(base_dir=sel_dir)
        key_path = sel_dir / "sel_hmac.key"
        mode = oct(key_path.stat().st_mode & 0o777)
        assert mode == "0o600"

    def test_the_key_is_never_on_disk_wider_than_0600(self, sel_dir, monkeypatch):
        """Created 0600 and renamed into place — not created at the umask mode, then narrowed.

        The final mode was always 0600, so the test above could not see the defect: the key was
        written by ``write_bytes`` (0644 under umask 022) and only then ``chmod``-ed, leaving it
        readable by any account for the gap between the two calls. Every call that can observe
        the key path is watched, so the gap is visible as a mode, not inferred from the result.
        """
        import os

        key_path = sel_dir / "sel_hmac.key"
        seen: list[str] = []
        real_chmod, real_replace = os.chmod, os.replace

        def spy_chmod(path, mode, *args, **kwargs):
            if Path(path) == key_path and key_path.exists():
                seen.append(f"chmod found it on disk at {oct(key_path.stat().st_mode & 0o777)}")
            return real_chmod(path, mode, *args, **kwargs)

        real_link = os.link

        def spy_replace(src, dst, *args, **kwargs):
            if Path(dst) == key_path:
                seen.append(f"renamed into place at {oct(Path(src).stat().st_mode & 0o777)}")
            return real_replace(src, dst, *args, **kwargs)

        def spy_link(src, dst, *args, **kwargs):
            if Path(dst) == key_path:
                seen.append(f"linked into place at {oct(Path(src).stat().st_mode & 0o777)}")
            return real_link(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "chmod", spy_chmod)
        monkeypatch.setattr(os, "replace", spy_replace)
        monkeypatch.setattr(os, "link", spy_link)
        previous_umask = os.umask(0o022)
        try:
            SecurityEventLog(base_dir=sel_dir)
        finally:
            os.umask(previous_umask)

        # Linked, never renamed: a rename would replace a key another process made first.
        assert seen == ["linked into place at 0o600"]
        assert len(key_path.read_bytes()) == 32
        assert sorted(p.name for p in sel_dir.iterdir()) == ["sel_hmac.key"], "a temp file stayed"

    def test_a_process_that_cannot_read_the_key_never_makes_one(self, sel_dir, monkeypatch):
        """🔴 Red on main: a key that read as empty (the Linux sandbox binds an empty file over the
        key for an agent-started process) was taken as the key, and every row signed with it
        failed the gateway's check; and a key another process made between the check and the
        write was renamed over, so every row it had signed failed too. Now a key that cannot be
        read, or is empty, fails closed and nothing is made in its place, and a new key is linked
        into place, so one already there is the key."""
        import os

        from personalclaw import sel as sel_module

        key_path = sel_dir / "sel_hmac.key"
        key_path.write_bytes(b"")
        with pytest.raises(OSError, match="is empty, so no row is signed here"):
            SecurityEventLog(base_dir=sel_dir)
        assert key_path.read_bytes() == b""

        SecurityEventLog._instance = None
        key_path.write_bytes(b"k" * 32)
        real_read = Path.read_bytes

        def not_permitted(path: Path) -> bytes:
            if path == key_path:
                raise PermissionError(1, "Operation not permitted", str(path))
            return real_read(path)

        monkeypatch.setattr(Path, "read_bytes", not_permitted)
        with pytest.raises(OSError, match="cannot be read .*no other key is made"):
            SecurityEventLog(base_dir=sel_dir)
        monkeypatch.setattr(Path, "read_bytes", real_read)
        assert key_path.read_bytes() == b"k" * 32
        assert sorted(p.name for p in sel_dir.iterdir()) == ["sel_hmac.key"]

        SecurityEventLog._instance = None
        key_path.unlink()
        theirs = b"t" * 32
        real_urandom = os.urandom

        def another_process_makes_one_first(n: int) -> bytes:
            key_path.write_bytes(theirs)
            return real_urandom(n)

        monkeypatch.setattr(sel_module.os, "urandom", another_process_makes_one_first)
        log = SecurityEventLog(base_dir=sel_dir)

        assert key_path.read_bytes() == theirs and log._hmac_key == theirs
        assert sorted(p.name for p in sel_dir.iterdir()) == ["sel_hmac.key"]

    def test_reuses_existing_key(self, sel_dir):
        log1 = SecurityEventLog(base_dir=sel_dir)
        key1 = log1._hmac_key
        SecurityEventLog._instance = None
        log2 = SecurityEventLog(base_dir=sel_dir)
        assert log2._hmac_key == key1


class TestEventLogging:
    def test_log_creates_file(self, log, sel_dir):
        event = SecurityEvent(
            event_id="abc123",
            timestamp="2026-01-01T00:00:00+00:00",
            event_type="tool_invocation",
            caller_identity="dashboard:slot0",
            agent="personalclaw",
            source="dashboard",
            operation="execute_bash",
        )
        log.log(event)
        sel_file = sel_dir / "security_events.jsonl"
        assert sel_file.exists()
        lines = sel_file.read_text().strip().splitlines()
        assert len(lines) == 1

    def test_log_writes_valid_json(self, log, sel_dir):
        event = SecurityEvent(
            event_id="test1",
            timestamp="2026-01-01T00:00:00+00:00",
            event_type="tool_invocation",
            caller_identity="cli_chat",
            agent="personalclaw",
            source="cli",
            operation="fs_write",
        )
        log.log(event)
        sel_file = sel_dir / "security_events.jsonl"
        data = json.loads(sel_file.read_text().strip())
        assert data["event_id"] == "test1"
        assert data["operation"] == "fs_write"
        assert data["entry_hash"] != ""
        assert data["prev_hash"] == ""

    def test_log_chains_hashes(self, log, sel_dir):
        for i in range(3):
            log.log(
                SecurityEvent(
                    event_id=f"evt{i}",
                    timestamp="2026-01-01T00:00:00+00:00",
                    event_type="tool_invocation",
                    caller_identity="dashboard:slot0",
                    agent="personalclaw",
                    source="dashboard",
                    operation=f"op{i}",
                )
            )
        sel_file = sel_dir / "security_events.jsonl"
        lines = sel_file.read_text().strip().splitlines()
        entries = [json.loads(line) for line in lines]
        assert entries[0]["prev_hash"] == ""
        assert entries[1]["prev_hash"] == entries[0]["entry_hash"]
        assert entries[2]["prev_hash"] == entries[1]["entry_hash"]

    def test_log_tool_invocation_convenience(self, log, sel_dir):
        log.log_tool_invocation(
            session_key="dashboard:slot1",
            tool_name="execute_bash",
            tool_kind="shell",
            outcome="approved",
            resources="ls -la",
        )
        sel_file = sel_dir / "security_events.jsonl"
        data = json.loads(sel_file.read_text().strip())
        assert data["event_type"] == "tool_invocation"
        assert data["operation"] == "execute_bash"
        assert data["outcome"] == "approved"
        assert data["source"] == "dashboard"

    def test_log_api_access_convenience(self, log, sel_dir):
        log.log_api_access(
            caller="token:abc",
            operation="GET /api/sessions",
            outcome="allowed",
        )
        sel_file = sel_dir / "security_events.jsonl"
        data = json.loads(sel_file.read_text().strip())
        assert data["event_type"] == "api_access"
        assert data["source"] == "dashboard"

    def test_resources_truncated(self, log, sel_dir):
        long_resource = "x" * 1000
        log.log_tool_invocation(
            session_key="cli_chat",
            tool_name="test",
            outcome="completed",
            resources=long_resource,
        )
        sel_file = sel_dir / "security_events.jsonl"
        data = json.loads(sel_file.read_text().strip())
        assert len(data["resources"]) == 500
        # The cut is stated, never silent: what is kept, then how much was left out.
        assert data["resources"] == "x" * 473 + "…[cut: 527 more characters]"


class TestVerifyIntegrity:
    def test_empty_log(self, log):
        total, valid = log.verify_integrity()
        assert total == 0
        assert valid == 0

    def test_valid_chain(self, log):
        for i in range(5):
            log.log(
                SecurityEvent(
                    event_id=f"evt{i}",
                    timestamp="2026-01-01T00:00:00+00:00",
                    event_type="tool_invocation",
                    caller_identity="dashboard:slot0",
                    agent="personalclaw",
                    source="dashboard",
                    operation=f"op{i}",
                )
            )
        total, valid = log.verify_integrity()
        assert total == 5
        assert valid == 5

    def test_detects_tampered_entry(self, log, sel_dir):
        log.log(
            SecurityEvent(
                event_id="evt0",
                timestamp="2026-01-01T00:00:00+00:00",
                event_type="tool_invocation",
                caller_identity="dashboard:slot0",
                agent="personalclaw",
                source="dashboard",
                operation="op0",
            )
        )
        log.log(
            SecurityEvent(
                event_id="evt1",
                timestamp="2026-01-01T00:00:00+00:00",
                event_type="tool_invocation",
                caller_identity="dashboard:slot0",
                agent="personalclaw",
                source="dashboard",
                operation="op1",
            )
        )
        # Tamper with first entry
        sel_file = sel_dir / "security_events.jsonl"
        lines = sel_file.read_text().strip().splitlines()
        entry = json.loads(lines[0])
        entry["operation"] = "TAMPERED"
        lines[0] = json.dumps(entry)
        sel_file.write_text("\n".join(lines) + "\n")

        total, valid = log.verify_integrity()
        assert total == 2
        # Entry 0's self-hash is still valid; entry 1's chain breaks because prev_hash mismatches
        assert valid < 2


class TestRecent:
    def test_returns_most_recent(self, log):
        for i in range(10):
            log.log(
                SecurityEvent(
                    event_id=f"evt{i}",
                    timestamp=f"2026-01-01T00:0{i}:00+00:00",
                    event_type="tool_invocation",
                    caller_identity="dashboard:slot0",
                    agent="personalclaw",
                    source="dashboard",
                    operation=f"op{i}",
                )
            )
        results = log.recent(limit=3)
        assert len(results) == 3
        assert results[0]["event_id"] == "evt9"
        assert results[2]["event_id"] == "evt7"

    def test_empty_log_returns_empty(self, log):
        assert log.recent() == []


class TestPrune:
    def test_removes_old_entries(self, log, sel_dir):
        # Write an entry with an old timestamp
        log.log(
            SecurityEvent(
                event_id="old",
                timestamp="2020-01-01T00:00:00+00:00",
                event_type="tool_invocation",
                caller_identity="dashboard:slot0",
                agent="personalclaw",
                source="dashboard",
                operation="old_op",
            )
        )
        log.log(
            SecurityEvent(
                event_id="new",
                timestamp="2099-01-01T00:00:00+00:00",
                event_type="tool_invocation",
                caller_identity="dashboard:slot0",
                agent="personalclaw",
                source="dashboard",
                operation="new_op",
            )
        )
        removed = log.prune(keep_days=365)
        assert removed == 1
        sel_file = sel_dir / "security_events.jsonl"
        remaining = sel_file.read_text().strip().splitlines()
        assert len(remaining) == 1
        assert "new_op" in remaining[0]

    def test_prune_empty_log(self, log):
        assert log.prune() == 0

    def test_prune_is_age_only_and_keeps_every_recent_row(self, log, sel_dir):
        """Size is the rotation's bound now. The entry cap this replaced DELETED the oldest recent
        rows to keep the file small, so a busy week erased audit history well inside retention."""
        for i in range(10):
            log.log(
                SecurityEvent(
                    event_id=f"e{i}",
                    timestamp="2099-01-01T00:00:00+00:00",
                    event_type="tool_invocation",
                    caller_identity="dashboard:slot0",
                    agent="personalclaw",
                    source="dashboard",
                    operation=f"op{i}",
                )
            )
        assert log.prune(keep_days=365) == 0
        remaining = (sel_dir / "security_events.jsonl").read_text().strip().splitlines()
        assert len(remaining) == 10


class TestForwardCallback:
    def test_callback_called_on_log(self, log):
        received = []
        log.set_forward_callback(lambda evt: received.append(evt))
        log.log(
            SecurityEvent(
                event_id="cb1",
                timestamp="2026-01-01T00:00:00+00:00",
                event_type="tool_invocation",
                caller_identity="dashboard:slot0",
                agent="personalclaw",
                source="dashboard",
                operation="test_op",
            )
        )
        assert len(received) == 1
        assert received[0]["event_id"] == "cb1"

    def test_callback_failure_does_not_break_logging(self, log, sel_dir):
        def bad_callback(evt):
            raise RuntimeError("callback exploded")

        log.set_forward_callback(bad_callback)
        log.log(
            SecurityEvent(
                event_id="cb2",
                timestamp="2026-01-01T00:00:00+00:00",
                event_type="tool_invocation",
                caller_identity="dashboard:slot0",
                agent="personalclaw",
                source="dashboard",
                operation="test_op",
            )
        )
        # Event should still be written despite callback failure
        sel_file = sel_dir / "security_events.jsonl"
        assert sel_file.exists()
        assert "cb2" in sel_file.read_text()


class TestThreadSafety:
    def test_concurrent_writes(self, log, sel_dir):
        """Multiple threads writing simultaneously should not corrupt the log."""

        def write_events(start_id, count):
            for i in range(count):
                log.log(
                    SecurityEvent(
                        event_id=f"t{start_id}_{i}",
                        timestamp="2026-01-01T00:00:00+00:00",
                        event_type="tool_invocation",
                        caller_identity="dashboard:slot0",
                        agent="personalclaw",
                        source="dashboard",
                        operation=f"op{start_id}_{i}",
                    )
                )

        threads = [threading.Thread(target=write_events, args=(t, 10)) for t in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        sel_file = sel_dir / "security_events.jsonl"
        lines = sel_file.read_text().strip().splitlines()
        assert len(lines) == 40
        # All lines should be valid JSON
        for line in lines:
            json.loads(line)


class TestInferSource:
    @pytest.mark.parametrize(
        "key,expected",
        [
            ("dashboard:slot0", "dashboard"),
            ("dashboard:slot5", "dashboard"),
            ("cron:job123", "cron"),
            ("subagent:abc", "subagent"),
            ("C0EXAMPLE04:thread123", "channel"),
            ("random_key", "channel"),
        ],
    )
    def test_infer_source(self, key, expected):
        assert _infer_source(key) == expected


class TestSingleton:
    def test_returns_same_instance(self, sel_dir):
        log1 = SecurityEventLog(base_dir=sel_dir)
        log2 = SecurityEventLog(base_dir=sel_dir)
        assert log1 is log2

    def test_sel_accessor(self, sel_dir):
        """The module-level sel() function returns the singleton."""
        with patch("personalclaw.config.loader.config_dir", return_value=sel_dir):
            instance = sel()
            assert isinstance(instance, SecurityEventLog)


class TestReadLastHash:
    def test_reads_hash_from_existing_file(self, log, sel_dir):
        log.log(
            SecurityEvent(
                event_id="first",
                timestamp="2026-01-01T00:00:00+00:00",
                event_type="tool_invocation",
                caller_identity="dashboard:slot0",
                agent="personalclaw",
                source="dashboard",
                operation="op1",
            )
        )
        expected_hash = log._last_hash
        # Reset and re-read
        SecurityEventLog._instance = None
        log2 = SecurityEventLog(base_dir=sel_dir)
        assert log2._last_hash == expected_hash


# ─────────────────────────────────────────────────────────────────────────
# Edge-case tests — paths the baseline coverage push doesn't exercise:
# HMAC-tamper vs chain-break detection, the 4 KB-boundary backward scan
# in ``_read_last_hash``, redaction of forwarded callback payloads, and
# robustness paths around malformed/blank lines in the on-disk JSONL.
# ─────────────────────────────────────────────────────────────────────────


class TestSecurityEventDataclass:
    def test_default_optional_fields(self) -> None:
        evt = _make_event()
        assert evt.tool_kind == ""
        assert evt.outcome == ""
        assert evt.resources == ""
        assert evt.downstream_service == ""
        assert evt.request_id == ""
        assert evt.error == ""
        assert evt.prev_hash == ""
        assert evt.entry_hash == ""
        assert evt.metadata == {}
        assert evt.caller_scope == ""  # Unset until a caller_scope is bound

    def test_metadata_default_factory_is_per_instance(self) -> None:
        # Catch the classic mutable-default-arg bug if someone "fixes" the
        # dataclass to use a literal {} default.
        a = _make_event()
        b = _make_event()
        a.metadata["x"] = 1
        assert b.metadata == {}


class TestHmacKeyManagementExtras:
    def test_chmod_failure_is_swallowed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Read-only filesystems raise OSError on chmod — must not crash init.
        def _boom(*a, **kw):
            raise OSError("chmod denied")

        monkeypatch.setattr("personalclaw.sel.os.chmod", _boom)
        log = SecurityEventLog(base_dir=tmp_path)
        assert (tmp_path / "sel_hmac.key").exists()
        assert log._hmac_key

    def test_singleton_init_is_idempotent(self, tmp_path: Path) -> None:
        a = SecurityEventLog(base_dir=tmp_path)
        # Second call must reuse the original instance and ignore base_dir.
        other = tmp_path / "other"
        b = SecurityEventLog(base_dir=other)
        assert a is b
        assert a._dir == tmp_path
        assert not other.exists()


class TestLogHashAndCallbackExtras:
    def test_compute_hash_is_deterministic(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        evt = _make_event()
        h1 = log._compute_hash(evt)
        h2 = log._compute_hash(evt)
        assert h1 == h2
        assert len(h1) == 64  # sha256 hex

    def test_compute_hash_excludes_entry_hash_field(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        evt = _make_event()
        h_before = log._compute_hash(evt)
        evt.entry_hash = "anything"
        # Hash MUST be stable when only the (excluded) entry_hash field changes.
        assert log._compute_hash(evt) == h_before

    def test_log_invokes_forward_callback_with_redacted_payload(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        captured: list[dict] = []
        log.set_forward_callback(captured.append)
        # Embed an AWS access key in resources — must be redacted before
        # forwarding to avoid credential exfiltration via the audit pipeline.
        log.log(_make_event(resources="key=AKIAIOSFODNN7EXAMPLE"))
        assert len(captured) == 1
        forwarded = captured[0]
        assert "AKIAIOSFODNN7EXAMPLE" not in forwarded["resources"]
        assert "REDACTED" in forwarded["resources"]

    def test_set_forward_callback_unregister(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        captured: list[dict] = []
        log.set_forward_callback(captured.append)
        log.log(_make_event(event_id="e1"))
        log.set_forward_callback(None)
        log.log(_make_event(event_id="e2"))
        assert len(captured) == 1
        assert captured[0]["event_id"] == "e1"


class TestVerifyIntegrityExtras:
    def test_detects_chain_break(self, tmp_path: Path) -> None:
        # An edit to `prev_hash` is caught because `prev_hash` is inside the entry's own HMAC:
        # it is an entry edited in place. The links between entries are never followed (below).
        log = SecurityEventLog(base_dir=tmp_path)
        log.log(_make_event(event_id="e0"))
        log.log(_make_event(event_id="e1"))
        path = tmp_path / "security_events.jsonl"
        lines = path.read_text().splitlines()
        d1 = json.loads(lines[1])
        d1["prev_hash"] = "deadbeef" * 8
        lines[1] = json.dumps(d1)
        path.write_text("\n".join(lines) + "\n")
        total, valid = log.verify_integrity()
        assert total == 2
        assert valid == 1  # entry 1 fails its own HMAC

    def test_a_deleted_entry_is_not_reported(self, tmp_path: Path) -> None:
        # What the security documents say: the check allows breaks in the `prev_hash` chain,
        # since the gateway, channel and MCP processes append to one log without coordinating,
        # so an entry removed from the file leaves every remaining entry valid. Pinned so a
        # check that starts to follow the links has to change the documents with it
        # (`tests/rails/test_sel_docs_say_what_the_check_catches_tree.py`).
        log = SecurityEventLog(base_dir=tmp_path)
        for i in range(3):
            log.log(_make_event(event_id=f"e{i}"))
        path = tmp_path / "security_events.jsonl"
        lines = path.read_text().splitlines()
        assert json.loads(lines[2])["prev_hash"] == json.loads(lines[1])["entry_hash"]
        path.write_text("\n".join([lines[0], lines[2]]) + "\n")
        assert log.verify_integrity() == (2, 2)
        assert log.verify_integrity(max_entries=None) == (2, 2)

    def test_skips_blank_lines(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log(_make_event())
        path = tmp_path / "security_events.jsonl"
        path.write_text(path.read_text() + "\n\n   \n")
        total, valid = log.verify_integrity()
        assert total == 1 and valid == 1

    def test_handles_malformed_json(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log(_make_event())
        path = tmp_path / "security_events.jsonl"
        path.write_text(path.read_text() + "not-json-at-all\n")
        total, valid = log.verify_integrity()
        # Malformed line counts toward total, doesn't count as valid.
        assert total == 2
        assert valid == 1


class TestLogToolInvocationExtras:
    def test_explicit_source_overrides_inferred(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log_tool_invocation(
            session_key="dashboard:abc",  # would infer "dashboard"
            source="cli",  # explicit override
            tool_name="t",
            outcome="approved",
        )
        assert log.recent()[0]["source"] == "cli"

    def test_request_id_coerced_to_string(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log_tool_invocation(
            session_key="cli_chat",
            tool_name="t",
            outcome="approved",
            request_id=42,  # int — must be coerced
        )
        assert log.recent()[0]["request_id"] == "42"

    def test_metadata_is_persisted(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log_tool_invocation(
            session_key="cli_chat",
            tool_name="t",
            outcome="approved",
            metadata={"k": "v"},
        )
        assert log.recent()[0]["metadata"] == {"k": "v"}


class TestLogApiAccessExtras:
    def test_truncates_long_resources_and_error(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log_api_access(
            caller="alice",
            operation="op",
            outcome="failed",
            resources="r" * 800,
            error="e" * 800,
        )
        e = log.recent()[0]
        assert len(e["resources"]) == 500  # _MAX_ARG_LEN
        assert len(e["error"]) == 500

    def test_metadata_reason_persisted_without_touching_error(self, tmp_path: Path) -> None:
        """#2948: an allow reason on a successful outcome belongs in ``metadata``,
        not ``error`` — ``error`` must stay empty so a reader never mistakes a
        granted/ok row for a failure."""
        log = SecurityEventLog(base_dir=tmp_path)
        log.log_api_access(
            caller="local-net:127.0.0.1",
            operation="dashboard.token_auth",
            outcome="ok",
            metadata={"reason": "local-network bypass"},
        )
        e = log.recent()[0]
        assert e["error"] == ""
        assert e["metadata"] == {"reason": "local-network bypass"}

    def test_metadata_defaults_to_empty_dict(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log_api_access(caller="alice", operation="op", outcome="ok")
        assert log.recent()[0]["metadata"] == {}


class TestRecentExtras:
    def test_respects_limit(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        for i in range(10):
            log.log(_make_event(event_id=f"e{i}"))
        events = log.recent(limit=3)
        assert len(events) == 3
        assert [e["event_id"] for e in events] == ["e9", "e8", "e7"]

    def test_skips_malformed_lines(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log(_make_event(event_id="good"))
        path = tmp_path / "security_events.jsonl"
        path.write_text(path.read_text() + "garbage-line\n")
        events = log.recent()
        assert len(events) == 1
        assert events[0]["event_id"] == "good"

    def test_recent_skips_blank_lines(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        log.log(_make_event())
        path = tmp_path / "security_events.jsonl"
        path.write_text(path.read_text() + "\n   \n")
        assert len(log.recent()) == 1


class TestPruneExtras:
    def test_recomputes_last_hash_after_prune(self, tmp_path: Path) -> None:
        # When prune removes the chain tail, _last_hash must move back so
        # subsequent log() calls link to the surviving tail, not a phantom.
        log = SecurityEventLog(base_dir=tmp_path)
        log.log(_make_event(event_id="old", timestamp="2020-01-01T00:00:00+00:00"))
        from datetime import datetime, timezone

        now = datetime.now(tz=timezone.utc).isoformat()
        log.log(_make_event(event_id="fresh", timestamp=now))
        log.prune()
        log.log(_make_event(event_id="newer", timestamp=now))
        events = log.recent()
        assert events[0]["event_id"] == "newer"
        assert events[0]["prev_hash"] == events[1]["entry_hash"]

    def test_prune_removes_malformed_lines(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        from datetime import datetime, timezone

        now = datetime.now(tz=timezone.utc).isoformat()
        log.log(_make_event(timestamp=now))
        path = tmp_path / "security_events.jsonl"
        path.write_text(path.read_text() + "not-json\n")
        # Malformed line is removable (not a structured retainable entry).
        assert log.prune() == 1

    def test_prune_keeps_when_nothing_old(self, tmp_path: Path) -> None:
        log = SecurityEventLog(base_dir=tmp_path)
        from datetime import datetime, timezone

        now = datetime.now(tz=timezone.utc).isoformat()
        log.log(_make_event(timestamp=now))
        assert log.prune() == 0
        assert len(log.recent()) == 1


class TestReadLastHashExtras:
    def test_scans_back_across_4kb_boundary(self, tmp_path: Path) -> None:
        # Force the backward-scan loop to iterate past one 4 KB chunk so the
        # buf-prepend path is exercised.
        log = SecurityEventLog(base_dir=tmp_path)
        big_resources = "x" * 200  # ~250 B per JSONL line
        for i in range(60):  # ~15 KB total — well past 4 KB chunk
            log.log(_make_event(event_id=f"e{i:02d}", resources=big_resources))
        expected_tail = log._last_hash

        SecurityEventLog._instance = None
        SecurityEventLog._initialized = False
        log2 = SecurityEventLog(base_dir=tmp_path)
        assert log2._last_hash == expected_tail

    def test_corrupt_file_falls_back_to_empty(self, tmp_path: Path) -> None:
        SecurityEventLog._instance = None
        SecurityEventLog._initialized = False
        tmp_path.mkdir(parents=True, exist_ok=True)
        # Single un-parseable line — _read_last_hash must swallow the
        # JSONDecodeError and return "" so init can succeed.
        (tmp_path / "security_events.jsonl").write_text("not json\n")
        log = SecurityEventLog(base_dir=tmp_path)
        assert log._last_hash == ""


class TestCallerScopeAttribution:
    """A SEL row carries the SUBSYSTEM (``caller_scope``) whose pass was
    running when it was written, read from ``guardrails.audit``'s one shared caller seam.

    This is what lets an audit distinguish a ladder step that RAN (and declined) from one
    that NEVER FIRED. Before ``caller_scope``, the two were the same observation from the log: two
    calls from the same session were byte-for-byte identical in every caller-attribution
    field, because the only such field was the session-key ``caller_identity``.
    """

    #: Fields that are always unique/volatile per write, so they can never be the thing
    #: that tells two rows apart. What REMAINS after removing them is the row's real
    #: caller-attribution surface — identical for the two paths on origin/main.
    _VOLATILE = {"event_id", "timestamp", "prev_hash", "entry_hash"}

    def _attribution(self, row: dict) -> dict:
        return {k: v for k, v in row.items() if k not in self._VOLATILE}

    def _log_identical_call(self, log, *, ladder_ran: bool) -> None:
        """Log ONE call that is identical in every older field; the only difference is
        whether a ladder subsystem scope was active (``ladder_ran``) or not."""
        import contextlib

        from personalclaw.guardrails.audit import caller_scope

        # "skill_ladder" is a real member of the closed CALLERS vocabulary, so this drives
        # the true seam (set_current_caller would reject a made-up value).
        ctx = caller_scope("skill_ladder") if ladder_ran else contextlib.nullcontext()
        with ctx:
            log.log_tool_invocation(
                session_key="dashboard:slot0",
                tool_name="one_shot_completion",
                tool_kind="model_call",
                outcome="completed",
            )

    def test_ran_and_declined_is_distinguishable_from_never_fired(self, tmp_path):
        log = SecurityEventLog(base_dir=tmp_path)
        self._log_identical_call(log, ladder_ran=True)  # a ladder step RAN (then declined)
        self._log_identical_call(log, ladder_ran=False)  # a ladder step NEVER FIRED
        rows = log.recent(limit=2)
        assert len(rows) == 2
        a, b = rows

        # Vacuity floor: the two rows ARE the same call in every field the older schema
        # captured — same session (⇒ caller_identity + inferred source), same op/kind/outcome.
        # Any distinguishability must therefore come from the new per-call caller surface,
        # not an incidentally different input.
        for shared in (
            "caller_identity",
            "source",
            "event_type",
            "operation",
            "tool_kind",
            "outcome",
        ):
            assert a[shared] == b[shared], shared
        assert a["caller_identity"] == "dashboard:slot0"

        # THE CLAIM. With everything else equal, the two rows are still distinguishable.
        # On origin/main the two projections are identical (==) and this FAILS; with
        # ``caller_scope`` the surfaced caller differs and it PASSES.
        assert self._attribution(a) != self._attribution(b)

        # Concretely, the discriminator is the bound subsystem: exactly one row carries it.
        # ``.get`` (not ``[]``) so this line gives a clean AssertionError on origin/main
        # rather than a KeyError — the failure above is the one that matters.
        assert sorted(r.get("caller_scope", "\x00missing") for r in rows) == ["", "skill_ladder"]

    def test_explicit_caller_scope_on_event_is_not_overwritten(self, tmp_path):
        # An explicit value wins over the ambient scope: only an UNSET field is filled.
        from personalclaw.guardrails.audit import caller_scope

        log = SecurityEventLog(base_dir=tmp_path)
        with caller_scope("skill_ladder"):
            log.log(_make_event(event_id="explicit", caller_scope="inbox_triage"))
        assert log.recent()[0]["caller_scope"] == "inbox_triage"

    def test_caller_scope_is_covered_by_the_hmac(self, tmp_path):
        # The stamped attribution is tamper-evident: it is hashed like any other field, so a
        # forged caller_scope on disk fails verification.
        from personalclaw.guardrails.audit import caller_scope

        log = SecurityEventLog(base_dir=tmp_path)
        with caller_scope("skill_ladder"):
            log.log(_make_event(event_id="chk"))
        assert log.verify_integrity() == (1, 1)
        path = tmp_path / "security_events.jsonl"
        row = json.loads(path.read_text().strip())
        assert row["caller_scope"] == "skill_ladder"
        row["caller_scope"] = "inbox_triage"  # forge the attribution
        path.write_text(json.dumps(row) + "\n")
        total, valid = log.verify_integrity()
        assert (total, valid) == (1, 0)


class TestRotate:
    """rotate() ARCHIVES the log and starts a fresh chain — it does NOT rotate the HMAC key.

    This pins the operational truth behind the dashboard relabel (issue 534): the "Rotate"
    control archives the live log to a timestamped file in the declared archive directory and
    resets the chain, while the create-only signing key is left byte-for-byte untouched.
    """

    def test_archive_preserves_key_and_starts_clean_chain(self, log, sel_dir):
        # Seed a real chain before rotating.
        for i in range(3):
            log.log(_make_event(event_id=f"pre{i}"))
        key_path = sel_dir / "sel_hmac.key"
        key_before = key_path.read_bytes()

        result = log.rotate(archive=True)

        # The HMAC signing key is create-only — rotate() MUST NOT rewrite it.
        assert key_path.read_bytes() == key_before

        # The old chain is archived into `sel_archive/` — the directory the durability inventory
        # declares, so a snapshot carries it — not left beside the log where nothing claimed it.
        assert result["rotated"] is True
        assert result["entries_before"] == 3
        assert result["entries_after"] == 0
        archive = Path(result["archive_path"])
        assert archive.exists()
        assert archive.parent == sel_dir / "sel_archive"
        assert archive.name.startswith("security_events.")
        assert archive.name.endswith(".jsonl")
        assert len([ln for ln in archive.read_text().splitlines() if ln.strip()]) == 3

        # The live log restarts empty and verifies clean; a new event chains from a fresh root.
        assert not (sel_dir / "security_events.jsonl").exists()
        assert log.verify_integrity() == (0, 0)
        log.log(_make_event(event_id="post"))
        total, valid = log.verify_integrity()
        assert (total, valid) == (1, 1)
        assert log.recent()[0]["prev_hash"] == ""

    def test_no_archive_still_leaves_key_untouched(self, log, sel_dir):
        log.log(_make_event(event_id="pre"))
        key_before = (sel_dir / "sel_hmac.key").read_bytes()

        result = log.rotate(archive=False)

        assert result["rotated"] is True
        assert result["archive_path"] == ""
        assert not (sel_dir / "security_events.jsonl").exists()
        # Even a non-archiving reset leaves the signing key byte-for-byte unchanged.
        assert (sel_dir / "sel_hmac.key").read_bytes() == key_before
        assert log.verify_integrity() == (0, 0)
