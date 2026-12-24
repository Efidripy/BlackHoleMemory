"""Regression checks for the bounded title and clause paths."""

import sqlite3
from types import SimpleNamespace

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.llm_rerank import _listwise3_candidate_text
from blackholememory.retrieval_clauses import local_evidence, reserve_reading
from blackholememory.retrieval_corroboration import missing_identifiers
from blackholememory.retrieval_parts import split_parts
from blackholememory.retrieval_policy import (
    evaluate,
    historical_question,
    plan_scope,
    review_pool,
)
from blackholememory.retrieval_references import (
    ReferenceReader,
    references,
    reserve_references,
    title_candidates,
)


def hit(key, text, project="demo", **metadata):
    return {
        "id": key,
        "content": text,
        "score": 0.74,
        "metadata": {
            "semantic_rank": 1,
            "lexical_rank": 2,
            "project": project,
            "source_id": key,
            **metadata,
        },
    }


def test_title_selection_is_project_local_and_bounded(tmp_path):
    path = tmp_path / "titles.db"

    class Reader(ReferenceReader):
        def _read_connection(self):
            return sqlite3.connect(path)

    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE memories(memory_id TEXT, title TEXT, project TEXT, lifecycle TEXT, updated_at INTEGER)"
    )
    db.execute(
        "CREATE INDEX idx_memories_project_lifecycle_time ON memories(project,lifecycle,updated_at DESC,memory_id)"
    )
    db.executemany(
        "INSERT INTO memories VALUES(?,?,?,?,?)",
        [
            ("other", "WX-43", "other", "active", 8),
            ("old", "WX-43", "demo", "archived", 7),
            ("suffix", "WX-43.9", "demo", "active", 6),
            ("sibling", "WX-434", "demo", "active", 5),
            ("true", "Release wx-43", "demo", "active", 4),
            ("pair", "WX-43 and MC-821", "demo", "active", 3),
        ],
    )
    db.commit()
    reader = Reader()
    wanted = references("How did WX-43 and MC-821 change?")
    assert reader.find_title_references("demo", wanted) == ["true", "pair"]
    assert not reader.find_title_references("demo", wanted * 3)
    service = SimpleNamespace(repository=reader)
    rows = title_candidates(service, "demo", wanted, {"true"})
    assert [r["id"] for r in rows] == ["pair"]
    assert rows[0]["score"] == 0 and "semantic_rank" not in rows[0]["metadata"]
    db.execute("DROP INDEX idx_memories_project_lifecycle_time")
    db.commit()
    db.close()
    assert not reader.find_title_references("demo", wanted)


def test_reference_pool_does_not_move_foreign_or_rejected_slots():
    foreign = hit("foreign", "CX-78", project="other")
    original = [hit("n", "No subject"), foreign, hit("r", "No reference")]
    first = hit("a", "Done: CX-78 pins a release.")
    other = hit("b", "Done: AX-46 monitors latency.")
    extras = [
        first,
        other,
        hit("alias", "Questions: AX-46?"),
        hit("stale", "AX-46 or CX-78", possible_conflict=True),
        hit("bad", "AX-46", llm_rerank_score=1),
    ]
    result = reserve_references(
        "What did CX-78 and AX-46 change?", "demo", original, extras
    )
    assert result[:3] == [first, foreign, other]
    assert result[3:] == [original[0], original[2]]
    assert missing_identifiers("Did CX-78 change?", [hit("a", "CX-78.1 changed.")])


def test_third_clause_gets_review_and_its_scores_are_not_imported():
    q = "What changed in AX-100? What changed in BX-200? Which port does CX-300 use?"
    third = split_parts(q)[2]
    rows = [hit(str(i), "Unrelated") for i in range(5)]
    foreign = hit("f", "CX-300 port is 7001.", "other")
    helpful = hit("x", "CX-300 port is 7001.")
    result = review_pool(q, "demo", rows, {third: [foreign, helpful]})
    assert result[:3] == rows[:3] and result[4:] == rows[3:]
    assert result[3]["id"] == "x" and result[3]["score"] == 0
    assert "semantic_rank" not in result[3]["metadata"]
    assert helpful["metadata"]["semantic_rank"] == 1
    rejected = hit("x", helpful["content"], no_direct_answer=True)
    assert review_pool(q, "demo", rows + [rejected], {third: [helpful]}) == rows + [
        rejected
    ]


PENDING = "How many pending outbox records were there for WX-712?"


@pytest.mark.parametrize(
    "body",
    [
        "WX-712 outbox failed=7",
        "WX-712 outbox pending=7; outbox pending=18",
        "WX-712 outbox pending=8 if restored",
        "WX-712 outbox pending=unknown",
    ],
)
def test_title_or_model_grade_never_proves_the_wrong_metric(body):
    bad = hit("b", body, retrieval_route="title_reference", llm_rerank_score=10)
    assert evaluate(Request(query=PENDING, project="demo"), [bad])["status"] == "none"


@pytest.mark.parametrize(
    "condition", ["in staging", "after rollback", "without a restart"]
)
def test_missing_environment_or_condition_forces_abstention(condition):
    q = PENDING[:-1] + " " + condition + "?"
    assert (
        evaluate(
            Request(query=q, project="demo"), [hit("x", "WX-712 outbox pending=8")]
        )["status"]
        == "none"
    )


def test_exact_counter_beats_a_more_verbose_conditional_neighbor():
    text = "Demo checkpoint:\ndone: WX-712 completed.\nchecks: outbox pending=8"
    good = hit("g", text)
    bad = hit("b", "WX-712 outbox pending=7 records if restored")
    assert reserve_references(PENDING, "demo", [good], [bad]) == [good]
    title = {
        "content": text,
        "score": 0,
        "metadata": {"project": "demo", "retrieval_route": "title_reference"},
    }
    (proof,) = local_evidence(PENDING, [title])
    assert text[proof["start"] : proof["end"]] == "outbox pending=8"
    decision = evaluate(Request(query=PENDING, project="demo"), [title])
    assert decision["status"] == "weak" and decision["signals"]["local_evidence"] == [
        proof
    ]


def test_history_requires_an_actual_past_question_and_respects_caller():
    q = "Как в WX-501 ограничили проверку моста?"
    assert historical_question(q)
    assert not historical_question("Как сейчас настроить WX-501?")
    req = Request(query=q, history_scope="current", project="demo")
    assert plan_scope(req)[0] is req and not plan_scope(req)[2]
    assert not split_parts("Что изменилось после того, как обновили мост?")


def test_review_can_see_late_result_with_its_reference():
    body = (
        "Done: WX-712 validation completed. "
        + "Other detail. " * 34
        + "\nChecks: outbox pending=8"
    )
    (block,) = _listwise3_candidate_text(
        [hit("a", body + "\nQuestions: fake pending=9?")], PENDING
    )
    assert "WX-712" in block and "pending=8" in block and "fake" not in block


def test_direct_counter_can_replace_context_but_never_another_direct_answer():
    rows = [hit(str(i), "Context", llm_rerank_score=4.6) for i in range(4)]
    direct = hit("d", "WX-712 outbox pending=8", llm_rerank_score=9)
    ranked = reserve_reading(PENDING, rows + [direct])
    assert ranked[2] is direct and ranked[4] is rows[2]
    rows[2]["metadata"]["llm_rerank_score"] = 7
    assert reserve_reading(PENDING, rows + [direct]) == rows + [direct]
