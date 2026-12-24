"""Capacity, cancellation and transient failures in the search read path."""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from blackholememory import app_core_fallback as fallback
from blackholememory import retrieval_admission as admission
from blackholememory.retrieval_trace import _contour_timing_stage

Busy = fallback.RetrievalProviderCapacityExceeded


def test_real_sdk_transport_errors_share_retry_and_fallback_policy(monkeypatch):
    import httpx
    from openai import APITimeoutError
    from qdrant_client.http.exceptions import ResponseHandlingException
    from blackholememory.app_retrieval_support import _is_fallback_grace_error

    monkeypatch.setattr(fallback, "_configured_fallback_mode", lambda: "explicit")
    for error in (
        APITimeoutError(request=httpx.Request("GET", "http://localhost")),
        ResponseHandlingException(httpx.ReadTimeout("")),
        ResponseHandlingException(httpx.ConnectError("")),
    ):
        assert admission.transient(error)
        assert _is_fallback_grace_error(error)
    invalid = ResponseHandlingException(ValueError("invalid payload"))
    assert not admission.transient(invalid)
    assert not _is_fallback_grace_error(invalid)
    monkeypatch.setattr(fallback, "_configured_fallback_mode", lambda: "disabled")
    assert not _is_fallback_grace_error(ResponseHandlingException(httpx.ReadTimeout("")))


def test_burst_bounds_primary_requests_and_releases_capacity():
    active = peak = 0

    @admission.search_scope
    async def run():
        nonlocal active, peak
        await admission.admit(Busy)
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.02)
        active -= 1
        return admission.timings()["queue_ms"]

    async def burst():
        return await asyncio.gather(*(run() for _ in range(8)))

    waits = asyncio.run(burst())
    assert peak == 2 and active == 0
    assert min(waits[2:]) > 0
    assert not admission._SEARCH_QUEUE._waiters


