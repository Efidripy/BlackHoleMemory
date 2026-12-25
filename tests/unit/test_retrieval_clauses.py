"""Compound search should leave separate evidence and bounded, content-free diagnostics."""

import asyncio
import json
import time

from blackholememory.memory_search_compact import apply_abstain
from blackholememory.api_models import MemoryAdvancedSearchRequest
from blackholememory.retrieval_clauses import (
    reserve_candidates,
    restore_complements,
    supported_pair,
)
from blackholememory.retrieval_parts import split_parts
from blackholememory.retrieval_policy import lookup_parts, merge_parts
from blackholememory.retrieval_query_plan import (
    build_retrieval_query_plan,
    rank_receipt,
    source_positions,
)

QUERY = "Where are Orion-102 gateway logs? How to restore Atlas-803 database backups?"


def hit(key, text, **metadata):
    return {
        "id": key,
        "content": text,
        "score": 0.79,
        "metadata": {
            "source_id": key,
            "project": "demo",
            "semantic_rank": 1,
            "lexical_rank": 2,
            **metadata,
        },
    }


def sources(**kw):
    return [
        hit("a", "Orion-102 gateway logs are stored in the support directory.", **kw),
        hit("b", "Restore Atlas-803 database backups from a daily snapshot.", **kw),
    ]


def test_reserve_two_sources_in_large_pool_preserves_scope():
    a, b = sources()
    unrelated = [hit(str(i), "Service dashboard") for i in range(20)]
    foreign = hit("foreign", a["content"], project="other")
    rows = [unrelated[0], foreign, *unrelated[1:], a, b]
    ranked = reserve_candidates(QUERY, "demo", rows)
    assert ranked[:4] == [rows[0], foreign, a, b]
    assert set(map(id, ranked)) == set(map(id, rows))
    assert reserve_candidates("Gateway logs", "demo", rows) is rows
    assert reserve_candidates(QUERY, "demo", ranked) == ranked


def test_checkpoint_cap_exception_only_for_distinct_direct_answers():
    a, b = sources(llm_rerank_score=9)
    noise = [hit(str(i), "Server maintenance") for i in range(3)]
    before = [a, b, *noise]
    capped = [a, *noise, b]
    assert restore_complements(QUERY, "demo", before, capped)[:2] == [a, b]
    assert restore_complements("Gateway logs", "demo", before, capped) == capped
    b["metadata"]["llm_rerank_score"] = 4
    assert restore_complements(QUERY, "demo", before, capped) == capped
    b["metadata"]["llm_rerank_score"] = 10
    b["content"] = a["content"]
    assert restore_complements(QUERY, "demo", before, capped) == capped


def test_empty_pool_recovered_only_from_actual_clause_support():
    a, b = sources()
    left, right = split_parts(QUERY)
    noise = hit("c", "Unrelated.")
    result = merge_parts(QUERY, "demo", [], {left: [noise, a], right: [b]})
    assert {row["id"] for row in result} == {"a", "b"}
    assert all(
        row["score"] == 0 and "semantic_rank" not in row["metadata"] for row in result
    )
    assert not merge_parts(QUERY, "demo", [], {left: [noise]})
    assert not merge_parts(
        QUERY, "demo", [], {right: [hit("f", b["content"], project="foreign")]}
    )


def test_refusal_second_look_requires_different_sources_and_all_subjects():
    a, b = sources()
    assert supported_pair(QUERY, [a, b])
    assert not supported_pair(QUERY.replace("803", "804"), [a, b])
    assert not supported_pair(
        QUERY, [a, {**b, "content": "Questions: " + b["content"]}]
    )
    assert not supported_pair(QUERY, [a, hit("c", "Next: " + b["content"])])
    for key in ("possible_conflict", "open_temporal_conflict", "no_direct_answer"):
        assert not supported_pair(QUERY, [a, hit("c", b["content"], **{key: True})])
    assert not supported_pair(QUERY, [a, hit("c", b["content"], project="other")])


def test_clause_search_reports_empty_and_timed_out_separately():
    async def search(part, *args, **kw):
        if "Orion" in part:
            raise TimeoutError
        return [], 0

    trace = []
    result = asyncio.run(
        lookup_parts(
            QUERY, "demo", [], {}, search, time.perf_counter(), diagnostics=trace
        )
    )
    assert list(result) == split_parts(QUERY)
    assert [row["status"] for row in trace] == ["timed_out", "completed"]
    assert not merge_parts(QUERY, "demo", [], result)
    assert (
        len(split_parts("Где сохраняются логи и включили ли резервное копирование?"))
        == 2
    )


def test_clause_provider_response_timeout_is_reported_as_timed_out():
    from blackholememory.app_runtime import ResponseTimeout

    async def search(part, *args, **kw):
        raise ResponseTimeout("provider capacity deadline")

    trace = []
    result = asyncio.run(
        lookup_parts(
            QUERY, "demo", [], {}, search, time.perf_counter(), diagnostics=trace
        )
    )

    assert result == {part: [] for part in split_parts(QUERY)}
    assert [row["status"] for row in trace] == ["timed_out", "timed_out"]


