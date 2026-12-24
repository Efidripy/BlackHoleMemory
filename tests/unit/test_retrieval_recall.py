"""Regression cases for bounded cross-language recall and privacy of rank traces."""

from copy import deepcopy

import pytest

from blackholememory.retrieval_recall import (
    alternatives,
    candidate_limit,
    concepts,
    reserve_paraphrases,
    shortlist,
)
from blackholememory.retrieval_trace import (
    _candidate_stage,
    _rank_stage,
    rank_receipt,
    source_positions,
)

Q = "Какие ограничения ввели на размер архивов при экспорте журналов?"
ANSWER = "The export enforces a size limit for archived logs."


def row(key, text="A project status update.", **kw):
    return {
        "id": key,
        "content": text,
        "score": 0.4,
        "metadata": {"source_id": key, "project": "demo", **kw},
    }


def test_cross_language_reserve_does_not_assign_a_score_or_reorder_other_projects():
    rows = [row(str(i)) for i in range(24)]
    rows[5] = row("foreign", ANSWER, project="elsewhere")
    rows[9] = row("duplicate", ANSWER)
    rows[19] = row("duplicate2", ANSWER)
    saved = deepcopy(rows)
    ranked = reserve_paraphrases(Q, "demo", rows)
    assert rows == saved
    assert ranked[:4] == rows[:4] and ranked[4] is rows[9] and ranked[5] is rows[5]
    assert set(map(id, ranked)) == set(map(id, rows))
    assert concepts(Q) & concepts(ANSWER) >= {"limit", "capacity", "archive", "export"}
    assert alternatives(Q, rows, "demo") == [9]
    assert reserve_paraphrases(Q, "demo", ranked) == ranked


def test_preserve_original_local_and_global_hits_and_admit_only_strong_matches():
    rows = [row(str(i)) for i in range(30)]
    rows[21] = row("other", ANSWER, project="other")
    rows[22] = row("generated", "Project update.\nSynonyms: " + ANSWER)
    rows[23] = row("real", ANSWER)
    rows[24] = row("conflict", ANSWER, possible_conflict=True)
    rows[27] = row("irrelevant", "An export was completed.")
    keep = {str(i) for i in range(20)} | {"other"}
    selected = shortlist(Q, "demo", rows, keep)
    assert selected == rows[:20] + [rows[21], rows[23]]
    assert shortlist(Q, "demo", selected, keep | {"real"}) is selected


def test_candidate_limit_is_bounded_and_opt_out_and_short_queries_are_preserved():
    assert candidate_limit(Q, 20, enabled=True) == 80
    assert candidate_limit(Q, 120, enabled=True) == 120
    assert candidate_limit(Q, 20, enabled=False) == 20
    assert candidate_limit("backup", 20, enabled=True) == 20
    assert candidate_limit(Q * 14, 50, enabled=True) == 50


def test_one_rare_combination_per_clause_and_no_score_fabrication():
    q = "Как собрать установочный пакет для Orchid? Как восстановить архив базы Aurora?"
    rows = [row(str(i)) for i in range(18)]
    rows[12] = row("a", "Orchid build package instructions.")
    rows[17] = row("b", "Restore the Aurora database archive.")
    result = reserve_paraphrases(q, "demo", rows)
    assert result[4:6] == [rows[12], rows[17]]
    assert all(
        r["score"] == 0.4 and "llm_rerank_score" not in r["metadata"] for r in result
    )


def test_scoped_counts_and_early_source_ranks_are_numeric_only():
    rows = [row("private name"), row("private source")]
    counts = dict(
        authorized=8, unique=7, shortlisted=4, hybrid=5, merged=6, secret="private"
    )
    trace = {
        "schema_version": "bhm.retrieval-contour-trace.v1",
        "candidate_flow": counts,
    }
    receipt = _candidate_stage(trace)
    assert "private" not in str(receipt) and receipt["unique"] == 7
    trace["source_ranks"] = rank_receipt(
        [rows[1]],
        {"eligible": source_positions(rows), "selected": source_positions(rows[1:])},
        {},
    )
    ranks = _rank_stage(trace, 1)
    assert "private" not in str(ranks)
    assert ranks["rows"][0]["eligible"] == 2 and ranks["rows"][0]["selected"] == 1
    assert _candidate_stage({**trace, "schema_version": "other"}) is None


@pytest.mark.parametrize("value", [True, -1, 3.5, 1001, "private", None, 2])
def test_malformed_stage_is_omitted(value):
    flow = dict(authorized=value, unique=4, shortlisted=4, hybrid=4, merged=4)
    assert (
        _candidate_stage(
            {"schema_version": "bhm.retrieval-contour-trace.v1", "candidate_flow": flow}
        )
        is None
    )
