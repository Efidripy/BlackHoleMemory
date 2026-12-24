from __future__ import annotations

from types import SimpleNamespace

import pytest

from blackholememory import app_core_hit
from blackholememory.embedding_reuse import search_with_precomputed_embedding
from blackholememory.search_embedder import search_embedder


def test_search_embedder_isolates_sdk_options_per_request():
    from mem0.embeddings.openai import OpenAIEmbedding
    from openai import OpenAI

    model = OpenAIEmbedding.__new__(OpenAIEmbedding)
    with OpenAI(api_key="offline", base_url="http://127.0.0.1", timeout=30, max_retries=2) as client:
        model.client = client
        first = search_embedder(model, 0.125)
        second = search_embedder(model, 2.5)
        assert first is not model and first is not second
        assert (first.client.timeout, first.client.max_retries) == (0.125, 0)
        assert (second.client.timeout, second.client.max_retries) == (2.5, 0)
        assert model.client is client
        assert (client.timeout, client.max_retries) == (30, 2)


@pytest.mark.parametrize("remaining", [0.0, -0.5, float("nan"), float("inf")])
def test_exhausted_budget_never_starts_an_embedding(remaining):
    with pytest.raises(TimeoutError):
        search_embedder(object(), remaining)


def test_unrelated_providers_keep_their_own_client_contract():
    def unsupported(**_kwargs):
        pytest.fail("unrelated SDK must not receive OpenAI options")

    for model in (object(), SimpleNamespace(client=SimpleNamespace(with_options=unsupported))):
        assert search_embedder(model, 1.0) is model


@pytest.mark.parametrize("threshold", [0.0, 0.35])
def test_threshold_reuses_vector_and_preserves_filters_without_prefix(monkeypatch, threshold):
    monkeypatch.delenv("BHM_QUERY_EMBED_PREFIX", raising=False)
    monkeypatch.setenv("BHM_SEARCH_SEMANTIC_THRESHOLD", str(threshold))
    calls = []

    class Memory:
        embedding_model = SimpleNamespace(embed=lambda *_: pytest.fail("duplicate embedding"))

        def search(self, query, *, top_k, filters, threshold):
            vector = self.embedding_model.embed(query.strip(), "search")
            calls.append((query, top_k, filters, threshold, vector))
            return {"results": []}

    memory = Memory()
    monkeypatch.setattr(app_core_hit, "get_global_core_memory", lambda: memory)
    filters = {"user_id": "test", "project": {"in": ["demo"]}}
    vector = [0.8, 0.2]
    app_core_hit._search_memory_collection(
        query="  query ", project_name="demo", context_origin=app_core_hit._VECTOR_CONTEXT_GLOBAL,
        limit=7, candidate_filters=filters, query_embedding=vector,
    )
    assert calls == [("  query ", 7, filters, threshold, vector)]
    assert memory.embedding_model is Memory.embedding_model


def test_only_first_matching_search_consumes_vector():
    calls = []

    def embed(text, memory_action):
        calls.append((text, memory_action))
        return [0.0]

    class Memory:
        embedding_model = SimpleNamespace(embed=embed)

        def search(self, query, *, top_k, filters):
            model = self.embedding_model
            assert model.embed("other", "search") == [0.0]
            assert model.embed(query, "add") == [0.0]
            assert model.embed(query, memory_action="search") == [1.0]
            assert model.embed(query, "search") == [0.0]

    search_with_precomputed_embedding(Memory(), "query", [1.0], top_k=2, filters={"user_id": "test"})
    assert calls == [("other", "search"), ("query", "add"), ("query", "search")]
