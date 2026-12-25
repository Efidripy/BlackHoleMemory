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
from blackholememory.retrieval_parts import split_parts
from blackholememory.retrieval_policy import plan_scope

QUESTION = "Which helpers protected the backup after TASK-873?"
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
        "Which helpers protect the backup after TASK-873?",
        "Какой порт у Atlas после TASK-873?",
        "Где лежат файлы, которые перенесли в TASK-873?",
        "Где находятся файлы, которые перенесли в TASK-873?",
        "Who owns backups after TASK-873?",
        "What happens after TASK-873?",
        "Which failed tests after TASK-873?",
        "Какие модели после TASK-873?",
        "Что за детали у TASK-873?",
        "Which protected files after TASK-873?",
        "What about the recovered backups?",
        "Где лежит файл обработал.txt?",
        "Где в отчёте поле `отмечено`?",
        "What could you not verify in the closure session?",
        "What about the recorded values?",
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
        "Как восстанавливали службу Atlas и где хранятся журналы Beacon?",
        "Как восстанавливали службу Atlas и где журналы Beacon?",
        "Где хранили журналы и куда будут писать события?",
        "После TASK-873 уточнили данные, а где параметры Atlas?",
        "Что проверили в TASK-873?\nКакие порты у Beacon?",
        "Which Atlas backups succeeded and which Beacon tests are failing?",
        "Which Atlas backups succeeded and where to store Beacon logs?",
        "Which Atlas backups succeeded and which Beacon tests?",
        "What changed in TASK-873 and who owns Beacon?",
        "Which backups succeeded during the next release?",
        "Which backups succeeded on 2999-01-01?",
        "Which tests passed and how do we rerun them?",
        "Which failed tests after the upgrade?",
        "Какие модели Atlas?",
    ],
)
def test_no_implicit_history_for_operations_or_current_questions(query):
    assert not retry.retry_intent(Request(query=query))


@pytest.mark.parametrize(
    "query",
    [
        QUESTION,
        "Какие события после пересмотра в TASK-873 приводили к сбою?",
        "Где хранили журналы Beacon?",
        "Which backups succeeded?",
    ],
)
def test_documented_work(query):
    assert retry.retry_intent(Request(query=query))


@pytest.mark.parametrize(
    "query",
    [
        "Was the south tunnel on the Wisprail walk open to hikers during the 2020 festival?",
        "Which subsystem was removed from Kilnbook in 2020 and which release brought it back in 2023?",
        "Who edited Quarry Songs when it launched in 2008 and who took over in 2012?",
        "Какой формат снимков «Резец» перестал поддерживать в 2022 году и когда его вернули?",
    ],
)
def test_calendar_event_questions_retry_history_without_widening_current_requests(query):
    assert retry.retry_intent(Request(query=query))


@pytest.mark.parametrize("query", ["What is the current state after 2020?", "Which release will ship in 2027?"])
def test_calendar_event_history_retry_rejects_current_and_future_requests(query):
    assert not retry.retry_intent(Request(query=query))


@pytest.mark.parametrize(
    "intro", ["At the time of", "At the close of", "At the end of", "During", "In"]
)
def test_time_header_stays_with_its_question(intro):
    question = f"{intro} JOB-827, how many exports passed"
    assert not split_parts(question + "?")
    assert plan_scope(Request(query=question + "?"))[2]
    assert retry.retry_intent(Request(query=question))
    current = "where are Atlas logs stored now"
    query = f"{question}, and {current}?"
    assert split_parts(query) == [question, current]
    assert not plan_scope(Request(query=query))[2]
    assert not retry.retry_intent(Request(query=query))
    assert not retry.retry_intent(Request(query=f"{intro} JOB-827, {current}?"))
    for fields in ({"history_scope": "current"}, {"include_historical": False}):
        explicit = Request(query=question, **fields)
        assert not plan_scope(explicit)[2]
        assert not retry.retry_intent(explicit)


@pytest.mark.parametrize(
    "query",
    [
        "Где предлагалось вручную сохранить отчёт после аудита?",
        "Как предлагалось восстановить резервную копию после сбоя?",
        "Which release marked the transition in OPS-341?",
        "How many archived entries qualified for migration in OPS-742?",
        "What did OPS-313 find and how many entries qualified for review in OPS-742?",
    ],
)
def test_past_proposals_and_recorded_outcomes_allow_a_bounded_retry(query):
    assert plan_scope(Request(query=query))[2]
    assert not plan_scope(Request(query=query, history_scope="current"))[2]
    assert not plan_scope(Request(query=query, include_historical=False))[2]
    assert retry.retry_intent(Request(query=query))
    assert not retry.retry_intent(Request(query=query, history_scope="current"))
    assert not retry.retry_intent(Request(query=query, offset=1))


