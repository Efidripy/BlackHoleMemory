import asyncio
import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from blackholememory import retrieval_history_retry as retry
from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.memory_search_compact import (
    apply_abstain,
    finalize_search_response,
)
from blackholememory.memory_search_service import MemorySearchService

QUESTION = "Which helpers protect the backup after TASK-873?"
PRIMARY = {"project": "demo", "id": "p", "content": "An unrelated backup"}
ARCHIVE = {
    "project": "demo",
    "id": "h",
    "content": "TASK-873 backup helpers protect the backup using snapshots.",
    "metadata": {"llm_rerank_score": 9, "event_role": "trace"},
}


@pytest.mark.parametrize(
    "override",
    [
        {"history_scope": "current"},
        {"include_historical": False},
        {"include_historical": True},
        {"history_scope": "recent"},
        {"history_scope": "all"},
        {"freshness_days": 3},
        {"include_archived": True},
        {"include_logs": True},
        {"offset": 1},
        {"limit": 35},
        {"projects": ["demo"]},
        {"as_of": "2025-01-01"},
        {"valid_from": "2025-01-01"},
        {"valid_to": "2026-01-01"},
        {"include_temporal_unknown": True},
        {"event_role": "trace"},
        {"memory_class": "semantic"},
    ],
)
def test_explicit_scope_and_pagination_are_final(override):
    assert not retry.retry_intent(Request(query=QUESTION, **override))


@pytest.mark.parametrize(
    "query",
    [
        "TASK-873",
        "What is running now after TASK-873?",
        "Как настроить сервер после TASK-873?",
        "Что будет после TASK-873?",
        "Which task should I run after TASK-873?",
        "Как поменяли настройки завтра после TASK-873?",
        "Which contract is current after TASK-873?",
        "What is the status after TASK-873?",
        "Как работает контракт TASK-873?",
        "Что решили по TASK-873 и как это работает?",
        "What is the contract for TASK-873?",
        "Как выполнить миграцию после TASK-873?",
        "Что произошло с TASK-873 сегодня?",
        "Where is the backup after TASK-873 now?",
        "Что теперь делать после TASK-873?",
    ],
)
def test_no_implicit_history_for_operations_or_current_questions(query):
    assert not retry.retry_intent(Request(query=query))


@pytest.mark.parametrize(
    "query", [QUESTION, "Какие события после пересмотра в TASK-873 приводили к сбою?"]
)
def test_documented_work(query):
    assert retry.retry_intent(Request(query=query))


def dependencies(candidate, primary=PRIMARY):
    return SimpleNamespace(
        federated_search=AsyncMock(side_effect=[([primary], 1), candidate]),
        serialize_vector_hit=lambda row: row,
        emit_memory_pulses=Mock(),
        ensure_provider_warmup_ready=AsyncMock(),
        effective_search_project=lambda name: name,
        global_collection_name=lambda: "global",
        local_collection_name=lambda p: p,
    )


def run(deps, elapsed=0):
    return asyncio.run(
        retry.search_with_history(
            deps, Request(query=QUESTION), "demo", {}, time.perf_counter() - elapsed
        )
    )


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_one_project_one_pulse_and_effective_scope(detail):
    deps = dependencies(([ARCHIVE], 1))
    req = Request(
        query=QUESTION,
        project="demo",
        detail=detail,
        files=["file.py"],
        domain="backend",
    )
    response = asyncio.run(MemorySearchService(deps).execute(req))
    assert req.history_scope is req.include_historical is None
    assert response["retrieval"]["history"] == {"inferred": True, "scope": "all"}
    assert response["retrieval"]["history_retry"]["status"] == "selected"
    assert response["retrieval"]["history_retry"]["continuation"] == {
        "history_scope": "all",
        "project": "demo",
    }
    assert response["memories"][0]["id"] == "h"
    assert response["memories"][0]["record_time"] == "historical"
    if detail == "full":
        assert response["filters"]["history_scope"] == "all"
        assert response["filters"]["include_historical"]
    first, second = deps.federated_search.await_args_list
    assert first.args == second.args == (QUESTION, "demo")
    assert second.kwargs == {
        **first.kwargs,
        "include_graph_expansion": False,
        "include_global": False,
        "include_historical": True,
    }
    assert not second.kwargs["include_logs"] and not second.kwargs["include_archived"]
    deps.emit_memory_pulses.assert_called_once_with([ARCHIVE])


@pytest.mark.parametrize(
    "candidate,expected",
    [
        (TimeoutError(), "timeout"),
        (ValueError("private"), "error"),
        (([], 0), "unchanged"),
        (([PRIMARY], 1), "unchanged"),
        (([{**ARCHIVE, "project": "other"}], 1), "unchanged"),
        (([{**ARCHIVE, "possible_conflict": True}], 1), "unchanged"),
        (([{**ARCHIVE, "valid_to": "2020-01-01T00:00:00Z"}], 1), "unchanged"),
        (([{**ARCHIVE, "metadata": {"llm_rerank_score": 2}}], 1), "unchanged"),
        (([{**ARCHIVE, "content": "Backup after TASK-874"}], 1), "unchanged"),
    ],
)
def test_keep_primary_on_failure_or_weak_evidence(candidate, expected):
    deps = dependencies(candidate)
    result, info = run(deps)
    assert result == ([PRIMARY], 1)
    assert info["status"] == expected
    assert set(info) == {"status", "duration_ms"}


def test_cancellation_and_budget():
    with pytest.raises(asyncio.CancelledError):
        run(dependencies(asyncio.CancelledError()))
    deps = dependencies(None)
    assert run(deps, elapsed=23)[1]["status"] == "budget"
    assert deps.federated_search.await_count == 1


@pytest.mark.parametrize("row", [ARCHIVE, {**PRIMARY, "possible_conflict": True}])
def test_skip_confirmed_or_conflicting_primary(row):
    deps = dependencies(None, row)
    assert run(deps)[1] is None
    assert deps.federated_search.await_count == 1


def test_visible_source_offsets_compact_precedence_and_abstention():
    body = "demo hybrid session record:\ndone: Updated Aurora storage.\nchecks: Aurora smoke tests passed."
    row = {"content": body, "event_role": "trace"}
    page = {
        "query": "Как проверили Aurora?",
        "memories": [row],
        "answerability": {"status": "weak"},
    }
    req = Request(query=page["query"], detail="compact", abstain=True)
    result = finalize_search_response(deepcopy(page), req)["memories"][0]
    span = result["session_passage"]
    assert (
        body[span["start"] : span["end"]]
        == result["snippet"]
        == "Aurora smoke tests passed."
    )
    assert "content" not in result and result["record_time"] == "historical"
    start = body.index("Updated")
    proof = {"position": 1, "start": start, "end": start + 7}
    page["answerability"]["signals"] = {"local_evidence": [proof]}
    assert (
        finalize_search_response(deepcopy(page), req)["memories"][0]["snippet"]
        == "Updated"
    )
    page["answerability"]["status"] = "none"
    hidden = finalize_search_response(apply_abstain(page, req), req)
    assert not hidden["memories"] and "session_passage" not in str(hidden)
    assert "record_time" not in row
