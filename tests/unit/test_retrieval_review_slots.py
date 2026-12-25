from copy import deepcopy

import pytest

from blackholememory.llm_rerank import _listwise3_candidate_text
from blackholememory.retrieval_parts import split_parts
from blackholememory.retrieval_review_slots import (
    reserve_work_records,
    retain_direct_pair,
)


QUERY = "What did AX-701 change in archive retention? Which database metrics changed in BX-623?"


def hit(key, content="", project="demo", grade=None, **meta):
    if grade is not None:
        meta["llm_rerank_score"] = grade
    return {
        "id": key,
        "content": content or "Unrelated overview.",
        "metadata": {"source_id": key, "project": project, **meta},
    }


def pool():
    return [hit(str(i)) for i in range(40)]


def test_distinct_work_reaches_review_without_replacing_leader_or_foreign_slot():
    rows = pool()
    rows[3] = hit("foreign", project="other")
    rows[13] = hit(
        "left",
        "demo hybrid session record:\ntitle: AX-701 archive retention\ndone: Removed outdated entries.",
    )
    rows[32] = hit("right", "BX-623 database metrics now include a request counter.")
    saved = deepcopy(rows)
    ranked = reserve_work_records(QUERY, "demo", rows, {})
    assert ranked[:4] == rows[:4]
    assert ranked[4:6] == [rows[13], rows[32]]
    assert set(map(id, ranked)) == set(map(id, rows))
    assert rows == saved
    assert reserve_work_records(QUERY, "demo", ranked, {}) == ranked


def test_range_endpoints_and_session_decision_are_ranking_hints():
    rows = pool()
    rows[21] = hit("summary", "done: Deployment groups X7.2-X7.8 were retired.")
    rows[26] = hit(
        "decision",
        "done: F12 migration finished.\nnext: Future work.\ndecisions: Endpoint overrides use configuration.",
    )
    assert (
        reserve_work_records(
            "What happened to the groups X7.2 through X7.8?", "demo", rows, {}
        )[3]
        is rows[21]
    )
    assert (
        reserve_work_records(
            "Where did F12 store endpoint overrides?", "demo", rows, {}
        )[3]
        is rows[26]
    )
    assert (
        reserve_work_records(
            "Where did F13 store endpoint overrides?", "demo", rows, {}
        )
        == rows
    )


@pytest.mark.parametrize(
    "body",
    [
        "done: Retained data.\nnext: AX-701 archive retention update.",
        "done: Retained data.\nrisks: AX-701 archive retention.",
        "title: AX-701 archive retention\nnext: Later.",
        "done: Retained data.\nQuestions: AX-701 archive retention?",
        "done: AX-701.1 archive retention changed.",
        "done: ZX-701 archive retention changed.",
    ],
)
def test_plans_appendices_and_identifier_prefixes_cannot_reserve(body):
    rows = pool()
    rows[17] = hit("unrelated", body)
    assert reserve_work_records(QUERY, "demo", rows, {}) == rows


@pytest.mark.parametrize(
    "meta",
    [
        {"project": "foreign"},
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"reviewed_relevance": True},
        {"time_evidence": {"stale": True}},
        {"valid_to": "2020-01-01T00:00:00Z"},
        {"grade": 4.6},
        {"grade": False},
    ],
)
def test_filtered_candidates_never_return_through_subqueries(meta):
    rows = pool()
    rows[23] = hit("a", "AX-701 archive retention now lasts 10 days.", **meta)
    batches = {split_parts(QUERY)[0]: [rows[23]]}
    assert reserve_work_records(QUERY, "demo", rows, batches) == rows


@pytest.mark.parametrize(
    "label", ["next", "risks", "risks/notes", "планы", "далее", "todo"]
)
def test_standalone_non_fact_cannot_displace_a_result(label):
    rows = pool()
    rows[0] = hit("a", "AX-701 archive retention changed.", grade=10)
    rows[6] = hit("b", f"{label}: BX-623 database metrics need review.")
    assert reserve_work_records(QUERY, "demo", rows, {}) == rows
    rows[6]["metadata"]["llm_rerank_score"] = 8
    assert retain_direct_pair(QUERY, "demo", rows) == rows


def test_preserve_distinct_direct_answers_under_permutations():
    first = hit("a", "AX-701 archive retention changed.", grade=10)
    duplicate = hit("b", "AX-701 archive policy changed.", grade=9)
    detail = hit("c", "BX-623 database metrics include a request count.", grade=8)
    extra = hit("d", "Other", grade=3)
    for rows in ([first, duplicate, extra, detail], [first, extra, duplicate, detail]):
        result = retain_direct_pair(QUERY, "demo", rows)
        assert result[0] is first and detail in result[:3]
        assert set(map(id, result)) == set(map(id, rows))
        assert retain_direct_pair(QUERY, "demo", result) == result


def test_do_not_displace_unrelated_direct_evidence_or_reviewed_result():
    rows = [
        hit("a", "AX-701 archive retention changed.", grade=10),
        hit("b", "Useful extra details.", grade=8),
        hit("f", project="foreign"),
        hit("c", "BX-623 database metrics changed.", grade=7),
    ]
    assert retain_direct_pair(QUERY, "demo", rows) == rows
    rows[1] = hit("z", "AX-701 archive policy.", grade=9, reviewed_relevance=True)
    assert retain_direct_pair(QUERY, "demo", rows) == rows
    rows[1] = hit("z", "Other", grade=2)
    rows[3]["metadata"]["llm_rerank_score"] = 4.6
    assert retain_direct_pair(QUERY, "demo", rows) == rows


def test_long_work_record_retains_late_reading_and_prompt_cap():
    text = (
        "title: AX-701 archive retention\ndone: "
        + "completed. " * 78
        + "\nchecks: 104 tests passed."
    )
    blocks = _listwise3_candidate_text([hit(str(i), text) for i in range(10)], QUERY)
    assert len("\n".join(blocks)) <= 11000
    assert all("104 tests passed" in s for s in blocks)
