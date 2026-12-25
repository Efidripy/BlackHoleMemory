"""Date, history and version intent on ranked candidate pools and API fallbacks."""

import asyncio
from copy import deepcopy
from datetime import date, datetime, timezone

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.memory_search_service import (
    MemorySearchDependencies,
    MemorySearchService,
)
from blackholememory.retrieval_confidence import assess_answerability
from blackholememory.retrieval_time import (
    assess_time,
    compact_time_evidence,
    parse_time,
    rank_temporal,
    time_query,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
OLD = "2024-01-03T09:00:00Z"
NEW = "2025-03-01T10:00:00Z"


def record(identity, content="Gateway API configured", observed=None, **meta):
    return {
        "id": identity,
        "content": content,
        "score": 0.93,
        "metadata": {
            "project": "demo",
            "observed_at": observed,
            "observed_at_source": "explicit",
            **meta,
        },
    }


def ids(query, rows, **kwargs):
    return [r["id"] for r in rank_temporal(query, rows, now=NOW, **kwargs)]


@pytest.mark.parametrize(
    "query,kind",
    [
        ("Что сейчас с API?", "current"),
        ("Как стало с Gateway?", "current"),
        ("What is the current state of Gateway?", "current"),
        ("Как было с API?", "past"),
        ("Что раньше использовал API?", "past"),
        ("What was the Gateway configuration?", "past"),
        ("Что изменили в Gateway?", "transition"),
        ("Что поменялось в Gateway?", "transition"),
        ("Почему изменили Gateway?", "reason"),
        ("Why did Gateway change?", "reason"),
        ("Как было и как стало с API?", "comparison"),
        ("Gateway before and after", "comparison"),
        ("Compare Gateway v1.2 and v1.20", "comparison"),
        ("Что нового в релизе 2.1.1?", "version"),
        ("Что было в API 03.01.2024?", "date"),
        ("Gateway по состоянию на 2024-01-03", "as_of"),
    ],
)
def test_intent(query, kind):
    assert parse_time(query).intent == kind


@pytest.mark.parametrize(
    "query",
    [
        "Gateway current_revision_id",
        "host 1.2.3.4:8000",
        "version 1.2.3.4",
        "Gateway 2024-02-31",
        "red 4.1",
        "Gateway v1",
        "ordinary query",
        "Почему нельзя открыть проект с несохраненными изменениями?",
        "x" * 1025,
    ],
)
def test_no_false_temporal_intent(query):
    pool = [record("a"), record("b")]
    assert parse_time(query) is None
    assert rank_temporal(query, pool) is pool


@pytest.mark.parametrize(
    "day",
    ["2024-01-03", "03.01.2024", "3 января 2024", "3 January 2024", "January 3, 2024"],
)
def test_explicit_day_accepts_trusted_observation_in_utc(day):
    q = "Gateway " + day
    assert parse_time(q).dates == (date(2024, 1, 3),)
    rows = [
        record("no", observed=NEW),
        record("hit", observed="2024-01-04T01:10:00+02:00"),
    ]
    result = rank_temporal(q, rows, now=NOW)
    assert result[0]["id"] == "hit"
    evidence = compact_time_evidence(result[0]["metadata"])
    assert evidence == {
        "intent": "date",
        "basis": "observed_at",
        "at": "2024-01-03T23:10:00+00:00",
    }


def test_order_before_now_comparison_and_immutability():
    rows = [
        record("a", observed=OLD, updated_at="2025-09-10T00:00:00Z"),
        record("b", observed=NEW),
        record("wrong-topic", "Zoo", observed="2025-11-02T00:00:00Z"),
    ]
    before = deepcopy(rows)
    assert ids("Gateway сейчас", rows) == ["b", "a", "wrong-topic"]
    assert ids("Gateway раньше", rows[::-1]) == ["a", "wrong-topic", "b"]
    assert ids("Gateway раньше и сейчас", rows[::-1]) == ["a", "b", "wrong-topic"]
    assert rows == before
    one = rank_temporal("Gateway раньше", rows)[:1]
    assert assess_time(Request(query="Gateway раньше"), one)["signals"]["time_evidence"]


def test_structured_as_of_beats_language_and_edit_timestamp_is_not_evidence():
    rows = [record("a", observed=NEW), record("b", observed=OLD)]
    req = Request(query="Gateway по состоянию на 2023-01-02", as_of=NEW)
    assert assess_time(req, rows) == assess_answerability(req.query, rows)
    rows = [
        record("edit", updated_at=NEW, created_at=NEW),
        record("real", observed=OLD),
    ]
    assert ids("Gateway сейчас", rows)[0] == "real"
    assert (
        assess_time(Request(query="Gateway раньше"), rows[:1])["reason"]
        == "history_not_found"
    )


def test_temporal_rank_miss_preserves_an_open_conflict():
    rows = [
        record("old", "Booking rule used previously: manual approval.", OLD,
               open_temporal_conflict=True),
        record("new", "Booking rule used previously: automatic approval.", NEW),
    ]
    result = assess_time(Request(query="What was the booking rule previously?"), rows)
    assert result["status"] == "weak"
    assert result["reason"] == "open_temporal_conflict"
    assert result["signals"]["open_temporal_conflict"] is True


@pytest.mark.parametrize(
    "bad",
    [
        {"observed_at_source": "transaction-clock"},
        {"observed_at_source": "legacy-unknown"},
        {"lifecycle": "draft"},
        {"lifecycle": "archived"},
        {"archived_at": NEW},
        {"observed_at_source": "unknown"},
        {"valid_to": OLD},
        {"valid_from": "2027-01-01T01:00:00Z"},
        {"valid_from": "bad"},
    ],
)
def test_no_promotions_for_unsupported_or_stale_current_facts(bad):
    rows = [record("wrong", "Gateway", NEW, **bad), record("ok", "Gateway", OLD)]
    assert ids("Gateway now", rows)[0] == "ok"


def test_vector_ranking_ignores_provider_top_level_fields():
    rows = [
        {
            **record("stale", "Gateway", OLD),
            "observed_at": "2025-12-01T00:00:00Z",
            "title": "Gateway v2.9.9",
        },
        record("real", "Gateway", NEW),
    ]
    assert ids("Gateway now", rows, hydrated=True)[0] == "real"
    assert (
        "time_evidence"
        not in rank_temporal("Gateway v2.9.9", rows, hydrated=True)[0]["metadata"]
    )


def test_asof_respects_observation_and_half_open_validity():
    rows = [
        record("expired", observed=OLD, valid_to="2024-01-04T00:00:00Z"),
        record("learned_later", observed=NEW, valid_from=OLD),
        record("earlier", "Gateway was active", OLD, valid_from="2024-01-03T00:00:00Z"),
    ]
    assert ids("Gateway as of 2024-01-04", rows)[0] == "earlier"
    assert (
        assess_time(Request(query="Gateway as of 2024-01-04"), rows[:2])["reason"]
        == "date_not_found"
    )


def test_version_and_calendar_markers_require_topic_not_question_appendix_or_ip():
    rows = [
        record("ip", "Gateway 1.2.3.4"),
        record("partial", "Gateway v1.2.30"),
        record("appendix", "Gateway v1.7.7\nВопросы: Gateway v1.2.3?"),
        record("english", "Gateway v1.7.7\nQuestions: Gateway v1.2.3?"),
        record("other", "Data v1.2.3"),
        record("ok", "Gateway 1.2.3"),
    ]
    assert ids("Gateway v1.2.3", rows)[0] == "ok"
    assert (
        assess_time(Request(query="Gateway v1.2.3"), rows[:-1])["reason"]
        == "version_not_found"
    )
    assert (
        ids(
            "Дата протокола 2024-01-03",
            [record("x"), record("y", "Протокол от 3 января 2024")],
        )[0]
        == "y"
    )
    assert ids("Что нового в релизе 1.2.3?", rows[-2:])[0] == "other"


def test_explicit_filters_override_natural_language_before_merging_projects():
    request = Request(query="Gateway now", as_of=OLD)
    rows = [record("first", observed=OLD), record("second", observed=NEW)]
    assert ids(time_query(request), rows) == ["first", "second"]
    assert "time_intent" not in assess_time(request, rows)["signals"]


def test_compare_version_evidence_cannot_cross_projects_or_collapse_into_one_partial_result():
    query = "Compare Gateway v1.2 and v1.20"
    rows = [record("a", "Gateway v1.20"), record("b", "Gateway v1.2")]
    assert ids(query, rows) == ["b", "a"]
    assert assess_time(Request(query=query), rows)["status"] == "weak"
    assert (
        assess_time(Request(query=query), rows[:1])["reason"] == "incomplete_comparison"
    )
    rows[0]["metadata"]["project"] = "another"
    assert assess_time(Request(query=query), rows)["reason"] == "incomplete_comparison"


def test_one_unqualified_change_does_not_prove_both_sides():
    query = "Как было и как стало с Gateway?"
    assert (
        assess_time(Request(query=query), [record("x", "Gateway изменили.")])["reason"]
        == "incomplete_comparison"
    )
    rows = [record("y", "Gateway раньше был выключен, сейчас включен.")]
    assert assess_time(Request(query=query), rows)["signals"]["time_evidence"]


def test_change_reason_prioritizes_explanation_not_edit_time():
    rows = [
        record("new", "Gateway changed", NEW),
        record("why", "Gateway changed because the prior protocol failed.", OLD),
    ]
    assert ids("Why did Gateway change?", rows)[0] == "why"
    assert (
        assess_time(Request(query="Why did Gateway change?"), rows[:1])["status"]
        != "confident"
    )


def test_compact_evidence_is_allowlisted():
    assert not compact_time_evidence(
        {"time_evidence": {"basis": "anything", "intent": "past"}}
    )
    assert not compact_time_evidence(
        {"time_evidence": {"basis": "valid_to", "intent": "past", "at": "unknown"}}
    )
    safe = compact_time_evidence(
        {
            "time_evidence": {
                "basis": "version_mention",
                "intent": "version",
                "raw_query": "do not copy",
            }
        }
    )
    assert safe == {"basis": "version_mention", "intent": "version"}


@pytest.mark.parametrize("mode", ["normal", "empty", "grace"])
def test_search_service_withholds_unseen_version_and_does_not_widen_scope(mode):
    rows = [record("x", "Gateway v1.2.34")]

    async def federated(*args, **kwargs):
        assert not kwargs["include_archived"] and not kwargs["include_historical"]
        if mode == "grace":
            raise TimeoutError
        return ([], 0) if mode == "empty" else (rows, len(rows))

    async def advanced(request):
        return {"memories": rows}

    deps = MemorySearchDependencies(
        ensure_provider_warmup_ready=lambda: asyncio.sleep(0),
        effective_search_project=lambda p: p,
        federated_search=federated,
        advanced_search=advanced,
        serialize_vector_hit=lambda row: row,
        emit_memory_pulses=lambda _: None,
        is_fallback_grace_error=lambda exc: isinstance(exc, TimeoutError),
        fallback_grace_memories_response=lambda *args, **kwargs: {"memories": rows},
        local_collection_name=lambda p: p,
        global_collection_name=lambda: "global",
    )
    request = Request(query="Gateway v1.2.3", project="demo", abstain=True)
    response = asyncio.run(MemorySearchService(deps).execute(request))
    assert response["memories"] == []
    assert response["answerability"]["reason"] == "version_not_found"
