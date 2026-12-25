"""Mixed-scope retrieval must never answer a present clause with an old record."""

import asyncio
import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.memory_search_service import MemorySearchService
from blackholememory.retrieval_history_retry import retry_intent, search_with_history
from blackholememory.retrieval_policy import evaluate, plan_scope


QUERY = "Как восстанавливали службу Atlas и где сейчас хранятся журналы Beacon?"
NOW = {"project": "demo", "id": "now", "content": "Журналы Beacon хранятся на диске."}
THEN = {
    "project": "demo",
    "id": "old",
    "content": "Службу Atlas восстанавливали через панель.",
    "metadata": {"event_role": "trace"},
}


def backend(current, candidate):
    return SimpleNamespace(
        federated_search=AsyncMock(side_effect=[(current, len(current)), candidate]),
        serialize_vector_hit=lambda row: row,
        emit_memory_pulses=Mock(),
        ensure_provider_warmup_ready=AsyncMock(),
        effective_search_project=lambda name: name,
        global_collection_name=lambda: "global",
        local_collection_name=lambda p: p,
    )


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_only_the_missing_past_part_is_looked_up(detail):
    deps = backend([NOW], ([THEN], 1))
    req = Request(
        query=QUERY,
        project="demo",
        detail=detail,
        limit=2,
        files=["a.py"],
        domain="backend",
    )
    response = asyncio.run(MemorySearchService(deps).execute(req))
    assert req.history_scope is None
    assert response["retrieval"]["history"] == {
        "scope": "current",
        "inferred": True,
        "historical_parts": [1],
    }
    assert response["retrieval"]["history_retry"]["status"] == "selected_parts"
    assert response["answerability"]["signals"]["parts"]["positions"] == [2, 1]
    assert [r["id"] for r in response["memories"]] == ["now", "old"]
    before, after = deps.federated_search.await_args_list
    assert not before.kwargs["include_historical"]
    assert after.args == ("Как восстанавливали службу Atlas", "demo")
    assert after.kwargs["include_historical"] and after.kwargs["files"] == ["a.py"]
    assert after.kwargs["domain"] == "backend"
    for k in (
        "include_rerank",
        "include_global",
        "include_graph_expansion",
        "include_archived",
        "include_logs",
    ):
        assert not after.kwargs[k]


@pytest.mark.parametrize(
    "fields",
    [
        {"history_scope": "current"},
        {"include_historical": False},
        {"offset": 1},
        {"freshness_days": 4},
        {"as_of": "2025-01-01"},
        {"include_logs": True},
        {"projects": ["demo"]},
        {"limit": 1},
        {"history_scope": "recent"},
    ],
)
def test_mixed_lookup_respects_explicit_bounds(fields):
    req = Request(query=QUERY, project="demo", **fields)
    deps = backend([NOW], None)
    assert (
        asyncio.run(search_with_history(deps, req, "demo", {}, time.perf_counter()))[1]
        is None
    )
    assert deps.federated_search.await_count == 1


@pytest.mark.parametrize(
    "override",
    [
        {"project": "other"},
        {"metadata": {"project": "other"}},
        {"lifecycle": "archived"},
        {"metadata": {"possible_conflict": True}},
        {"no_direct_answer": True},
        {"observed_at": "2999-01-01T00:00:00Z"},
        {"valid_to": "2020-01-01T00:00:00Z"},
        {
            "content": "Служба Atlas.\nВопросы: Службу Atlas восстанавливали через панель."
        },
        {"id": "now"},
        {"metadata": {"llm_rerank_score": 2}},
    ],
)
def test_ineligible_history_never_replaces_primary(override):
    deps = backend([NOW], ([{**THEN, **override}], 1))
    outcome, info = asyncio.run(
        search_with_history(deps, Request(query=QUERY), "demo", {}, time.perf_counter())
    )
    assert outcome == ([NOW], 1) and info["status"] == "unchanged"


@pytest.mark.parametrize("copy", [THEN, NOW])
def test_added_source_must_supply_the_visible_citation(copy):
    rows = [{**copy, "id": "ignored", "reviewed_relevance": True}, NOW]
    deps = backend(rows, ([THEN], 1))
    result, info = asyncio.run(
        search_with_history(
            deps, Request(query=QUERY, limit=3), "demo", {}, time.perf_counter()
        )
    )
    assert result == (rows, 2) and info["status"] == "unchanged"


def test_continuation_does_not_skip_displaced_current_record():
    rows = [NOW, {**NOW, "id": "more"}]
    deps = backend(rows, ([THEN], 1))
    (page, total), info = asyncio.run(
        search_with_history(
            deps, Request(query=QUERY, limit=2), "demo", {}, time.perf_counter()
        )
    )
    assert [r["id"] for r in page] == ["now", "old"] and total == 3
    assert info["continuation"] == {
        "project": "demo",
        "history_scope": "current",
        "offset": 1,
    }