@pytest.mark.parametrize(
    "query",
    [
        "Где предлагается сохранить отчёт после аудита?",
        "Где предлагалось сохранить отчёт и как это сделать сейчас?",
        "Which marked entries in OPS-341?",
        "Which entries marked for migration in OPS-341?",
        "How many qualified reviewers in OPS-742?",
        "How many entries qualified for review are available in OPS-742?",
        "Which release marked the transition?",
        "How many entries qualified for review in OPS-742 and where to export them?",
        "In the report that failed, where to export results?",
        "In the report that failed, which logs for Beacon?",
        "If the backup completes, which exports passed?",
        "In the audit, which exports passed? Who maintains Beacon?",
    ],
)
def test_headers_modifiers_and_operations_cannot_trigger_a_retry(query):
    assert not retry.retry_intent(Request(query=query))


@pytest.mark.parametrize(
    "query",
    [
        "At the end of the run that failed, which logs for Atlas?",
        "During the export that failed, where are Atlas logs stored?",
        "At the close of OPS-321, how many jobs passed on 2999-01-01?",
        "Which release marked the transition in OPS-341 on 2999-01-01?",
        "Which release marked the transition in OPS-341 and how do I start it?",
        "Which entries marked for migration in OPS-341?",
        "How many qualified reviewers in OPS-742?",
        "Где предлагалось сохранить отчёт после аудита и как это сделать сейчас?",
        "Где предлагается сохранить отчёт после аудита?",
    ],
)
def test_new_time_cues_do_not_expand_current_or_unsupported_queries(query):
    assert not plan_scope(Request(query=query))[2]
    assert not retry.retry_intent(Request(query=query))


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
        (([{**ARCHIVE, "valid_from": "2999-01-01T00:00:00Z"}], 1), "unchanged"),
        (([{**ARCHIVE, "no_direct_answer": True}], 1), "unchanged"),
        (([{**ARCHIVE, "reviewed_relevance": True}], 1), "unchanged"),
        (([{**ARCHIVE, "content": "Backup\nSynonyms: TASK-873"}], 1), "unchanged"),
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


def test_higher_grade_for_the_same_evidence_cannot_change_scope():
    primary = {**ARCHIVE, "metadata": {"llm_rerank_score": 6}}
    deps = dependencies(([ARCHIVE], 1), primary)
    result, info = run(deps)
    assert result == ([primary], 1)
    assert info["status"] == "unchanged"


@pytest.mark.parametrize(
    "row",
    [
        ARCHIVE,
        {**PRIMARY, "possible_conflict": True},
        {**PRIMARY, "metadata": {"open_temporal_conflict": True}},
        {**PRIMARY, "observed_at": "2999-01-01T00:00:00Z"},
        {**PRIMARY, "project": "other"},
        {**PRIMARY, "metadata": {"project": "other"}},
    ],
)
def test_skip_confirmed_or_conflicting_primary(row):
    deps = dependencies(None, row)
    assert run(deps)[1] is None
    assert deps.federated_search.await_count == 1


COMPOUND = "Как восстанавливали службу Atlas и где хранили журналы Beacon?"
ATLAS = {
    "project": "demo",
    "id": "atlas",
    "content": "Службу Atlas восстанавливали через панель.",
    "metadata": {"llm_rerank_score": 9},
}
BEACON = {
    "project": "demo",
    "id": "beacon",
    "content": "Журналы Beacon хранили на диске.",
    "metadata": {"event_role": "trace"},
}


@pytest.mark.parametrize(
    "query,first,other",
    [
        (COMPOUND, ATLAS, BEACON),
        (
            "Which Atlas backups succeeded and which Beacon tests passed?",
            {**ATLAS, "content": "Atlas backups succeeded yesterday."},
            {**BEACON, "content": "Beacon tests passed yesterday."},
        ),
    ],
)
def test_history_can_fill_a_missing_part_without_model_grades(query, first, other):
    first = {**first, "metadata": {}}
    deps = dependencies(([first, other], 2), first)
    req = Request(query=query, project="demo", detail="full")
    response = asyncio.run(MemorySearchService(deps).execute(req))
    assert response["retrieval"]["history_retry"]["status"] == "selected"
    assert response["answerability"]["signals"]["parts"]["positions"] == [1, 2]
    primary, retry_call = deps.federated_search.await_args_list
    assert primary.args == retry_call.args == (query, "demo")
    assert not primary.kwargs["include_historical"]
    assert retry_call.kwargs["include_historical"]
    assert not retry_call.kwargs["include_global"]
    assert req.history_scope is None


