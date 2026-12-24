from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest

from blackholememory import app_telemetry, search_degradation
from blackholememory.api_models import MemoryAdvancedSearchRequest
from blackholememory.app_core_fallback import (
    FederatedSearchOutcome,
    RetrievalProviderCapacityExceeded,
)
from blackholememory.memory_search_service import (
    MemorySearchDependencies,
    MemorySearchService,
)


@pytest.fixture(autouse=True)
def isolated_telemetry(monkeypatch):
    telemetry = search_degradation.SearchDegradationTelemetry()
    monkeypatch.setattr(search_degradation, "telemetry", telemetry)
    return telemetry


def _search(*, detail="full", result=None, failure=None, warmup=None, fallback=None):
    deps = MemorySearchDependencies(
        ensure_provider_warmup_ready=AsyncMock(side_effect=warmup),
        effective_search_project=lambda p: p,
        federated_search=AsyncMock(return_value=result, side_effect=failure),
        advanced_search=AsyncMock(return_value={"memories": []}),
        serialize_vector_hit=dict,
        emit_memory_pulses=lambda _: None,
        is_fallback_grace_error=lambda _: True,
        fallback_grace_memories_response=fallback
        or (
            lambda route, exc, **kw: {
                "fallback_grace": {
                    "stage": "retrieval_contour",
                    "reason": type(exc).__name__,
                    "registry": {"private": "do-not-export"},
                },
                "memories": [],
            }
        ),
        local_collection_name=lambda _: "local",
        global_collection_name=lambda: "global",
    )
    request = MemoryAdvancedSearchRequest(
        query="private text", project="private-project", detail=detail
    )
    return asyncio.run(MemorySearchService(deps).execute(request))


def _logs(caplog):
    return [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == search_degradation.__name__
    ]


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_fallback_reports_only_known_fields_and_safe_timings(detail, caplog):
    exc = RetrievalProviderCapacityExceeded("private error")
    exc.bhm_search_stage = "provider_capacity"
    exc.bhm_search_timings = {
        "queue_ms": 4.5,
        "embedding_ms": 11,
        "capacity_wait_ms": 13,
        "attempts": 2,
        "vector_ms": 20,
        "query": "private text",
        "raw_ms": 11,
    }
    response = _search(detail=detail, failure=exc)
    (event,) = response["retrieval"]["degradations"]
    assert event == {
        "stage": "provider_capacity",
        "error_class": "RetrievalProviderCapacityExceeded",
        "elapsed_ms": event["elapsed_ms"],
        "fallback_ms": event["fallback_ms"],
        "queue_ms": 4.5,
        "capacity_wait_ms": 13,
        "embedding_ms": 11,
        "vector_ms": 20,
        "attempts": 2,
    }
    assert event["elapsed_ms"] >= 0 and event["fallback_ms"] >= 0
    meta = response["fallback_grace"]
    assert meta["stage"] == event["stage"] and meta["reason"] == event["error_class"]
    assert ("registry" in meta) == (detail == "full")
    assert _logs(caplog) == [{"event": "search_degraded", **event}]
    report = app_telemetry.bhm_retrieval_telemetry()["search_degradations"]
    assert report["total"] == 1
    assert report["by_stage"] == {"provider_capacity": 1}
    assert report["by_error_class"] == {"RetrievalProviderCapacityExceeded": 1}
    assert report["durations_ms"]["queue_ms"] == {"count": 1, "sum": 4.5, "max": 4.5}
    assert "private" not in json.dumps([event, report, _logs(caplog)])


def test_invalid_metadata_uses_grace_stage_and_rejects_non_numeric_fields(caplog):
    exc = type("PrivateError", (Exception,), {})("private error")
    exc.bhm_search_stage = ["private"]
    exc.bhm_search_timings = {
        "embedding_ms": True,
        "queue_ms": float("inf"),
        "vector_ms": -1,
        "capacity_wait_ms": "private",
        "attempts": 999,
    }
    response = _search(failure=exc)
    (event,) = response["retrieval"]["degradations"]
    assert set(event) == {"stage", "error_class", "elapsed_ms", "fallback_ms"}
    assert event["stage"] == "retrieval_contour"
    assert event["error_class"] == response["fallback_grace"]["reason"] == "unknown"
    assert "private" not in caplog.text.lower()