def test_never_use_history_for_missing_current_source():
    deps = backend([THEN], ([NOW], 1))
    result, info = asyncio.run(
        search_with_history(deps, Request(query=QUERY), "demo", {}, time.perf_counter())
    )
    assert (
        result == ([THEN], 1)
        and info is None
        and deps.federated_search.await_count == 1
    )


@pytest.mark.parametrize(
    "filler",
    [
        "Справочник Beacon о службе Atlas.",
        "Службу Atlas перезапускали через панель.",
        "Службу Atlas восстанавливали.",
    ],
)
def test_reference_or_different_action_does_not_cancel_history(filler):
    rows = [NOW, {"id": "noise", "project": "demo", "content": filler}]
    deps = backend(rows, ([THEN], 1))
    result = asyncio.run(
        MemorySearchService(deps).execute(Request(query=QUERY, project="demo"))
    )
    assert result["retrieval"]["history_retry"]["status"] == "selected_parts"
    assert result["answerability"]["signals"]["parts"]["positions"] == [3, 1]


def test_exhausted_budget_and_cancellation():
    deps = backend([NOW], None)
    result, info = asyncio.run(
        search_with_history(
            deps, Request(query=QUERY), "demo", {}, time.perf_counter() - 24
        )
    )
    assert result == ([NOW], 1) and info["status"] == "budget"
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            search_with_history(
                backend([NOW], asyncio.CancelledError()),
                Request(query=QUERY),
                "demo",
                {},
                time.perf_counter(),
            )
        )


@pytest.mark.parametrize(
    "query",
    [
        "What did Atlas use previously? Where are Beacon logs stored now?",
        "What was installed for TASK-912 and where is the config?",
        "Что раньше использовали в TASK-123 и где сейчас журналы?",
        "Что раньше использовали в TASK-123 и где хранятся журналы Beacon?",
        "Что раньше использовали в TASK-123 и кто отвечает за Beacon?",
        "Что раньше использовали в TASK-123 и как настроить Beacon?",
        "What did Atlas use previously? Who owns Beacon?",
        "Как был настроен шлюз в марте и где найти журнал?",
    ],
)
def test_mixed_question_cannot_switch_the_whole_search(query):
    assert not plan_scope(Request(query=query))[2]


def test_retrospective_modal_needs_work_reference_and_event():
    query = "What could an operator have needed to do after TASK-412?"
    assert retry_intent(Request(query=query))
    for other in (
        query.replace("TASK-412", "migration"),
        query.replace("after", "next week after"),
        "What could I do after TASK-412?",
        query.replace("TASK-412", "TASK-412 on 2999-01-01"),
    ):
        assert not retry_intent(Request(query=other))


def test_soft_refusal_requires_distinct_in_window_sources(monkeypatch):
    from blackholememory import retrieval_policy as policy

    q = "Where are TASK-411 backups stored? Where are TASK-422 logs stored?"
    rows = [
        dict(
            id="a",
            project="demo",
            content="TASK-411 backups are stored in the dedicated vault.",
        ),
        dict(
            id="b",
            project="demo",
            content="TASK-422 logs are stored in the private directory /var/log.",
        ),
    ]
    original = deepcopy(rows)
    req = Request(query=q, project="demo")

    def reject(*args, **kwargs):
        return {"status": "none", "reason": "context_only", "signals": {}}

    monkeypatch.setattr(policy, "assess_time", reject)
    assert evaluate(req, rows)["reason"] == "verified_clause_sources"
    assert rows == original
    for override in (
        {"metadata": {"source_id": ["invalid"]}},
        {"id": "a"},
        {"reviewed_relevance": True},
        {"no_direct_answer": True},
        {"content": "TASK-423 logs are stored in the private directory /var/log."},
    ):
        assert evaluate(req, [rows[0], {**rows[1], **override}])["status"] == "none"
    assert (
        evaluate(req.model_copy(update={"history_scope": "current"}), rows)["status"]
        == "none"
    )


@pytest.mark.parametrize(
    "action", ["связывал", "насчитывал", "регистрировала", "описывали"]
)
def test_two_completed_report_questions_may_both_read_history(action):
    start = "Какую схему использовала служба в LAB-811"
    end = f"какие события {action} модуль на этапе LAB-812?"
    assert plan_scope(Request(query=f"{start} и {end}"))[2]
    for current in (
        "какие события обрабатывает модуль в LAB-812?",
        "где сейчас модуль LAB-812?",
        "как найти файл LAB-812?",
    ):
        assert not plan_scope(Request(query=f"{start} и {current}"))[2]
    assert not plan_scope(Request(query=f"{start} и {end}", history_scope="current"))[2]
