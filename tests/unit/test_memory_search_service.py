from __future__ import annotations

import asyncio
from types import SimpleNamespace

from blackholememory.memory_search_service import (
    MemorySearchDependencies,
    MemorySearchService,
)


def _request(**overrides):
    values = {
        "query": "needle",
        "project": "demo",
        "limit": 5,
        "offset": 0,
        "memory_type": None,
        "concepts": None,
        "files": None,
        "domain": None,
        "semantic_type": None,
        "priority": None,
        "include_archived": False,
        "include_logs": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _service(*, federated_search, advanced_search=lambda request: _async_value({"advanced": True})):
    async def ready():
        return None

    async def _advanced(request):
        return await advanced_search(request)

    return MemorySearchService(
        MemorySearchDependencies(
            ensure_provider_warmup_ready=ready,
            effective_search_project=lambda project: project or "demo",
            federated_search=federated_search,
            advanced_search=_advanced,
            serialize_vector_hit=lambda item: {
                "id": item["id"],
                **({"memory": item["memory"]} if "memory" in item else {}),
                **({"score": item["score"]} if "score" in item else {}),
            },
            emit_memory_pulses=lambda items: None,
            is_fallback_grace_error=lambda exc: isinstance(exc, TimeoutError),
            fallback_grace_memories_response=lambda route, reason, **kwargs: {
                "fallback_grace": {"route": route, "reason": type(reason).__name__},
                "memories": [],
            },
            local_collection_name=lambda project: f"local-{project}",
            global_collection_name=lambda: "global",
        )
    )


async def _async_value(value):
    return value


def test_empty_query_delegates_to_advanced_search():
    calls = []

    async def advanced(request):
        calls.append(request.query)
        return {"advanced": True}

    service = _service(federated_search=lambda *args, **kwargs: None, advanced_search=advanced)
    result = asyncio.run(service.execute(_request(query="   ")))

    assert result["advanced"] is True
    assert result["side_effects"] == {
        "read_only": True,
        "sqlite_mutation": False,
        "qdrant_mutation": False,
        "projection_mutation": False,
    }
    assert calls == ["   "]


def test_typed_query_uses_authoritative_advanced_path_without_provider():
    calls = []

    async def advanced(request):
        calls.append(request.event_role)
        return {"advanced": True}

    async def provider_must_not_run(*_args, **_kwargs):
        raise AssertionError("typed retrieval must not call provider search")

    service = _service(federated_search=provider_must_not_run, advanced_search=advanced)
    result = asyncio.run(service.execute(_request(event_role="trace")))

    assert result["advanced"] is True
    assert result["retrieval"] == {
        "mode": "authoritative-typed",
        "provider": "sqlite",
        "semantic_projection_used": False,
    }
    assert result["side_effects"]["sqlite_mutation"] is False
    assert calls == ["trace"]


def test_federated_result_and_fallback_preserve_response_policy():
    async def federated(query, project, **kwargs):
        return ([{"id": "m1"}], 1)

    service = _service(federated_search=federated)
    result = asyncio.run(service.execute(_request()))

    assert result["memories"] == [{"id": "m1"}]
    assert result["retrieval"]["mode"] == "federated"
    assert result["retrieval"]["query_plan"]["read_only"] is True
    assert result["retrieval"]["query_plan"]["total_candidates"] == 1
    assert result["retrieval"]["query_plan"]["underfill_reason"] == "eligible_candidates_exhausted"
    assert result["filters"]["project"] == "demo"
    assert result["side_effects"]["read_only"] is True
    assert result["side_effects"]["sqlite_mutation"] is False
    assert result["side_effects"]["qdrant_mutation"] is False

    async def failing(*args, **kwargs):
        raise TimeoutError("provider timeout")

    degraded = _service(federated_search=failing)
    fallback = asyncio.run(degraded.execute(_request()))
    assert fallback["fallback_grace"]["route"] == "bhm.search.federated"
    assert fallback["retrieval"]["mode"] == "federated-fallback-grace"
    assert fallback["side_effects"]["projection_mutation"] is False


def test_federated_search_global_contour_follows_environment(monkeypatch):
    calls = []

    async def federated(query, project, **kwargs):
        calls.append(kwargs)
        return ([{"id": "m1"}], 1)

    monkeypatch.setenv("BHM_SEARCH_INCLUDE_GLOBAL", "no")
    result = asyncio.run(_service(federated_search=federated).execute(_request()))
    assert result["memories"] == [{"id": "m1"}]
    assert calls[-1]["include_global"] is False

    monkeypatch.delenv("BHM_SEARCH_INCLUDE_GLOBAL", raising=False)
    asyncio.run(_service(federated_search=federated).execute(_request()))
    assert calls[-1]["include_global"] is True


def test_default_project_hint_explains_how_to_widen_weak_search():
    async def federated(query, project, **kwargs):
        return ([{"id": "m1"}], 1)

    result = asyncio.run(_service(federated_search=federated).execute(_request(project=None)))

    assert "только в проекте demo" in result["hint"]
    assert 'projects=["*"]' in result["hint"]


def test_default_project_hint_explains_how_to_widen_empty_search():
    async def federated(query, project, **kwargs):
        return ([], 0)

    async def advanced(request):
        return {"memories": []}

    result = asyncio.run(
        _service(federated_search=federated, advanced_search=advanced).execute(_request(project=None))
    )

    assert result["answerability"]["status"] == "none"
    assert "только в проекте demo" in result["hint"]


def test_default_project_hint_is_omitted_for_confident_or_explicit_search():
    async def federated(query, project, **kwargs):
        return ([{"id": "m1", "memory": "needle", "score": 0.8}], 1)

    confident = asyncio.run(_service(federated_search=federated).execute(_request(project=None)))
    explicit = asyncio.run(_service(federated_search=federated).execute(_request(project="other")))

    assert confident["answerability"]["status"] == "confident"
    assert "hint" not in confident
    assert "hint" not in explicit


def test_default_project_hint_appends_to_abstain_hint_and_survives_compact():
    async def federated(query, project, **kwargs):
        return ([{"id": "m1"}], 1)

    result = asyncio.run(
        _service(federated_search=federated).execute(_request(project=None, abstain=True, detail="compact"))
    )

    assert "Ничего уверенно подходящего не найдено;" in result["hint"]
    assert "только в проекте demo" in result["hint"]


def test_sqlite_fallback_scores_actual_results_before_abstention():
    async def empty(*args, **kwargs):
        return [], 0

    async def advanced(request):
        return {"total": 1, "memories": [{"id": "m-live", "content": "needle from SQLite"}]}

    service = _service(federated_search=empty, advanced_search=advanced)
    result = asyncio.run(service.execute(_request(abstain=True)))
    assert result["retrieval"]["mode"] == "federated-empty-live-fallback"
    assert result["answerability"]["status"] == "weak"
    assert result["memories"][0]["id"] == "m-live"
    assert "weak_matches" not in result


def test_provider_timeout_fallback_does_not_block_loop():
    import threading
    from dataclasses import replace

    async def failing(*args, **kwargs):
        raise TimeoutError("local contour timeout")

    async def exercise():
        loop = asyncio.get_running_loop()
        acknowledged = threading.Event()

        def fallback(*args, **kwargs):
            loop.call_soon_threadsafe(acknowledged.set)
            assert acknowledged.wait(2)
            return {"memories": [{"id": "m1", "content": "needle"}]}

        dependencies = _service(federated_search=failing)._dependencies
        service = MemorySearchService(replace(dependencies, fallback_grace_memories_response=fallback))
        result = await service.execute(_request(abstain=True))
        assert result["memories"][0]["id"] == "m1"

    asyncio.run(exercise())