def test_weak_partial_page_with_high_grade_still_needs_the_other_clause():
    first = {**ATLAS, "content": ATLAS["content"] + " Сервис Beacon включён."}
    deps = dependencies(([first, BEACON], 2), first)
    req = Request(query=COMPOUND)
    original = retry.evaluate(req, [first])
    assert original["status"] == "weak"
    assert original["signals"]["parts"]["positions"] == [1, None]
    result, info = asyncio.run(
        retry.search_with_history(deps, req, "demo", {}, time.perf_counter())
    )
    assert result == ([first, BEACON], 2)
    assert info["status"] == "selected"


@pytest.mark.parametrize(
    "last_position,expected", [(4, "selected"), (7, "selected"), (8, "unchanged")]
)
def test_missing_subjects_can_be_proved_by_visible_clause_citations(
    last_position, expected
):
    tasks = [f"TASK-{n}" for n in range(800, 804)]
    query = " ".join(f"Which backups succeeded for {task}?" for task in tasks)
    req = Request(query=query, project="demo", detail="full", limit=10)
    rows = [
        {
            "id": task,
            "project": "demo",
            "content": f"The backups succeeded for {task} at 18:00.",
        }
        for task in tasks
    ]
    rows[3:3] = [{**PRIMARY, "id": f"other-{i}"} for i in range(last_position - 4)]
    assert retry.evaluate(req, rows[:1])["reason"] == "missing_named_subjects"
    assert retry.evaluate(req, rows)["signals"]["parts"]["positions"] == [
        1,
        2,
        3,
        last_position,
    ]
    deps = dependencies((rows, len(rows)), rows[0])
    response = asyncio.run(MemorySearchService(deps).execute(req))
    assert response["retrieval"]["history_retry"]["status"] == expected
    assert len(response["memories"]) == (len(rows) if expected == "selected" else 1)
    primary, retry_call = deps.federated_search.await_args_list
    assert not primary.kwargs["include_historical"]
    assert retry_call.kwargs["include_historical"]


def test_tail_references_count_only_inside_the_cited_span():
    query = (
        "Which backups succeeded for TASK-800? Which backups succeeded for TASK-801?"
    )
    statement = "The backups succeeded for TASK-800 at 18:00."
    other = {**PRIMARY, "content": statement + " Related issue: TASK-801."}
    rows = [PRIMARY] * 3 + [other]
    evidence = retry.evaluate(Request(query=query), rows)
    assert evidence["signals"]["parts"]["positions"] == [4, None]
    assert retry._support(query, rows, evidence) == ({"task-800"}, 0, 0)


@pytest.mark.parametrize(
    "content,expected",
    [
        (
            "demo hybrid session record:\ndone: Журналы Beacon хранили на диске.",
            "selected",
        ),
        ("Документация про журналы Beacon.", "unchanged"),
    ],
)
def test_unanchored_question_needs_a_direct_assertion(content, expected):
    row = {**BEACON, "content": content, "metadata": {"llm_rerank_score": 10}}
    deps = dependencies(([row], 1))
    req = Request(query="Где хранили журналы Beacon?")
    result, info = asyncio.run(
        retry.search_with_history(deps, req, "demo", {}, time.perf_counter())
    )
    assert info["status"] == expected
    assert result == ([row if expected == "selected" else PRIMARY], 1)


@pytest.mark.parametrize(
    "rows",
    [
        [BEACON],
        [ATLAS, {**BEACON, "content": "Журналы Beacon."}],
        [ATLAS, {**BEACON, "no_direct_answer": True}],
        [ATLAS, {**BEACON, "reviewed_relevance": True}],
        [ATLAS, {**BEACON, "metadata": {"llm_rerank_score": 2}}],
        [ATLAS, {**BEACON, "metadata": {"project": "other"}}],
        [ATLAS, {**BEACON, "metadata": {"possible_conflict": True}}],
        [ATLAS, {**BEACON, "observed_at": "2999-01-01T00:00:00Z"}],
    ],
)
def test_partial_history_requires_strictly_more_supported_parts(rows):
    deps = dependencies((rows, len(rows)), ATLAS)
    result, info = asyncio.run(
        retry.search_with_history(
            deps, Request(query=COMPOUND), "demo", {}, time.perf_counter()
        )
    )
    assert result == ([ATLAS], 1)
    assert info["status"] == "unchanged"
    assert deps.federated_search.await_count == 2


def test_complete_evidence_does_not_need_a_model_score_or_retry():
    rows = [{**ATLAS, "metadata": {}}, BEACON]
    deps = dependencies(None)
    deps.federated_search.side_effect = [(rows, 2)]
    result, info = asyncio.run(
        retry.search_with_history(
            deps, Request(query=COMPOUND), "demo", {}, time.perf_counter()
        )
    )
    assert result == (rows, 2)
    assert info is None and deps.federated_search.await_count == 1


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
