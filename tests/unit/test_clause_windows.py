"""Compound answers retain their evidence through review and pagination."""

import asyncio
import time
from copy import deepcopy

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.memory_search_compact import apply_abstain, compact_search_response
from blackholememory.retrieval_parts import assess_parts, split_parts
from blackholememory.retrieval_policy import (
    evaluate,
    lookup_parts,
    merge_parts,
    review_pool,
)
from blackholememory.retrieval_trace import _clause_stage


def hit(key, text="Unrelated overview.", **meta):
    return {
        "id": key,
        "content": text,
        "metadata": {"source_id": key, "project": "demo", **meta},
    }


def fixture(n):
    query = " ".join(f"What port does Relay{i} use?" for i in range(1, n + 1))
    sources = [hit(str(i), f"Relay{i} uses port {8100 + i}.") for i in range(1, n + 1)]
    return query, sources


@pytest.mark.parametrize("count", [2, 3, 4, 6])
def test_independent_lookups_and_late_sources(count):
    query, sources = fixture(count)
    parts = split_parts(query)
    assert len(parts) == count
    active = peak = 0
    calls = []

    async def lookup(part, project, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        calls.append(part)
        await asyncio.sleep(0)
        active -= 1
        noise = [hit(f"n-{parts.index(part)}-{i}") for i in range(7)]
        return [*noise, sources[parts.index(part)]], 8

    head = [hit("lead"), hit("x"), hit("y")]
    batches = asyncio.run(
        lookup_parts(query, "demo", head, {}, lookup, time.perf_counter())
    )
    assert calls == parts and peak <= 3
    review = review_pool(query, "demo", head, batches)
    assert review[:3] == head
    assert {r["id"] for r in review[3 : 3 + count]} == {r["id"] for r in sources}
    for primary in (head, [], review):
        result = merge_parts(query, "demo", primary, batches)
        assert len({r["id"] for r in result}) == len(result)
        proof = assess_parts(query, result[: count + 1], {})["signals"]
        assert proof["parts"]["status"] == "complete"
        for ref in proof["part_evidence"]:
            row = result[ref["position"] - 1]
            assert row["id"] == str(ref["part"])
            assert str(8100 + ref["part"]) in row["content"][ref["start"] : ref["end"]]


@pytest.mark.parametrize(
    "outcome", ["proof", "other", "expired", "conflict", "timeout", "error", "cancel"]
)
def test_only_missing_side_gets_one_extra_page(outcome):
    query, (left, right) = fixture(2)
    part = split_parts(query)[1]
    original = deepcopy(right)
    calls, trace = [], []
    noise = [hit(f"noise-{i}") for i in range(8)]

    async def lookup(text, project, **opts):
        assert text == part and project == "demo"
        assert opts["files"] == ["a"] and not opts["include_historical"]
        assert not any(
            opts[k]
            for k in ("include_rerank", "include_graph_expansion", "include_global")
        )
        calls.append(opts["offset"])
        if not opts["offset"]:
            return noise, 22
        if outcome == "cancel":
            raise asyncio.CancelledError
        if outcome == "timeout":
            raise TimeoutError
        if outcome == "error":
            raise RuntimeError("no response")
        flags = {
            "other": {"project": "foreign"},
            "expired": {"valid_to": "2000-01-01T00:00:00Z"},
            "conflict": {"possible_conflict": True},
        }.get(outcome, {})
        return [hit("2", right["content"], **flags)], 22

    task = lookup_parts(
        query,
        "demo",
        [left],
        {"files": ["a"], "include_historical": False},
        lookup,
        time.perf_counter(),
        diagnostics=trace,
    )
    if outcome == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(task)
        return
    batches = asyncio.run(task)
    assert calls == [0, 8] and right == original
    assert trace[1]["part"] == 2 and trace[1]["accepted"] == (outcome == "proof")
    assert (batches[part][0]["id"] == "2") == (outcome == "proof")
    assert len(batches[part]) == 8
    if outcome != "proof":
        assert batches[part] == noise
    trace[1]["query"] = "private"
    clean = _clause_stage(
        {"schema_version": "bhm.retrieval-contour-trace.v1", "clause_searches": trace}
    )
    assert clean["results"][-1]["offset"] == 8 and "private" not in str(clean)


def test_no_further_requests_when_no_clause_has_evidence():
    query, _ = fixture(3)
    calls = []

    async def lookup(part, project, **kwargs):
        calls.append(kwargs["offset"])
        return [hit(str(i)) for i in range(8)], 40

    asyncio.run(lookup_parts(query, "demo", [], {}, lookup, time.perf_counter()))
    assert calls == [0, 0, 0]


def test_missing_subject_beyond_window_cannot_override_refusal():
    query, (left, right) = fixture(2)
    rows = [left, *(hit(f"n{i}") for i in range(6)), right]
    decision = evaluate(Request(query=query, project="demo"), rows)
    assert decision["status"] == "none"
    assert "evidence_window" not in decision["signals"]


def test_unresolved_pair_expands_without_claiming_completeness():
    query, (left, _) = fixture(2)
    rows = [left, hit("n", "Relay2 maintenance."), *(hit(f"s{i}") for i in range(5))]
    decision = evaluate(Request(query=query, project="demo"), rows)
    assert decision["signals"]["evidence_window"] == {
        "size": 5,
        "complete": False,
        "missing_parts": [2],
    }


@pytest.mark.parametrize(
    "query",
    [
        "Где есть файлы, которые перенесли в TASK-873?",
        "Where are the logs that were moved in TASK-873?",
    ],
)
def test_present_location_is_not_an_implicit_history_request(query):
    from blackholememory.retrieval_policy import historical_question

    assert not historical_question(query)


@pytest.mark.parametrize(
    "query",
    [
        "Какие модели после TASK-873?",
        "Что за детали у TASK-873?",
        "Что установили в TASK-873 и какие модели доступны?",
    ],
)
def test_noun_ending_does_not_authorize_history(query):
    from blackholememory.retrieval_policy import plan_scope
    from blackholememory.retrieval_history_retry import retry_intent

    req = Request(query=query, project="demo")
    assert not plan_scope(req)[2] and not retry_intent(req)


@pytest.mark.parametrize("text", ["Журналы Beacon.", "Журналы Beacon утрачены."])
def test_mention_does_not_supply_location(text):
    query = "Как перезапустить службу Atlas и где хранятся журналы Beacon?"
    rows = [hit("a", "Restart the Atlas service with the launcher."), hit("b", text)]
    parts = assess_parts(query, rows, {})["signals"]["parts"]
    assert parts["positions"] == [1, None]


def test_explicit_date_is_used_for_coverage():
    query, rows = fixture(2)
    for row in rows:
        row["metadata"].update(valid_from="2020-01-01T00:00:00Z", valid_to="2025-01-01T00:00:00Z")
    req = Request(query=query, project="demo", as_of="2024-01-01T00:00:00Z")
    assert evaluate(req, rows)["signals"]["parts"]["positions"] == [1, 2]
    assert assess_parts(query, rows, {})["signals"]["parts"]["positions"] == [
        None,
        None,
    ]


@pytest.mark.parametrize("position,size", [(2, 3), (4, 5), (6, 7), (7, 7)])
def test_window_follows_actual_source_and_never_promises_hidden_evidence(
    position, size
):
    query, (left, right) = fixture(2)
    rows = [left] + [hit(f"n{i}") for i in range(7)]
    rows[position - 1] = right
    result = evaluate(Request(query=query, project="demo"), rows)
    window = result["signals"]["evidence_window"]
    assert window["size"] == size
    assert window["missing_parts"] == ([] if position <= 7 else [2])
    assert window["complete"] == (position <= 7)
    response = {"memories": rows, "answerability": result, "query": query}
    assert (
        compact_search_response(response)["answerability"]["signals"]["evidence_window"]
        == window
    )
    hidden = apply_abstain(
        {**response, "answerability": {**result, "status": "none"}},
        Request(query=query, abstain=True),
    )
    assert "evidence_window" not in hidden["answerability"]["signals"]
    assert len(rows) == 8


@pytest.mark.parametrize(
    "meta",
    [
        {"lifecycle": "archived"},
        {"valid_to": "2000-01-01T00:00:00Z"},
        {"valid_from": "2098-01-01T00:00:00Z"},
        {"open_temporal_conflict": True},
        {"llm_rerank_score": 4.6},
    ],
)
def test_unusable_source_does_not_complete_an_answer(meta):
    q, (a, b) = fixture(2)
    b["metadata"].update(meta)
    assert assess_parts(q, [a, b], {})["signals"]["parts"]["positions"] == [1, None]
