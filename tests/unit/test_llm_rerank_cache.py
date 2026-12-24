"""Reranking caches model grades only, not memories or search responses."""

from __future__ import annotations

import asyncio

import pytest

from blackholememory import llm_rerank, rerank_cache, retrieval_budget


def _hits():
    return [
        {
            "id": "m1",
            "content": "first private body",
            "title": "first title",
            "metadata": {
                "project": "demo",
                "revision_id": "r1",
                "content_sha256": "stale",
            },
        },
        {
            "id": "m2",
            "memory": "second private body",
            "metadata": {"project": "demo", "revision_id": "r2"},
        },
    ]


@pytest.fixture
def model(monkeypatch):
    for name, value in {
        "BHM_LLM_RERANK": "1",
        "BHM_LLM_RERANK_BASE_URL": "http://service.test/v1",
        "BHM_LLM_RERANK_MODEL": "mock-model",
        "BHM_LLM_RERANK_TOP_N": "2",
        "BHM_LLM_RERANK_BLEND": "0",
        "BHM_LLM_RERANK_SKIP_GAP": "0",
        "BHM_LLM_RERANK_MODE": "listwise3",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(llm_rerank, "rerank_uses_paid", lambda: False)
    monkeypatch.setattr(llm_rerank, "auth_headers", lambda: {})
    monkeypatch.setattr(llm_rerank, "local_chat_kwargs", lambda: {})
    monkeypatch.setattr(llm_rerank, "_CACHE", rerank_cache.ScoreCache())
    calls = []

    class Client:
        def __init__(self, **kwargs):
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True

    async def request(client, endpoint, model, query, selected, timeout):
        assert not client.closed
        calls.append(model)
        return [2], [], [1]

    monkeypatch.setattr(llm_rerank.httpx, "AsyncClient", Client)
    monkeypatch.setattr(llm_rerank, "_request_listwise3", request)
    return calls


def test_repeated_listwise_search_reuses_only_grades(model, monkeypatch):
    first = asyncio.run(llm_rerank.rerank_hits("private query", _hits()))
    first[0]["metadata"]["llm_rerank_score"] = 0
    second = _hits()
    second[1]["metadata"]["new_information"] = True
    second.append({"id": "new tail"})
    result = asyncio.run(llm_rerank.rerank_hits("private query", second))
    assert len(model) == 1
    assert [row["id"] for row in result] == ["m2", "m1", "new tail"]
    assert result[0]["metadata"]["new_information"] is True
    assert result[0]["metadata"]["llm_rerank_score"] == 10
    assert not llm_rerank._CACHE._pending
    for key, (_, grades) in llm_rerank._CACHE._values.items():
        assert type(key) is bytes and len(key) == 32
        assert grades == (1.5, 10.0)
    llm_rerank.clear_rerank_cache()
    asyncio.run(llm_rerank.rerank_hits("private query", _hits()))
    assert len(model) == 2


def test_order_project_provider_content_and_revision_must_match(model, monkeypatch):
    def run(hits, query="query"):
        asyncio.run(llm_rerank.rerank_hits(query, hits))

    run(_hits())
    run(_hits(), "different query")
    run(list(reversed(_hits())))
    for updates in ({"content": "updated"}, {"title": "edited"}, {"id": "new ID"}):
        hits = _hits()
        hits[0].update(updates)
        run(hits)
    for updates in (
        {"project": "other"},
        {"revision_id": "r3"},
        {"content_sha256": "new digest"},
    ):
        hits = _hits()
        hits[0]["metadata"].update(updates)
        run(hits)
    monkeypatch.setenv("BHM_LLM_RERANK_MODEL", "new-model")
    run(_hits())
    monkeypatch.setenv("BHM_LLM_RERANK_BASE_URL", "http://new-provider.test/v1")
    run(_hits())
    assert len(model) == 11


@pytest.mark.parametrize("mode", ["listwise3", "listwise", "pointwise"])
def test_singleflight_survives_cancellation_of_first_waiter(model, monkeypatch, mode):
    monkeypatch.setenv("BHM_LLM_RERANK_MODE", mode)

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(client, *args):
            model.append(mode)
            entered.set()
            await release.wait()
            assert not client.closed
            return {
                "listwise3": ([2], [], [1]),
                "listwise": ([2], {2}),
                "pointwise": 8.0,
            }[mode]

        name = "_request_score" if mode == "pointwise" else "_request_" + mode
        monkeypatch.setattr(llm_rerank, name, delayed)
        owner = asyncio.create_task(llm_rerank.rerank_hits("q", _hits()))
        other = asyncio.create_task(llm_rerank.rerank_hits("q", _hits()))
        await asyncio.wait_for(entered.wait(), 2)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        release.set()
        result = await asyncio.wait_for(other, 2)
        assert result[0]["metadata"]["llm_rerank_score"] == (
            8 if mode == "pointwise" else 10
        )
        await llm_rerank.rerank_hits("q", _hits())
        assert len(model) == (2 if mode == "pointwise" else 1)
        assert not llm_rerank._CACHE._pending

    asyncio.run(exercise())


def test_no_waiters_cancels_provider_and_no_fallback_is_cached(model, monkeypatch):
    async def exercise():
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            model.append(1)
            if len(model) == 2:
                raise TimeoutError
            if len(model) == 3:
                return [2], [], [1]
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        monkeypatch.setattr(llm_rerank, "_request_listwise3", delayed)
        owner = asyncio.create_task(llm_rerank.rerank_hits("q", _hits()))
        await asyncio.wait_for(entered.wait(), 2)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        await asyncio.wait_for(stopped.wait(), 2)
        assert await llm_rerank.rerank_hits("q", _hits()) == _hits()
        assert not llm_rerank._CACHE._values
        assert (await llm_rerank.rerank_hits("q", _hits()))[0]["id"] == "m2"
        assert len(model) == 3

    asyncio.run(exercise())


def test_clear_does_not_allow_late_completion_to_restore_grades():
    async def exercise():
        cache = rerank_cache.ScoreCache()
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed():
            entered.set()
            await release.wait()
            return (1.0,)

        one = asyncio.create_task(cache.get(b"old", delayed))
        await asyncio.wait_for(entered.wait(), 2)
        cache.clear()
        release.set()
        assert await one == (1.0,)
        assert not cache._values and not cache._pending

    asyncio.run(exercise())


def test_ttl_and_lru(monkeypatch):
    from types import SimpleNamespace

    cache = rerank_cache.ScoreCache(capacity=2, ttl=20)
    clock = [1]
    monkeypatch.setattr(
        rerank_cache, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )
    calls = []

    async def compute():
        calls.append(1)
        return (3.0,)

    async def exercise():
        for key in (b"a", b"b", b"a", b"c", b"b"):
            await cache.get(key, compute)
        assert len(calls) == 4
        clock[0] += 20
        await cache.get(b"b", compute)
        assert len(calls) == 5
        assert len(cache._values) == 2

    asyncio.run(exercise())


def test_result_after_wall_deadline_cannot_warm_cache(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("BHM_LLM_RERANK_TIMEOUT_S", "9")
    cache = rerank_cache.ScoreCache()
    clock = [1.0]
    monkeypatch.setattr(
        retrieval_budget, "time", SimpleNamespace(perf_counter=lambda: clock[0])
    )
    attempts = 0

    async def compute():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # The wall deadline passes before asyncio's timeout callback executes.
            clock[0] += 10.0
        return (3.0,)

    async def rank(query, hits):
        await cache.get(b"same", compute)
        return hits[::-1]

    async def exercise():
        trace = {}

        async def run():
            return await retrieval_budget.rerank_in_budget(
                rank, "q", _hits(), clock[0], diagnostics=trace
            )

        assert await run() == _hits()
        assert trace["reason"] == "deadline"
        assert not cache._values and not cache._pending
        await run()
        assert trace["reason"] == "ranked" and attempts == 2
        await run()
        assert trace["reason"] == "cache_hit" and attempts == 2

    asyncio.run(exercise())
