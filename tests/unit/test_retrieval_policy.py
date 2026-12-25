"""Compatibility and scope checks across the complete search service."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.memory_search_service import MemorySearchService
from blackholememory.retrieval_parts import split_parts
from blackholememory.memory_search_compact import compact_search_response
from blackholememory.retrieval_policy import (
    complement,
    evaluate,
    historical_question,
    plan_scope,
)


@pytest.mark.parametrize(
    "query",
    [
        "Как было с очередью раньше?",
        "Почему заменили обработчик?",
        "Кто был ответственным за завершение миграции?",
        "Куда отнесли настройки во время аудита?",
        "Как определяли работоспособность очереди?",
        "Что решили в сентябре?",
        "How did we configure the queue?",
        "Which provider was used in June?",
        "What was the old default?",
    ],
)
def test_past_request_is_local_and_nonmutating(query):
    original = Request(query=query, project="demo")
    request, history, inferred = plan_scope(original)
    assert history.include_historical and inferred
    assert not original.include_historical and original.history_scope is None
    assert request.project == "demo" and request.history_scope == "all"
    assert not request.include_archived and not request.include_logs


@pytest.mark.parametrize(
    "query",
    [
        "Was the south tunnel on the Wisprail walk open to hikers during the 2020 festival?",
        "Which subsystem was removed from Kilnbook in 2020 and which release brought it back in 2023?",
        "Who edited Quarry Songs when it launched in 2008 and who took over in 2012?",
        "Какой формат снимков «Резец» перестал поддерживать в 2022 году и когда его вернули?",
        "Why was no blue thread sold at the 1996 Lowglen fair?",
    ],
)
def test_calendar_year_event_questions_enable_history_scope(query):
    original = Request(query=query, project="demo")
    assert historical_question(query)
    request, history, inferred = plan_scope(original)
    assert inferred and history.include_historical and request.history_scope == "all"


@pytest.mark.parametrize(
    "query",
    [
        "Очистить историю браузера",
        "Как проверить версию v1.2.3?",
        "Сейчас какой сервер?",
        "Какие были и остаются актуальными?",
        "How to view the history panel?",
        "How can I see my previous_invoice_id?",
    ],
)
def test_current_queries_do_not_open_history(query):
    assert not historical_question(query)


def test_conditional_and_purpose_are_not_separate_historical_requests():
    assert not historical_question("What is used to configure Orion?")
    assert not split_parts("Если сервер не отвечает, что делать?")
    assert not split_parts("If the service stops, how do I restart it?")
    assert len(split_parts("Где журнал сервера и на какой диск пишутся копии?")) == 2
    assert not historical_question("Как был настроен шлюз и где найти журнал?")
    assert historical_question("Как был настроен шлюз в марте и где найти журнал?")
    assert historical_question(
        "After the client was updated, what was the default timeout?"
    )
    assert not split_parts("When the client was updated, what was the default timeout?")


@pytest.mark.parametrize(
    "kw",
    [
        {"history_scope": "current"},
        {"include_historical": False},
        {"freshness_days": 7},
        {"as_of": "2025-01-02T00:00:00Z"},
        {"valid_from": "2024-06-01T00:00:00Z"},
        {"include_temporal_unknown": True},
        {"projects": ["demo", "other"]},
        {"include_logs": True},
        {"include_archived": True},
    ],
)
def test_explicit_bounds_override_language(kw):
    original = Request(query="Что было раньше?", **kw)
    request, history, inferred = plan_scope(original)
    assert request is original and not inferred and not history.include_historical


@pytest.mark.parametrize("mode", ["normal", "empty", "grace"])
@pytest.mark.parametrize("detail", ["compact", "full"])
def test_service_passes_same_history_through_all_paths(mode, detail):
    async def federated(query, project, **kwargs):
        assert project == "demo" and kwargs["include_historical"]
        assert not kwargs["include_global"] and not kwargs["include_logs"]
        assert not kwargs["include_archived"] and kwargs["files"] == ["a.py"]
        if mode == "grace":
            raise TimeoutError
        if mode == "empty":
            return [], 0
        return [{"content": "Gateway раньше работал по TCP."}], 1

    async def advanced(request):
        assert request.history_scope == "all"
        return {"memories": []}

    def fallback(*args, **kwargs):
        assert kwargs["include_historical"] and kwargs["project"] == "demo"
        assert not kwargs["include_logs"] and not kwargs["include_archived"]
        return {"memories": []}

    deps = SimpleNamespace(
        ensure_provider_warmup_ready=lambda: asyncio.sleep(0),
        effective_search_project=lambda p: p,
        federated_search=federated,
        advanced_search=advanced,
        serialize_vector_hit=lambda row: row,
        emit_memory_pulses=lambda _: None,
        is_fallback_grace_error=lambda exc: isinstance(exc, TimeoutError),
        run_fallback_read=asyncio.to_thread,
        fallback_grace_memories_response=fallback,
        local_collection_name=lambda p: p,
        global_collection_name=lambda: "global",
    )
    req = Request(
        query="Как было с Gateway?", project="demo", detail=detail, files=["a.py"]
    )
    result = asyncio.run(MemorySearchService(deps).execute(req))
    assert result["retrieval"]["history"] == {"scope": "all", "inferred": True}
    assert not req.include_historical


def hit(key, text, project="demo"):
    return {
        "id": key,
        "content": text,
        "score": 0.92,
        "metadata": {
            "source_id": key,
            "project": project,
            "semantic_rank": 1,
            "lexical_rank": 1,
        },
    }


def test_compound_extension_is_bounded_scoped_and_cannot_reuse_scores():
    query = "Where are server logs? How to restore database backups?"
    first = hit("a", "Server logs in folder A.")
    second = hit("b", "Database backup recovery uses the snapshot.")
    foreign = hit("bad", second["content"], "foreign")
    records = [first, hit("n", "Unrelated note"), hit("u", "Other")]
    calls = []

    async def search(part, project, **kw):
        assert not kw["include_global"] and not kw["include_rerank"]
        assert not kw["include_graph_expansion"] and kw["files"] == ["demo.py"]
        assert project == "demo" and kw["include_historical"] is False
        calls.append(part)
        return [foreign, second, first], 3

    result = asyncio.run(
        complement(
            query,
            "demo",
            records,
            {"files": ["demo.py"], "include_historical": False},
            search,
            time.perf_counter(),
        )
    )
    assert calls == ["How to restore database backups"]
    assert [r["id"] for r in result] == ["a", "b", "n", "u"]
    assert "semantic_rank" not in result[1]["metadata"] and result[1]["score"] == 0
    assert second["metadata"]["semantic_rank"] == 1
    assert evaluate(Request(query=query), result)["signals"]["parts"]["covered"] == 2
    one = evaluate(Request(query=query), [first])
    assert (
        one["status"] != "confident" and one["signals"]["parts"]["status"] == "partial"
    )


def test_unavailable_clause_preserves_results_and_reported_positions():
    async def unavailable(*args, **kwargs):
        raise TimeoutError

    query = "Server logs? Database recovery?"
    rows = [hit("a", "Server logs.")]
    actual = asyncio.run(
        complement(query, "demo", rows, {}, unavailable, time.perf_counter())
    )
    assert actual == rows
    assert evaluate(Request(query=query), actual)["signals"]["parts"]["positions"] == [
        1,
        None,
    ]


def test_compact_excerpt_prefers_fact_over_synonym_appendix():
    text = "Set the output directory using config.\nSynonyms: choose logs folder"
    compact = compact_search_response(
        {"query": "choose logs folder", "memories": [hit("a", text)]}
    )
    assert compact["memories"][0]["snippet"] == "Set the output directory using config."


def test_leading_prompt_does_not_consume_the_body():
    text = "Вопросы: Как устроен кэш?\nИсточником данных служит SQLite."
    compact = compact_search_response({"query": "кэш", "memories": [hit("a", text)]})
    assert compact["memories"][0]["snippet"] == "Источником данных служит SQLite."


def test_long_question_distinguishes_matching_sections_from_verified_coverage():
    query = "Зачем в AL-83 изменили работу драйверов? Какой предел ожидания добавили в AL-97?"
    rows = [
        hit("x", "AL-83: the driver lifecycle is now serialized."),
        hit("y", "AL-97: timeout is bounded to 30s."),
    ]
    parts = evaluate(Request(query=query), rows)["signals"]["parts"]
    assert parts["candidate_positions"] == [1, 2]
    assert parts["status"] == "context_only" and parts["covered"] == 0
    rows[1]["metadata"]["project"] = "elsewhere"
    parts = evaluate(Request(query=query), rows)["signals"]["parts"]
    assert parts["candidate_positions"] == [1, None]


def test_clause_context_does_not_inflate_coverage_or_replace_direct_answers():
    query = "Where are server logs? How to verify database backups across all regional deployments?"
    first = hit("a", "Server logs in folder A.")
    context = hit("b", "Database backups use an encrypted archive.")
    irrelevant = hit("c", "Unrelated.")

    async def lookup(*args, **kwargs):
        return [context], 1

    rows = [first, irrelevant]
    ranked = asyncio.run(
        complement(query, "demo", rows, {}, lookup, time.perf_counter())
    )
    assert [r["id"] for r in ranked] == ["a", "c", "b"]
    assert (
        evaluate(Request(query=query), ranked)["signals"]["parts"]["status"]
        == "partial"
    )
    rejected = {**context, "metadata": {**context["metadata"], "llm_rerank_score": 0}}
    rows = [first, irrelevant, hit("d", "Other."), rejected]
    assert (
        asyncio.run(complement(query, "demo", rows, {}, lookup, time.perf_counter()))
        == rows
    )


def test_dated_decision_is_distinct_from_last_edit_and_unrelated_month():
    query = "What was the Orion scheduler contract in August?"
    row = hit("r", "Decision: Orion scheduler contract uses local queues by default.")
    row["metadata"]["raw_title"] = "2024-08-03 scheduler decision"
    row["metadata"]["updated_at"] = "2024-09-04T03:00:00Z"
    assert evaluate(Request(query=query), [row])["signals"]["time_evidence"]
    result = evaluate(Request(query=query.replace("August", "September")), [row])
    assert result["reason"] == "history_not_found"


def test_empty_history_flag_and_explicit_scope_have_distinct_meaning():
    query = "Почему заменили базу данных?"
    assert plan_scope(Request(query=query, include_historical=None))[2]
    for scope in ("current", "recent", "all"):
        req = Request(query=query, history_scope=scope, include_historical=True)
        planned, resolved, inferred = plan_scope(req)
        assert planned is req and resolved.scope == scope and not inferred


def test_missing_subquery_budget_does_not_start_additional_requests():
    async def forbidden(*args, **kwargs):
        pytest.fail("No search should start after the deadline")

    record = hit("a", "Service restart.")
    query = "How to restart a service? Where are database backups?"
    assert asyncio.run(
        complement(query, "demo", [record], {}, forbidden, time.perf_counter() - 20)
    ) == [record]


def test_slow_clause_does_not_discard_successful_sibling(monkeypatch):
    from blackholememory import retrieval_policy as policy

    monkeypatch.setattr(policy, "_CLAUSE_BUDGET", 0.04)
    first = hit("a", "Completely unrelated note.")
    second = hit("b", "Database backups use snapshot recovery.")
    cancelled = []

    async def lookup(part, *args, **kwargs):
        if "logs" in part:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)
        return [second], 1

    query = "Where are server logs? How to restore database backups?"
    result = asyncio.run(
        complement(query, "demo", [first], {}, lookup, time.perf_counter())
    )
    assert cancelled == [True]
    assert [row["id"] for row in result] == ["a", "b"]


def test_merge_protects_two_different_context_slots():
    from blackholememory.retrieval_policy import merge_parts

    query = "How do I restore regional backups for all production deployments? Where are additional server logs for the engineering teams?"
    hits = [hit("x", "Overview."), hit("y", "Unrelated."), hit("z", "Unrelated.")]
    left = hit("a", "Use the backup recovery tool.")
    right = hit("b", "Server logs in directory B.")
    batches = dict(zip(split_parts(query), [[left], [right]], strict=True))
    result = merge_parts(query, "demo", hits, batches)
    assert {row["id"] for row in result[:3]} == {"x", "a", "b"}
    assert len(result) == len({row["id"] for row in result}) == 5


def test_short_page_rejects_unrelated_clause_results():
    from blackholememory.retrieval_policy import merge_parts

    query = "Server logs? Database recovery?"
    hits = [hit("x", "Overview.")]
    other = hit("bad", "Completely unrelated.")
    assert merge_parts(query, "demo", hits, {"Server logs": [other]}) == hits


def test_absent_compound_name_cannot_be_supplied_by_two_words():
    row = hit("r", "Atlas and North are separate backup systems.")
    row["metadata"]["llm_rerank_score"] = 10
    result = evaluate(Request(query="Где хранятся копии Atlas-North?"), [row])
    assert result["reason"] == "missing_named_subjects"


def test_existing_coverage_does_not_spend_clause_budget():
    async def forbidden(*args, **kwargs):
        pytest.fail("No additional retrieval needed")

    rows = [
        hit("a", "Server logs in folder A."),
        hit("b", "Unrelated."),
        hit("c", "Unrelated."),
        hit("d", "Backup recovery for the database."),
    ]
    query = "Where are server logs? How to restore database backups?"
    result = asyncio.run(
        complement(query, "demo", rows, {}, forbidden, time.perf_counter())
    )
    assert result[1]["id"] == "d"


def test_parent_cancellation_observes_late_provider_failure(monkeypatch):
    from blackholememory import app_core_fallback as fallback

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        observed = asyncio.Event()

        async def late(*args):
            started.set()
            await release.wait()
            raise ValueError("late provider failure")

        consume = fallback._consume_late_read_worker

        def collect(task):
            consume(task)
            observed.set()

        monkeypatch.setattr(fallback, "_run_bounded_provider_call", late)
        monkeypatch.setattr(fallback, "_consume_late_read_worker", collect)
        task = asyncio.create_task(fallback._run_timed_retrieval_contour("test", None))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        await asyncio.wait_for(observed.wait(), timeout=1)

    asyncio.run(run())


@pytest.mark.parametrize(
    "query",
    [
        "Сколько результатов получили в апреле?",
        "На скольких машинах впервые запускали импорт?",
        "Сколько времени заняло обслуживание 9 сентября?",
        "Какую проверку встроили при выпуске версии 3.2.1?",
        "Какие параметры выбрали в майском эксперименте?",
    ],
)
def test_past_measurement_requires_project_local_scope(query):
    assert historical_question(query)
    req = Request(query=query, project="demo", include_historical=False)
    assert plan_scope(req)[2] is False


@pytest.mark.parametrize(
    "query",
    [
        "Сколько места сейчас нужно для июньской версии?",
        "Где найти журнал при обновлении клиента?",
        "Как посмотреть журнал за 6 мая?",
        "Какой канал выбрать при выпуске новой версии?",
        "Как настроить сервер в релизе 2.4.0?",
    ],
)
def test_event_noun_or_future_instruction_is_not_a_past_action(query):
    assert not historical_question(query)


def test_abstention_removes_coordinates_of_hidden_passages():
    from blackholememory.memory_search_compact import apply_abstain

    parts = {
        "total": 2,
        "covered": 1,
        "positions": [1, None],
        "candidate_positions": [1, 2],
        "located": 2,
        "status": "partial",
    }
    decision = {
        "status": "none",
        "reason": "missing_named_subjects",
        "signals": {"parts": parts, "top_score": 0.6},
    }
    response = {
        "memories": [hit("x", "Logs."), hit("y", "Database.")],
        "answerability": decision,
    }
    shown = apply_abstain(
        response.copy(), Request(query="Logs? Database?", abstain=False)
    )
    assert shown["answerability"]["signals"]["parts"] is parts
    hidden = apply_abstain(response, Request(query="Logs? Database?", abstain=True))
    assert not hidden["memories"] and len(hidden["weak_matches"]) == 2
    assert hidden["answerability"]["signals"]["parts"] == {
        "total": 2,
        "covered": 0,
        "positions": [None, None],
        "status": "unsupported",
    }
    assert hidden["answerability"]["signals"]["top_score"] == 0.6
    assert decision["signals"]["parts"]["covered"] == 1


def test_named_policy_with_digits_needs_an_exact_record():
    query = "Сколько дней действует политика закрытия очереди Nightwind65?"
    other = hit("r", "Политика закрытия очереди Nightwind64 действует 30 дней.")
    other["metadata"]["llm_rerank_score"] = 10
    assert evaluate(Request(query=query), [other])["reason"] == "missing_named_subjects"
    correct = hit("s", "Политика закрытия очереди Nightwind65 действует 7 дней.")
    assert evaluate(Request(query=query), [correct])["status"] != "none"


def test_release_comparison_needs_each_measurement_in_its_own_scope():
    query = "Сколько строк осталось в лаунчере к выпуску 4.1.0 и сколько строк в модуле приложения к выпуску 4.2.0?"
    left = hit("left", "Release v4.1.0 shipped. The launcher now has 910 lines.")
    right = hit("right", "Release v4.2.0 shipped. The app module now has 720 lines.")
    request = Request(query=query)
    result = evaluate(request, [left, right])
    assert result["signals"]["parts"]["positions"] == [1, 2]
    assert result["signals"]["time_evidence"] and result["status"] == "weak"
    assert evaluate(request, [left])["reason"] == "incomplete_comparison"
    right["metadata"]["project"] = "other"
    assert evaluate(request, [left, right])["status"] == "none"


@pytest.mark.parametrize(
    "query",
    [
        "Из чего в мае решили получать список компонентов?",
        "Какие метрики показывал отчёт 12 января?",
        "Как обошлись с дубликатами в отчёте от 3 февраля?",
        "Содержала ли проверка от 14 марта примеры запросов?",
        "Что должен делать сервис согласно проверке от 7 августа?",
        "Какой механизм сохранял данные при выпуске версии 1.4?",
        "Какие файлы оставили без изменений, когда вынесли настройки?",
    ],
)
def test_dated_action_can_recover_history_but_never_override_caller(query):
    original = Request(query=query, project="demo")
    planned, history, inferred = plan_scope(original)
    assert inferred and history.include_historical
    assert planned.project == original.project and not planned.include_archived
    for explicit in (
        {"history_scope": "current"},
        {"include_historical": False},
        {"freshness_days": 7},
    ):
        scoped = Request(query=query, project="demo", **explicit)
        assert plan_scope(scoped)[0] is scoped and not plan_scope(scoped)[2]


@pytest.mark.parametrize(
    "query",
    [
        "Какой журнал выбрать для обновления от 14 мая?",
        "Как сделать новый канал при выпуске?",
        "Как сейчас работает служба согласно отчёту от 7 августа?",
        "Где смотреть сводку, когда добавили проверку?",
        "Какие параметры выбрать для будущего запуска в декабре 2030?",
        "Нужен ли каталог для экспорта в следующем месяце?",
        "Где найти файл review_12_августа.md?",
    ],
)
def test_date_or_unanchored_subordinate_action_is_not_history(query):
    assert not historical_question(query)


def test_calendar_reference_does_not_override_real_intent():
    assert historical_question("Почему раньше решили отложить выпуск на завтра?")
    assert historical_question("What was originally planned for next week?")
    assert not historical_question("Как открыть файл по результатам аудита от 7 августа?")
