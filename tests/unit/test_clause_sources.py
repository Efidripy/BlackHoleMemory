"""Independent subqueries retain their own evidence and scope."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from blackholememory import retrieval_budget as budget
from blackholememory.retrieval_clause_sources import (
    clause_queries,
    protect_pair,
    reference_candidate,
)
from blackholememory.retrieval_parts import split_parts
from blackholememory.retrieval_policy import lookup_parts, review_pool

QUERY = "Which archive retention checks changed in AX-189? Which storage metrics changed in BX-788?"
LEFT, RIGHT = split_parts(QUERY)


def hit(key, content, grade=None, **meta):
    if grade is not None:
        meta["llm_rerank_score"] = grade
    return {
        "id": key,
        "content": content,
        "metadata": {"source_id": key, "project": "demo", **meta},
    }


def test_elliptical_followup_keeps_the_original_evidence_key():
    parts = ["What changed in AX-319", "How many tests passed there"]
    assert clause_queries(parts) == {parts[0]: parts[0], parts[1]: "ax-319 " + parts[1]}
    for other in (
        "What changed in BX-88 there",
        "Why did OtherStore fail there",
        "How many tests passed in staging",
    ):
        assert clause_queries([parts[0], other])[other] == other
    assert clause_queries(["AX-319 and BX-88", parts[1]])[parts[1]] == parts[1]


def test_independent_queries_keep_scope_and_cancellation():
    calls = []

    async def lookup(part, project, **kwargs):
        calls.append((part, project, kwargs))
        return [], 0

    text = "What changed in AX-319? How many tests passed there?"
    filters = {
        "include_historical": True,
        "files": ["storage.py"],
        "include_logs": False,
    }
    batches = asyncio.run(
        lookup_parts(text, "demo", [], filters, lookup, budget.time.perf_counter())
    )
    assert set(batches) == set(split_parts(text))
    assert len(calls) == 2 and calls[1][0].startswith("ax-319 ")
    for _, project, options in calls:
        assert project == "demo" and filters.items() <= options.items()
        assert not any(
            options[name]
            for name in ("include_global", "include_rerank", "include_graph_expansion")
        )

    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            lookup_parts(
                text, "demo", [], filters, cancelled, budget.time.perf_counter()
            )
        )


def test_separate_slots_with_exact_reference_beyond_first_three():
    primary = [hit(str(i), "General architecture overview.") for i in range(5)]
    left = [
        hit("a" + str(i), "AX-189 archive checks changed retention policies.")
        for i in (1, 2)
    ]
    right = hit(
        "b", "BX-788 storage metrics changed the request counter.", semantic_rank=7
    )
    batches = {LEFT: left, RIGHT: primary + [right]}
    saved = deepcopy(batches)
    review = review_pool(QUERY, "demo", primary, batches)
    assert [r["id"] for r in review[3:6]] == ["a1", "b", "a2"]
    assert review[:3] == primary[:3] and review[6:] == primary[3:]
    assert "semantic_rank" not in review[4]["metadata"]
    assert batches == saved


@pytest.mark.parametrize(
    "body",
    [
        "BX-7882 storage metrics changed.",
        "BX-788.2 storage metrics changed.",
        "BX-788.",
        "storage metrics " + "x" * 3977 + " BX-7882",
        "Other task.\nNext: BX-788 storage metrics changed.",
        "Other task.\nQuestions: Which storage metrics changed in BX-788?",
    ],
)
def test_context_requires_real_subject_and_topic(body):
    assert not reference_candidate(RIGHT, hit("b", body, lexical_rank=1))


def test_same_source_id_does_not_transfer_evidence_between_passages():
    left = hit("a", "AX-189 archive retention checks changed in March.", 9)
    original = hit("b", "Unrelated overview.", 8)
    snippet = hit(
        "b",
        "BX-788 storage metrics changed the request counter.",
        semantic_rank=1,
        lexical_rank=1,
    )
    rows = [left, hit("c", "Context"), hit("d", "General overview"), original]
    batches = {LEFT: [left], RIGHT: [snippet]}
    assert protect_pair(QUERY, "demo", rows, batches) == rows
    assert review_pool(QUERY, "demo", rows, batches) == rows


def test_keep_leader_and_protect_a_distinct_direct_source():
    left = hit("a", "AX-189 archive checks changed the retention period.", 9)
    right = hit("b", "BX-788 storage metrics changed the request counter.", 8)
    rows = [left, hit("c", "Context"), hit("d", "General overview"), right]
    saved = deepcopy(rows)
    result = protect_pair(QUERY, "demo", rows, {LEFT: [left], RIGHT: [right]})
    assert result[0] is left and right in result[:3] and rows == saved
    assert set(map(id, result)) == set(map(id, rows))


@pytest.mark.parametrize(
    "meta",
    [
        {"project": "foreign"},
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"reviewed_relevance": True},
        {"valid_to": "2001-01-01T00:00:00Z"},
        {"llm_rerank_score": 0},
        {"llm_rerank_score": 4.6},
        {"llm_rerank_score": True},
    ],
)
def test_subquery_cannot_revive_a_rejected_full_query_source(meta):
    left = hit("a", "AX-189 archive checks changed the retention period.", 9)
    right = hit("b", "BX-788 storage metrics changed the request counter.", 8)
    blocked = deepcopy(right)
    blocked["metadata"].update(meta)
    rows = [left, hit("c", "Context"), hit("d", "General overview"), blocked]
    result = protect_pair(QUERY, "demo", rows, {LEFT: [left], RIGHT: [right]})
    assert result == rows


@pytest.mark.parametrize(
    "age,elapsed,accepted", [(1, 17, True), (4, 18, False), (10, 13, False)]
)
def test_slow_luna_uses_only_remaining_request_time(
    monkeypatch, age, elapsed, accepted
):
    monkeypatch.delenv("BHM_LLM_RERANK_TIMEOUT_S", raising=False)
    now = 100.0
    monkeypatch.setattr(budget, "time", SimpleNamespace(perf_counter=lambda: now))
    rows = [hit("a", "first"), hit("b", "second")]

    async def slow(query, hits):
        nonlocal now
        now += elapsed
        return hits[::-1]

    trace = {}
    result = asyncio.run(
        budget.rerank_in_budget(slow, "query", rows, now - age, diagnostics=trace)
    )
    assert result == (rows[::-1] if accepted else rows)
    assert trace["deadline_ms"] == min(19, budget._RERANK_CUTOFF - age) * 1000
    assert trace["reason"] == ("ranked" if accepted else "deadline")
