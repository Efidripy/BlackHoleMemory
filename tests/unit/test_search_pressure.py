import asyncio
import threading

import pytest

from blackholememory import retrieval_admission as admission


def test_handoff_is_bounded_fifo_and_cancel_safe(monkeypatch):
    primary = threading.BoundedSemaphore(1)
    finishing = threading.BoundedSemaphore(1)
    queue = admission._Queue(8)
    monkeypatch.setattr(admission, "_PRIMARY", primary)
    monkeypatch.setattr(admission, "_FINISHING", finishing)
    monkeypatch.setattr(admission, "_SEARCH_QUEUE", queue)
    monkeypatch.setattr(admission, "_FIRST_RELEASE", threading.Event())
    order = []

    @admission.search_scope
    async def nested():
        await admission.admit(RuntimeError)
        assert admission._SEARCH.get().finishing

    @admission.search_scope
    async def read(index, grant, finish):
        await admission.admit(RuntimeError)
        order.append(index)
        await grant.wait()
        admission.primary_complete()
        if index == 0:
            await nested()
        await finish.wait()

    async def exercise():
        grant, finish = asyncio.Event(), asyncio.Event()
        tasks = [asyncio.create_task(read(i, grant, finish)) for i in range(3)]
        await asyncio.sleep(0)
        assert order == [0] and len(queue._waiters) == 2
        grant.set()
        async with asyncio.timeout(1):
            while len(order) < 2:
                await asyncio.sleep(0)
        assert order == [0, 1] and len(queue._waiters) == 1
        assert not primary.acquire(False) and not finishing.acquire(False)
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        finish.set()
        await asyncio.gather(*tasks[1:])
        assert order == [0, 1, 2]
        assert not queue._waiters
        assert primary.acquire(False) and finishing.acquire(False)

    asyncio.run(exercise())


def test_clause_deadline_tracks_real_wait_and_provider_cutoff(monkeypatch):
    monkeypatch.setattr(admission, "_SEARCH_QUEUE", admission._Queue(4))
    state = admission._Search(admission.time.monotonic() + 16)
    token = admission._SEARCH.set(state)
    try:
        assert admission.clause_allowance(6, 1) == 6
        state.queue_ms = 9000
        assert admission.clause_allowance(0, 10) == 3
        assert admission.clause_allowance(0, 14) == 0
        state.deadline = admission.time.monotonic() + 0.3
        assert 0 < admission.clause_allowance(5, 3) <= 0.3
        state.deadline = 0
        assert admission.clause_allowance(5, 3) == 0
    finally:
        admission._SEARCH.reset(token)
