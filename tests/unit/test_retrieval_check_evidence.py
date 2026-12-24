"""Strict, ungraded numeric assertions in bounded structured receipts."""

import pytest

from blackholememory.retrieval_check_evidence import check_evidence


def record(done, checks, **meta):
    return {
        "content": f"Demo checkpoint:\r\ndone: {done}\r\nnext: review\r\nchecks: {checks}\r\n",
        "metadata": {"project": "demo", "retrieval_route": "title_reference", **meta},
    }


SPLIT = "How were the full suite tests split between unit and integration for ZX-71?"
DONE = "ZX-71 completed; full 301-test suite green."
CHECKS = "focused smoke 12 passed; unit 151; integration 150; lint pass."
FOCUS = "Сколько профильных тестов прошло при запуске службы в ZX-81 и какие предупреждения отметили?"
CONTEXT = "ZX-81 service startup verified."
RECEIPT = "23 focused tests passed with 2 existing warnings; lint pass."
P95 = (
    "Which p95 values were compared for ZX-12 and ZX-18 and which option was rejected?"
)
JOINT = "ZX-12 and ZX-18 reviewed for p95."
TIMES = "smoke PASS, cache p95 12.5 ms, index p95 18.7 ms rejected."


@pytest.mark.parametrize(
    "query,done,checks,expected",
    [
        (SPLIT, DONE, CHECKS, "unit 151; integration 150"),
        (FOCUS, CONTEXT, RECEIPT, "23 focused tests passed with 2 existing warnings"),
        (P95, JOINT, TIMES, "cache p95 12.5 ms, index p95 18.7 ms rejected"),
    ],
)
def test_original_offsets_and_numeric_subject(query, done, checks, expected):
    row = record(done, checks)
    proof = check_evidence(query, [record("ZX-89 closed", "unrelated"), row])
    assert proof
    for i, ev in enumerate(proof, 1):
        assert ev["part"] == i and ev["position"] == 2
        assert row["content"][ev["start"] : ev["end"]] == expected
    assert not check_evidence(query, [row, row])
    assert not check_evidence(query + " after migration", [row])
    assert not check_evidence(query, [record(done, "planned " + checks)])
    assert not check_evidence(query, [record(done, "ZX-91; " + checks)])
    assert not check_evidence(query, [record(done, checks + "\nchecks: more")])
    assert not check_evidence(query, [record(done, checks + "\ndone: more")])
    assert not check_evidence(query, [record(done, checks, project="other"), row])


@pytest.mark.parametrize(
    "meta",
    [
        {"semantic_rank": 30},
        {"llm_rerank_score": 8},
        {"llm_rerank_score": 0},
        {"open_temporal_conflict": True},
        {"no_direct_answer": True},
        {"possible_conflict": True},
        {"reviewed_relevance": True},
        {"retrieval_route": "alias"},
        {"project": ""},
    ],
)
def test_no_grades_or_conflicts(meta):
    assert not check_evidence(SPLIT, [record(DONE, CHECKS, **meta)])


@pytest.mark.parametrize(
    "query,done,checks",
    [
        (SPLIT, DONE.replace("301", "300"), CHECKS),
        (SPLIT, DONE, CHECKS + "; unit 0"),
        (SPLIT, DONE.replace("ZX-71", "ZX-71a"), CHECKS),
        (SPLIT, DONE, CHECKS.replace("unit", "pre-unit")),
        (SPLIT, DONE, CHECKS.replace("150", "150 pending")),
        (SPLIT, DONE, CHECKS.replace("150", "150.8")),
        (SPLIT, DONE, "integration 150; lint pass"),
        (SPLIT, "ZX-71 planned full 301-test suite green", CHECKS),
        (FOCUS, CONTEXT.replace("service", "gateway"), RECEIPT),
        (FOCUS, CONTEXT, RECEIPT.replace("passed", "failed")),
        (FOCUS, CONTEXT, RECEIPT.replace("focused", "full")),
        (FOCUS, CONTEXT, RECEIPT.replace("with", "or")),
        (FOCUS, CONTEXT, RECEIPT + "; 3 warnings"),
        (FOCUS, CONTEXT, RECEIPT.replace("warnings", "errors")),
        (P95, JOINT, TIMES.replace("index", "cache")),
        (P95, JOINT, TIMES.replace("12.5 ms", "12.5 s")),
        (P95, JOINT, TIMES.replace("rejected", "accepted")),
        (P95, JOINT, TIMES.replace("18.7", "18.7 or 20")),
        (P95, JOINT, TIMES.replace("cache p95", "cache p99")),
        (P95, JOINT.replace("ZX-12", "ZX-14"), TIMES),
        (P95, JOINT, TIMES + "; extra p95 9"),
    ],
)
def test_mismatched_or_ambiguous_evidence(query, done, checks):
    assert not check_evidence(query, [record(done, checks)])


def test_ambiguous_owners_and_conflicting_totals():
    good = record(DONE, CHECKS)
    other = record(DONE, "unit 400; integration 80")
    assert not check_evidence(SPLIT, [good, other])
    assert not check_evidence(SPLIT, [other, good])
    assert not check_evidence(SPLIT, [dict(good, project="elsewhere")])
    assert not check_evidence(SPLIT, [record(DONE + " after rollback", CHECKS)])
