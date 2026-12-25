"""Keep parallel reads independent except for concurrent route resolution."""

import asyncio
import threading
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from blackholememory import app_core_fallback as fallback
from blackholememory import retrieval_admission as admission
from blackholememory import retrieval_diversity as diversity
from blackholememory.embedding_cache import EmbeddingCache, embedding_cache_key


@pytest.mark.parametrize("weight", [0.0, 0.53, 0.94, 1.0])
@pytest.mark.parametrize("scores", [[1, 0.8, 0.8, 0, -1], [-1, -3, -3, -2, -4], [0] * 5])
def test_incremental_mmr_matches_exhaustive_selection(monkeypatch, weight, scores):
    texts = ["same words", "", "words", "same words", "different words"]
    maximum, minimum = max(scores), min(scores)
    if maximum > 0:
        normalized = [max(value, 0) / maximum for value in scores]
    elif maximum > minimum:
        normalized = [(value - minimum) / (maximum - minimum) for value in scores]
    else:
        normalized = [1.0] * len(scores)

    expected = []
    selected = []
    while len(selected) < len(scores):
        candidates = []
        for i, current in enumerate(texts):
            if i in selected:
                continue
            overlap = max(
                (diversity.token_jaccard_similarity(current, texts[j]) for j in selected),
                default=0.0,
            )
            value = weight * normalized[i] - (1 - weight) * overlap
            candidates.append((value, normalized[i], -i, overlap))
        value, _, negative_index, overlap = max(candidates)
        selected.append(-negative_index)
        expected.append(diversity.MmrSelection(-negative_index, round(value, 6), round(overlap, 6)))

    compared = set()
    original = diversity._token_jaccard_tokens

    def compare(left, right):
        pair = frozenset((id(left), id(right)))
        assert pair not in compared
        compared.add(pair)
        return original(left, right)

    monkeypatch.setattr(diversity, "_token_jaccard_tokens", compare)
    assert diversity.mmr_select(texts, scores, lambda_param=weight) == expected
    assert len(compared) == len(scores) * (len(scores) - 1) // 2


def test_warm_embedding_needs_no_provider_slot_but_obeys_deadline(monkeypatch):
    cache = EmbeddingCache()
    model = f"{fallback.settings.mem0_embedding_model}:{fallback.settings.mem0_embedding_dims}"
    cache.put(embedding_cache_key("prefix: query", model), [3.0])
    monkeypatch.setenv("BHM_QUERY_EMBED_PREFIX", "prefix: ")
    monkeypatch.setattr(fallback, "_QUERY_EMBEDDING_CACHE", cache)
    monkeypatch.setattr(
        fallback, "_run_bounded_provider_call", lambda *_: pytest.fail("unexpected SDK work")
    )

    @admission.search_scope
    async def run():
        vector, _ = await fallback._prepare_federated_query_embedding("demo", "query")
        assert vector == [3.0]
        assert admission.timings()["capacity_wait_ms"] == 0
        admission._SEARCH.get().deadline = 0
        with pytest.raises(fallback.EmbeddingPreparationTimeout):
            await fallback._prepare_federated_query_embedding("demo", "query")

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_only_overlapping_sibling_routes_share_one_read(monkeypatch, outcome):
    joined, release = threading.Event(), threading.Event()
    calls = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            assert timeout is not None
            joined.set()
            return super().result(timeout)

    monkeypatch.setattr(admission, "Future", ObservedFuture)

    def resolve(project, database):
        calls.append((project, database))
        if len(calls) == 1:
            assert release.wait(5)
            if outcome == "failure":
                raise ValueError("unavailable binding")
        return project, database

    @admission.search_scope
    async def run(pool):
        slots = threading.BoundedSemaphore(4)

        async def route(project="demo", database="a"):
            return await admission.call(
                "local_vector", 5,
                lambda: admission.submit(
                    pool, slots, RuntimeError, admission.resolve_local_route,
                    resolve, project=project, database=database,
                ),
                fallback._consume_late_read_worker, TimeoutError,
            )

        pair = [asyncio.create_task(route()) for _ in range(2)]
        try:
            assert await asyncio.to_thread(joined.wait, 2)
            assert calls == [("demo", "a")]
            assert await route(database="b") == ("demo", "b")
            assert await route(project="second") == ("second", "a")
            # A separate request on this loop must not join the pending read.
            token = admission._SEARCH.set(None)
            try:
                assert await admission.search_scope(route)() == ("demo", "a")
            finally:
                admission._SEARCH.reset(token)
            if outcome == "cancel":
                pair[1].cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pair[1]
                assert not pair[0].done()
        finally:
            release.set()
        results = await asyncio.gather(*pair, return_exceptions=True)
        if outcome == "failure":
            assert all(isinstance(exc, ValueError) for exc in results)
        else:
            assert results[0] == ("demo", "a")
            if outcome == "success":
                assert results[1] == results[0]
        assert await route() == ("demo", "a")
        assert calls.count(("demo", "a")) == 3
        assert not admission._SEARCH.get().routes

    with ThreadPoolExecutor(4) as pool:
        asyncio.run(run(pool))