def test_cold_burst_credits_only_actual_wait_and_preserves_http_reserve(monkeypatch):
    # Advance only the admission clock. The real FIFO still wakes each pair.
    clock = 0.0
    monkeypatch.setattr(admission, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(admission, "_FIRST_RELEASE", threading.Event())
    monkeypatch.setattr(admission, "_PRIMARY", threading.BoundedSemaphore(2))
    monkeypatch.setattr(admission, "_SEARCH_QUEUE", admission._Queue(8))

    @admission.search_scope
    async def read(started, finish):
        await admission.admit(Busy)
        started.set()
        await finish.wait()
        return admission.timings()["queue_ms"], admission._SEARCH.get().deadline

    async def burst():
        nonlocal clock
        arrived = [asyncio.Event() for _ in range(8)]
        gates = [asyncio.Event() for _ in range(4)]
        tasks = [
            asyncio.create_task(read(event, gates[i // 2])) for i, event in enumerate(arrived)
        ]
        await asyncio.sleep(0)
        assert len(admission._SEARCH_QUEUE._waiters) == 6
        for i, release_at in enumerate((8, 13, 17, 20)):
            for event in arrived[2 * i : 2 * i + 2]:
                await asyncio.wait_for(event.wait(), 1)
            clock = release_at
            gates[i].set()
        results = await asyncio.gather(*tasks)
        expected = [(0, 16), (8000, 22), (13000, 22), (17000, 22)]
        assert results == [item for pair in expected for item in (pair, pair)]
        cutoff = admission.BHM_SEARCH_HTTP_TIMEOUT_SECONDS - 3
        assert max(deadline for _, deadline in results) <= cutoff
        assert await read(asyncio.Event(), gates[-1]) == (0, clock + 16)

    asyncio.run(burst())


def test_short_cold_wait_and_warm_queue_keep_original_clock(monkeypatch):
    clock = 0.0
    deadlines = []

    async def acquire(slots, deadline, busy):
        nonlocal clock
        deadlines.append(deadline)
        clock += 2
        assert slots.acquire(False)

    monkeypatch.setattr(admission, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(admission, "_FIRST_RELEASE", threading.Event())
    monkeypatch.setattr(admission._SEARCH_QUEUE, "acquire", acquire)

    @admission.search_scope
    async def read():
        nonlocal clock
        clock += 1  # Pre-admission work is never credited back.
        await admission.admit(Busy)
        return admission._SEARCH.get().deadline

    assert asyncio.run(read()) == 18
    assert asyncio.run(read()) == 3 + 16
    assert deadlines == [1 + 18, 4 + 12]


def test_search_fifo_has_bounded_wait_and_cancellation(monkeypatch):
    async def run():
        slots = threading.BoundedSemaphore(1)
        queue = admission._Queue(2)
        assert slots.acquire(False)
        order = []

        async def take(i):
            await queue.acquire(slots, time.monotonic() + 1, Busy)
            order.append(i)
            queue.release(slots)

        first = asyncio.create_task(take(1))
        second = asyncio.create_task(take(2))
        await asyncio.sleep(0)
        with pytest.raises(Busy):
            await take(3)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        third = asyncio.create_task(take(3))
        await asyncio.to_thread(queue.release, slots)
        await asyncio.gather(second, third)
        assert order == [2, 3]
        assert not queue._waiters
        monkeypatch.setattr(admission, "_PRIMARY", slots)
        warm = threading.Event()
        warm.set()
        monkeypatch.setattr(admission, "_FIRST_RELEASE", warm)
        monkeypatch.setattr(admission, "BHM_SEARCH_ADMISSION_SECONDS", 0.02)
        assert slots.acquire(False)
        with pytest.raises(Busy) as failure:
            await admission.search_scope(admission.admit)(Busy)
        assert failure.value.bhm_search_stage == "search_queue"
        assert failure.value.bhm_search_timings["queue_ms"] > 0
        assert not admission._SEARCH_QUEUE._waiters
        slots.release()

    asyncio.run(run())


def test_waiters_sleep_until_release_and_cancelled_head_passes_signal(monkeypatch):
    async def run():
        queue = admission._Queue(2)
        slots = threading.BoundedSemaphore(1)
        assert slots.acquire(False)
        original_sleep = asyncio.sleep

        async def unexpected_poll(*args, **kwargs):
            pytest.fail("waiters should be notified on release")

        monkeypatch.setattr(admission.asyncio, "sleep", unexpected_poll)
        tasks = [asyncio.create_task(queue.acquire(slots, time.monotonic() + 1, Busy)) for _ in range(2)]
        await original_sleep(0)
        queue.release(slots)
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        await tasks[1]
        assert not slots.acquire(False)
        assert not queue._waiters
        queue.release(slots)
        with pytest.raises(Busy):
            await queue.acquire(slots, time.monotonic() - 1, Busy)
        assert slots.acquire(False)

    asyncio.run(run())


def test_retry_once_across_nested_readers_without_duplicating_results():
    attempts = []

    async def transient():
        attempts.append(1)
        if len(attempts) != 2:
            raise ConnectionError("temporary")
        return ["one"]

    @admission.search_scope
    async def nested():
        return await admission.call(
            "local_vector", 1, transient, lambda _: None, TimeoutError
        )

    @admission.search_scope
    async def query():
        assert await nested() == ["one"]
        with pytest.raises(ConnectionError):
            await nested()
        assert admission.timings()["attempts"] == 2
        assert admission.timings()["vector_ms"] > 0

    asyncio.run(query())
    assert len(attempts) == 3
    assert not admission.timings()


def test_no_retry_of_validation_failure_or_expired_attempt():
    calls = []

    @admission.search_scope
    async def run():
        async def invalid():
            calls.append(1)
            raise ValueError("invalid scope")

        async def slow():
            calls.append(1)
            await asyncio.sleep(2)

        for fn, error in ((invalid, ValueError), (slow, TimeoutError)):
            with pytest.raises(error):
                await admission.call("alias", 0.02, fn, lambda _: None, TimeoutError)
        assert admission.timings()["attempts"] == 1

    asyncio.run(run())
    assert len(calls) == 2


def test_slow_sdk_owns_slot_after_timeout_and_queued_call_never_starts():
    started = threading.Event()
    release = threading.Event()
    slots = threading.BoundedSemaphore(1)
    calls = []

    def blocking():
        calls.append(1)
        started.set()
        release.wait(3)

    @admission.search_scope
    async def run(pool):
        async def go():
            return await admission.submit(pool, slots, Busy, blocking)

        try:
            first = asyncio.create_task(
                admission.call("local_vector", 0.15, go, lambda _: None, TimeoutError)
            )
            assert await asyncio.to_thread(started.wait, 1)
            with pytest.raises(TimeoutError):
                await first
            assert not slots.acquire(False)
            with pytest.raises((Busy, TimeoutError)):
                await admission.call(
                    "global_vector", 0.05, go, lambda _: None, TimeoutError
                )
            assert not slots.acquire(False)
            assert not admission._PROVIDER_QUEUE._waiters
        finally:
            release.set()

    with ThreadPoolExecutor(1) as pool:
        asyncio.run(run(pool))
    assert slots.acquire(False)
    assert calls == [1]


def test_retry_and_queue_use_same_deadline(monkeypatch):
    monkeypatch.setattr(admission, "BHM_SEARCH_PROVIDER_BUDGET_SECONDS", 0.08)
    count = 0

    @admission.search_scope
    async def query():
        async def broken():
            nonlocal count
            count += 1
            raise ConnectionError()

        with pytest.raises(ConnectionError):
            await admission.call(
                "local_vector", 3, broken, lambda _: None, TimeoutError
            )

    asyncio.run(query())
    assert count == 1


def test_queue_reservation_released_on_abort_and_nested_lookup(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(admission, "_PRIMARY", slots)

    @admission.search_scope
    async def inner():
        await admission.admit(Busy)
        assert not slots.acquire(False)

    @admission.search_scope
    async def query():
        await admission.admit(Busy)
        await inner()
        assert not slots.acquire(False)
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(query())
    assert slots.acquire(False)


def test_trace_never_reflects_provider_payload():
    trace = {
        "schema_version": "bhm.retrieval-contour-trace.v1",
        "provider": {
            "attempts": 2,
            "capacity_wait_ms": 4.5,
            "queue_ms": -1,
            "secret": "omit",
            "embedding_ms": float("inf"),
            "vector_ms": False,
        },
    }
    assert _contour_timing_stage(trace)["provider"] == {
        "attempts": 2,
        "capacity_wait_ms": 4.5,
    }


def test_transient_exact_failure_does_not_hide_authoritative_vector(monkeypatch):
    from tests.unit.test_project_scope import _install_search_records
    from tests.app_patch import patch_app_import

    _install_search_records(monkeypatch, "blackholememory", ["live"])

    async def embedding(*args):
        return [1.0], 1.0

    def search(**kwargs):
        return [
            {
                "id": "live",
                "content": "live",
                "score": 0.95,
                "metadata": {
                    "project": "blackholememory",
                    "memory_type": "fact",
                    "tags": [],
                    "files": [],
                },
            }
        ]

    def broken(**kwargs):
        raise ConnectionError("transient")

    monkeypatch.setattr(fallback, "_prepare_federated_query_embedding", embedding)
    monkeypatch.setattr(fallback.app_core_hit, "_search_memory_collection", search)
    patch_app_import(monkeypatch, "exact_identifier_enabled", lambda: True)
    monkeypatch.setattr(
        fallback, "exact_identifier_tokens", lambda *a, **kw: ["ZX-1234"]
    )
    monkeypatch.setattr(fallback, "_build_exact_identifier_hits", broken)
    outcome = asyncio.run(
        fallback.federated_search(
            "ZX-1234",
            "blackholememory",
            include_rerank=False,
            include_global=False,
            include_graph_expansion=False,
        )
    )
    assert [row["id"] for row in outcome.hits] == ["live"]
    contour = next(
        c for c in outcome.contour_trace["contours"] if c["name"] == "exact_identifier"
    )
    assert contour["status"] == "failed" and contour["error_class"] == "ConnectionError"
    assert outcome.contour_trace["provider"]["attempts"] == 2