def test_warmup_and_failed_fallback_remain_observable(isolated_telemetry, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("private fallback error")

    with pytest.raises(RuntimeError, match="private fallback error"):
        _search(warmup=TimeoutError(), fallback=broken)
    (event,) = _logs(caplog)
    assert (
        event["stage"] == "provider_warmup" and event["error_class"] == "TimeoutError"
    )
    assert isolated_telemetry.snapshot()["total"] == 1


@pytest.mark.parametrize("detail", ["compact", "full"])
@pytest.mark.parametrize("hits", [[], [{"id": "private-id", "score": 0.9}]])
def test_partial_failures_keep_live_results_and_count_only_enabled_failures(
    detail,
    hits,
    isolated_telemetry,
    caplog,
):
    trace = {
        "schema_version": "bhm.retrieval-contour-trace.v1",
        "provider": {"attempts": 1, "vector_ms": 10, "raw": "private"},
        "contours": [
            {"name": "local_vector", "enabled": True, "status": "completed"},
            {
                "name": "global_vector",
                "enabled": True,
                "status": "failed",
                "error_class": "ConnectionError",
                "duration_ms": 3,
                "id": "private",
            },
            {"name": "exact_identifier", "enabled": False, "status": "failed"},
            {"name": "alias", "enabled": True, "status": "skipped"},
            {
                "name": "rerank",
                "enabled": True,
                "status": "timed_out",
                "duration_ms": 17,
            },
            {"name": "private", "enabled": True, "status": "timed_out"},
        ],
    }
    response = _search(
        detail=detail, result=FederatedSearchOutcome(hits, len(hits), trace)
    )
    assert len(response["memories"]) == len(hits)
    assert "fallback_grace" not in response
    events = response["retrieval"]["degradations"]
    assert [(e["stage"], e["error_class"], e["contour_ms"]) for e in events] == [
        ("global_vector", "ConnectionError", 3),
        ("rerank", "TimeoutError", 17),
    ]
    assert all(e["attempts"] == 1 and e["vector_ms"] == 10 for e in events)
    assert _logs(caplog) == [{"event": "search_degraded", **e} for e in events]
    snapshot = isolated_telemetry.snapshot()
    assert snapshot["total"] == 2
    assert snapshot["durations_ms"]["contour_ms"] == {"count": 2, "sum": 20, "max": 17}
    assert "private" not in json.dumps([snapshot, events, _logs(caplog)])


def test_empty_result_does_not_count_as_degradation(isolated_telemetry, caplog):
    response = _search(result=([], 0))
    assert "degradations" not in response["retrieval"]
    assert isolated_telemetry.snapshot()["total"] == 0
    assert not _logs(caplog)


def test_concurrent_recording_keeps_safe_labels_and_returns_independent_snapshots(
    isolated_telemetry, caplog
):
    def record(number):
        exc = type(f"PrivateTimeout{number}", (TimeoutError,), {})()
        isolated_telemetry.record(
            f"private-stage-{number}",
            search_degradation.safe_error_class(exc),
            elapsed_ms=number,
            provider={"raw": "private", "vector_ms": float("nan")},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(record, range(1, 33)))
    snapshot = isolated_telemetry.snapshot()
    assert snapshot["by_stage"] == {"unknown": 32}
    assert snapshot["by_error_class"] == {"TimeoutError": 32}
    assert snapshot["durations_ms"] == {
        "elapsed_ms": {"count": 32, "sum": 528, "max": 32}
    }
    assert len(_logs(caplog)) == 32
    assert "private" not in caplog.text.lower()
    snapshot["durations_ms"]["elapsed_ms"].clear()
    assert isolated_telemetry.snapshot()["durations_ms"]["elapsed_ms"]["count"] == 32