def test_only_numeric_ranks_and_known_reasons_are_exposed():
    a, b = sources()
    stages = {
        k: source_positions([a, b])
        for k in ("hybrid", "model_input", "reranked", "filtered", "merged")
    }
    ranks = rank_receipt([b, a], stages, {"secret prompt": [b]})
    ranks[0].update(extra="private", merged="private")
    trace = {
        "schema_version": "bhm.retrieval-contour-trace.v1",
        "source_ranks": ranks,
        "contours": [
            {"name": "rerank", "status": "failed", "reason": "invalid_response"},
            {"name": "rerank", "status": "failed", "reason": "private"},
        ],
        "clause_searches": [
            {"part": 1, "status": "timed_out", "count": 999, "query": "private"}
        ],
    }
    plan = build_retrieval_query_plan(
        requested_limit=2,
        offset=0,
        total_candidates=2,
        returned_hits=[b, a],
        duration_ms=21,
        include_global=False,
        include_graph_expansion=False,
        typed_filter_requested=False,
        temporal_filter_requested=False,
        contour_trace=trace,
    )
    text = json.dumps(plan)
    assert "private" not in text and "secret" not in text and "invalid_response" in text
    by_name = {s["name"]: s for s in plan["stages"]}
    assert by_name["source_ranks"]["rows"][0]["hybrid"] == 2
    assert by_name["source_ranks"]["rows"][0]["clauses"] == [1]
    assert by_name["clause_searches"]["results"][0]["count"] == 8
    response = {
        "memories": [a, b],
        "retrieval": {"query_plan": plan},
        "answerability": {"status": "none"},
    }
    hidden = apply_abstain(
        response, MemoryAdvancedSearchRequest(query=QUERY, abstain=True)
    )
    assert "source_ranks" not in json.dumps(hidden)
    assert "source_ranks" in json.dumps(plan)


def test_introductory_request_is_not_a_separate_question():
    for q in (
        "Подскажи, работает ли резервное копирование?",
        "Проверь, включили ли резервное копирование?",
        "Известно, работает ли шлюз?",
        "Расскажи, насколько вырос объём?",
    ):
        assert not split_parts(q)
    assert len(split_parts("Где сохраняются логи, и работает ли сбор метрик?")) == 2


def test_translated_topics_must_not_substitute_other_named_servers():
    rows = [
        hit("a", "Server logs are stored in the support directory in Chicago."),
        hit("b", "Restore server backup from a daily snapshot in New York."),
    ]
    for city, other in [
        ("«Москва»", "«Тольятти»"),
        ("Москва", "Тольятти"),
        ("«запад 1»", "«восток 2»"),
    ]:
        query = (
            f"Где хранятся логи сервера {city}? Как восстановить бэкап сервера {other}?"
        )
        assert not supported_pair(query, rows)


def test_dependency_below_four_context_hits_still_supplies_evidence():
    from blackholememory.retrieval_policy import evaluate

    a, b = sources()
    a["metadata"].update(semantic_rank=8, lexical_rank=8)
    noise = [
        hit(
            str(i),
            f"Orion-102 gateway logs are not available in location {i}.",
            semantic_rank=i,
            lexical_rank=i,
        )
        for i in range(1, 5)
    ]

    async def lookup(part, *args, **kw):
        return [a, *noise][: kw["limit"]], 5

    batches = asyncio.run(
        lookup_parts(QUERY, "demo", [b], {}, lookup, time.perf_counter())
    )
    result = merge_parts(QUERY, "demo", [b], batches)
    assert {row["id"] for row in result[:2]} == {"a", "b"}
    assert (
        evaluate(MemoryAdvancedSearchRequest(query=QUERY), result)["signals"]["parts"][
            "status"
        ]
        == "complete"
    )


def test_pascal_case_subject_cannot_borrow_a_nearby_product():
    from blackholememory.retrieval_corroboration import (
        missing_identifiers,
        missing_subjects,
    )

    q = "Как настроить BronzeRelay для очереди QuartzWorker?"
    other = hit("r", "QuartzWorker is available. Bronze Relay is a separate task.")
    assert missing_subjects(q, [other])
    assert missing_subjects(
        q, [hit("x", "QuartzWorker and BronzeRelayBeta.\nQuestions: BronzeRelay?")]
    )
    actual = hit("s", "BronzeRelay sends jobs to QuartzWorker.")
    assert not missing_subjects(q, [actual])
    assert not missing_identifiers(q, [other] * 5 + [actual])
    assert missing_subjects(q, [other] * 5 + [actual])
    assert not missing_identifiers("BlackHoleMemory", [other])
