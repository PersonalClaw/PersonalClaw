"""Unit tests for the unified LLM pool."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from personalclaw.knowledge.llm_pool import AcpWorker, LLMPool, Worker

pytestmark = pytest.mark.quick


# ---------------------------------------------------------------------------
# Fixtures — mock workers that don't spawn real processes
# ---------------------------------------------------------------------------


class FakeWorker(Worker):
    """In-memory worker for testing pool mechanics."""

    def __init__(self, responses: list[str] | None = None):
        self._responses = list(responses or ["ok"])
        self._call_count = 0
        self._alive = True
        self._started = False

    async def start(self) -> None:
        self._started = True

    async def send_message(self, prompt: str, timeout: float = 60.0) -> str:
        if not self._alive:
            raise RuntimeError("worker is dead")
        idx = min(self._call_count, len(self._responses) - 1)
        self._call_count += 1
        return self._responses[idx]

    async def shutdown(self) -> None:
        self._alive = False

    def is_alive(self) -> bool:
        return self._alive


class DeadOnSecondCallWorker(Worker):
    """Dies after first send_message call."""

    def __init__(self) -> None:
        self._alive = True
        self._called = False

    async def start(self) -> None:
        self._alive = True

    async def send_message(self, prompt: str, timeout: float = 60.0) -> str:
        if self._called:
            self._alive = False
            raise RuntimeError("process died")
        self._called = True
        return "first_response"

    async def shutdown(self) -> None:
        self._alive = False

    def is_alive(self) -> bool:
        return self._alive


def _make_pool_with_fake_workers(pool_size: int = 3, responses: list[str] | None = None) -> LLMPool:
    """Create a pool pre-loaded with FakeWorkers (skips real process spawn)."""
    pool = LLMPool(pool_size=pool_size)
    pool._started = True
    pool._provider_type = "test"
    for i in range(pool_size):
        worker = FakeWorker(responses=responses)
        worker._started = True
        pool._workers.append(worker)
        pool._available.put_nowait(i)
    return pool


# ---------------------------------------------------------------------------
# Tests: Pool basics
# ---------------------------------------------------------------------------


class TestLLMPoolBasics:
    def test_init_defaults(self):
        pool = LLMPool()
        assert pool._pool_size == 3
        assert pool._started is False

    def test_init_custom_size(self):
        pool = LLMPool(pool_size=5)
        assert pool._pool_size == 5

    @pytest.mark.asyncio
    async def test_send_returns_response(self):
        pool = _make_pool_with_fake_workers(pool_size=2, responses=["hello"])
        result = await pool.send("prompt")
        assert result == "hello"

    @pytest.mark.asyncio
    async def test_send_batch_returns_ordered(self):
        pool = _make_pool_with_fake_workers(pool_size=2, responses=["r"])
        results = await pool.send_batch(["a", "b", "c"])
        assert results == ["r", "r", "r"]

    @pytest.mark.asyncio
    async def test_send_batch_empty(self):
        pool = _make_pool_with_fake_workers(pool_size=2)
        results = await pool.send_batch([])
        assert results == []

    @pytest.mark.asyncio
    async def test_shutdown_clears_workers(self):
        pool = _make_pool_with_fake_workers(pool_size=2)
        await pool.shutdown()
        assert pool._workers == []
        assert pool._started is False


# ---------------------------------------------------------------------------
# Tests: Semaphore and concurrency
# ---------------------------------------------------------------------------


class TestLLMPoolConcurrency:
    @pytest.mark.asyncio
    async def test_acquire_release_cycle(self):
        pool = _make_pool_with_fake_workers(pool_size=2)
        idx, worker = await pool.acquire()
        assert isinstance(worker, FakeWorker)
        pool.release(idx)

    @pytest.mark.asyncio
    async def test_semaphore_blocks_when_all_busy(self):
        pool = _make_pool_with_fake_workers(pool_size=1, responses=["slow"])
        # Acquire the only worker
        idx, worker = await pool.acquire()

        # Second acquire should block
        acquired = asyncio.Event()

        async def _try_acquire():
            await pool.acquire()
            acquired.set()

        task = asyncio.create_task(_try_acquire())
        await asyncio.sleep(0.05)
        assert not acquired.is_set()

        # Release unblocks
        pool.release(idx)
        await asyncio.sleep(0.05)
        assert acquired.is_set()
        task.cancel()

    @pytest.mark.asyncio
    async def test_concurrent_sends_bounded_by_pool_size(self):
        """Pool size=2, 4 concurrent sends — max 2 in-flight at any time."""
        in_flight = 0
        max_in_flight = 0

        class CountingWorker(Worker):
            async def start(self) -> None:
                pass

            async def send_message(self, prompt: str, timeout: float = 60.0) -> str:
                nonlocal in_flight, max_in_flight
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                await asyncio.sleep(0.02)
                in_flight -= 1
                return "done"

            async def shutdown(self) -> None:
                pass

            def is_alive(self) -> bool:
                return True

        pool = LLMPool(pool_size=2)
        pool._started = True
        pool._provider_type = "test"
        for i in range(2):
            pool._workers.append(CountingWorker())
            pool._available.put_nowait(i)

        await pool.send_batch(["a", "b", "c", "d"])
        assert max_in_flight <= 2


# ---------------------------------------------------------------------------
# Tests: Dead worker replacement
# ---------------------------------------------------------------------------


class TestLLMPoolWorkerReplacement:
    @pytest.mark.asyncio
    async def test_dead_worker_gets_replaced(self):
        pool = _make_pool_with_fake_workers(pool_size=1, responses=["alive"])
        # Kill the worker
        fake = pool._workers[0]
        assert isinstance(fake, FakeWorker)
        fake._alive = False

        replacement_created = False

        async def _mock_create_worker():
            nonlocal replacement_created
            replacement_created = True
            w = FakeWorker(responses=["replaced"])
            w._started = True
            return w

        pool._create_worker = _mock_create_worker  # type: ignore[assignment]
        idx, worker = await pool.acquire()
        assert replacement_created
        result = await worker.send_message("test")
        assert result == "replaced"
        pool.release(idx)

    @pytest.mark.asyncio
    async def test_send_with_dead_worker_still_succeeds(self):
        pool = _make_pool_with_fake_workers(pool_size=1, responses=["alive"])
        fake = pool._workers[0]
        assert isinstance(fake, FakeWorker)
        fake._alive = False

        async def _mock_create_worker():
            w = FakeWorker(responses=["recovered"])
            w._started = True
            return w

        pool._create_worker = _mock_create_worker  # type: ignore[assignment]
        result = await pool.send("test")
        assert result == "recovered"


# ---------------------------------------------------------------------------
# Tests: send_batch error handling
# ---------------------------------------------------------------------------


class TestLLMPoolBatchErrors:
    @pytest.mark.asyncio
    async def test_batch_item_failure_returns_empty_string(self):
        class FailOnSecondWorker(Worker):
            def __init__(self) -> None:
                self._count = 0

            async def start(self) -> None:
                pass

            async def send_message(self, prompt: str, timeout: float = 60.0) -> str:
                self._count += 1
                if self._count == 2:
                    raise RuntimeError("boom")
                return f"ok-{self._count}"

            async def shutdown(self) -> None:
                pass

            def is_alive(self) -> bool:
                return True

        pool = LLMPool(pool_size=1)
        pool._started = True
        pool._provider_type = "test"
        pool._workers.append(FailOnSecondWorker())
        pool._available.put_nowait(0)

        results = await pool.send_batch(["a", "b", "c"])
        # Second item failed, gets ""
        assert results[1] == ""
        # Others succeed (order may vary due to serial with pool_size=1)
        assert "ok" in results[0] or results[0] == ""


# ---------------------------------------------------------------------------
# Tests: Pool start (mocked workers)
# ---------------------------------------------------------------------------


class TestLLMPoolStart:
    @pytest.mark.asyncio
    async def test_start_creates_workers(self):
        pool = LLMPool(pool_size=2)

        # Mock _create_worker to avoid spawning real processes
        workers_created = []

        async def _mock_create():
            w = FakeWorker(responses=["ok"])
            w._started = True
            workers_created.append(w)
            return w

        pool._create_worker = _mock_create  # type: ignore[assignment]
        await pool.start()

        assert pool._started is True
        assert len(pool._workers) == 2
        assert len(workers_created) == 2

    @pytest.mark.asyncio
    async def test_start_idempotent(self):
        pool = LLMPool(pool_size=1)
        call_count = 0

        async def _mock_create():
            nonlocal call_count
            call_count += 1
            w = FakeWorker()
            w._started = True
            return w

        pool._create_worker = _mock_create  # type: ignore[assignment]
        await pool.start()
        await pool.start()  # second call should no-op

        assert call_count == 1


# ---------------------------------------------------------------------------
# Tests: Context manager
# ---------------------------------------------------------------------------


class TestLLMPoolContextManager:
    @pytest.mark.asyncio
    async def test_async_context_manager(self):
        pool = LLMPool(pool_size=1)

        async def _mock_create():
            w = FakeWorker(responses=["ctx"])
            w._started = True
            return w

        pool._create_worker = _mock_create  # type: ignore[assignment]

        async with pool as p:
            assert p._started is True
            result = await p.send("test")
            assert result == "ctx"

        assert p._started is False


# ---------------------------------------------------------------------------
# Tests: AcpWorker (mocked AcpClient)
# ---------------------------------------------------------------------------


class TestAcpWorker:
    @pytest.mark.asyncio
    async def test_send_message(self):
        mock_client = AsyncMock()
        mock_client.is_ready = True
        mock_client.send_message = AsyncMock(return_value="response")
        mock_client.is_process_alive = lambda: True

        worker = AcpWorker()
        worker._client = mock_client

        result = await worker.send_message("hello", timeout=30.0)
        assert result == "response"
        mock_client.send_message.assert_called_once_with("hello", timeout=30.0)

    @pytest.mark.asyncio
    async def test_is_alive_true(self):
        mock_client = AsyncMock()
        mock_client.is_process_alive = lambda: True

        worker = AcpWorker()
        worker._client = mock_client
        assert worker.is_alive() is True

    @pytest.mark.asyncio
    async def test_is_alive_false_no_client(self):
        worker = AcpWorker()
        assert worker.is_alive() is False

    @pytest.mark.asyncio
    async def test_shutdown(self):
        mock_client = AsyncMock()
        worker = AcpWorker()
        worker._client = mock_client

        await worker.shutdown()
        mock_client.shutdown.assert_called_once()
        assert worker._client is None


# ---------------------------------------------------------------------------
# ProviderWorker surfaces a model failure instead of returning "" (#759)
# ---------------------------------------------------------------------------


class TestProviderWorkerSurfacesFailure:
    """A failure and an empty answer are different facts, and `""` cannot say which.

    `send_message` used to catch `asyncio.TimeoutError` AND bare `Exception` and
    return `""` in both, so `pool.send` could not fail. Downstream, `""` parses to
    "the model found nothing" — which is how a cold model was reported to the user as
    "No matches in your existing items", and why two `raise_on_error=True` branches
    plus the runner's `partial` downgrade were all structurally unreachable.
    """

    @pytest.mark.asyncio
    async def test_a_timeout_raises_rather_than_returning_empty(self, monkeypatch):
        from personalclaw import llm_helpers
        from personalclaw.knowledge.llm_pool import ProviderWorker, WorkerError

        async def _hang(prompt, use_case="", attempt_timeout=None):
            # `one_shot_completion` bounds each model's attempt by `attempt_timeout`.
            await asyncio.wait_for(asyncio.sleep(10), attempt_timeout)
            return "never"

        monkeypatch.setattr(llm_helpers, "one_shot_completion", _hang)

        with pytest.raises(WorkerError, match="did not answer within"):
            await ProviderWorker().send_message("p", timeout=0.01)

    @pytest.mark.asyncio
    async def test_a_provider_error_raises_rather_than_returning_empty(self, monkeypatch):
        from personalclaw import llm_helpers
        from personalclaw.knowledge.llm_pool import ProviderWorker, WorkerError

        async def _boom(prompt, use_case="", **_kw):
            raise RuntimeError("no model bound")

        monkeypatch.setattr(llm_helpers, "one_shot_completion", _boom)

        with pytest.raises(WorkerError, match="no model bound"):
            await ProviderWorker().send_message("p")

    @pytest.mark.asyncio
    async def test_an_empty_model_answer_is_still_an_empty_string(self, monkeypatch):
        """The other half of the distinction: a model that genuinely answers nothing
        must NOT raise, or every best-effort caller starts reporting failures it did
        not have."""
        from personalclaw import llm_helpers
        from personalclaw.knowledge.llm_pool import ProviderWorker

        async def _empty(prompt, use_case="", **_kw):
            return ""

        monkeypatch.setattr(llm_helpers, "one_shot_completion", _empty)

        assert await ProviderWorker().send_message("p") == ""

    @pytest.mark.asyncio
    async def test_send_batch_still_substitutes_empty_per_item(self, monkeypatch):
        """`send_batch` is a best-effort caller and already caught per item, which is
        why raising in the worker did not need a change here — pinned so a later
        "simplification" of that except cannot silently start propagating."""
        from personalclaw import llm_helpers
        from personalclaw.knowledge.llm_pool import LLMPool, ProviderWorker

        calls = {"n": 0}

        async def _every_other(prompt, use_case="", **_kw):
            calls["n"] += 1
            if calls["n"] % 2 == 0:
                raise RuntimeError("boom")
            return f"ok-{calls['n']}"

        monkeypatch.setattr(llm_helpers, "one_shot_completion", _every_other)
        pool = LLMPool(pool_size=1)
        pool._started = True
        pool._provider_type = "test"
        pool._workers.append(ProviderWorker())
        pool._available.put_nowait(0)

        out = await pool.send_batch(["a", "b", "c"])

        # pool_size=1 serializes, so the failing item is deterministic here.
        assert out == ["ok-1", "", "ok-3"]
