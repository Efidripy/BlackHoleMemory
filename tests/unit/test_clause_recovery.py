"""Compound recall may change order, never project scope or evidence grades."""

from copy import deepcopy

import pytest

from blackholememory.retrieval_clauses import (
    clause_candidate,
    clause_terms,
    rank_clause,
    reserve_candidates,
    restore_complements,
    supported_pair,
)
from blackholememory.retrieval_parts import split_parts
from blackholememory.retrieval_policy import review_pool
from blackholememory.retrieval_recall import shortlist

QUERY = (
    "Как обновляли снимок Atlas при миграции таксономии "
    "и какой интерфейс интегрировали при смене бренда Cedar?"
)


def hit(key, text="Routine network maintenance.", **metadata):
    return {
        "id": key,
        "content": text,
        "score": 0.67,
        "metadata": {
            "project": "demo",
            "source_id": key,
            "semantic_rank": 9,
            "lexical_rank": 8,
            **metadata,
        },
    }


def answers(**metadata):
    return [
        hit("left", "Migrated Atlas taxonomy and refreshed its snapshot.", **metadata),
        hit("right", "Cedar branding integrated a new UI from Orion.", **metadata),
    ]


def test_tail_candidates_survive_shortlist_and_receive_separate_slots():
    left, right = answers()
    leaders = [hit(str(i)) for i in range(18)]
    foreign = hit("foreign", right["content"], project="other")
    rows = [leaders[0], foreign, *leaders[1:], left, right]
    saved = deepcopy(rows)
    selected = shortlist(QUERY, "demo", rows, {r["id"] for r in rows[:-2]})
    assert selected == rows
    result = reserve_candidates(QUERY, "demo", selected)
    assert result[:4] == [leaders[0], foreign, left, right]
    assert rows == saved
    assert set(map(id, result)) == set(map(id, rows))
    assert not supported_pair(QUERY, result[:4])


def test_clause_review_accepts_translated_local_content_without_importing_grades():
    part = split_parts(QUERY)[1]
    _, right = answers(semantic_rank=2, lexical_rank=6)
    rows = [hit(str(i)) for i in range(6)]
    batch = rank_clause(part, "demo", [*rows, right])
    assert batch[0] is right
    result = review_pool(QUERY, "demo", rows, {part: batch})
    assert result[:3] == rows[:3]
    assert result[3]["id"] == "right" and result[3]["score"] == 0
    assert result[3]["metadata"] == {"project": "demo", "source_id": "right"}
    assert right["score"] == 0.67


@pytest.mark.parametrize(
    "metadata",
    [
        {"project": "other"},
        {"no_direct_answer": True},
        {"possible_conflict": True},
        {"open_temporal_conflict": True},
        {"reviewed_relevance": True},
        {"llm_rerank_score": 4.9},
        {"llm_rerank_score": float("nan")},
    ],
)
def test_cross_language_hints_never_override_rejections_or_filters(metadata):
    _, blocked = answers(semantic_rank=1, **metadata)
    rows = [hit(str(i)) for i in range(6)]
    assert shortlist(QUERY, "demo", rows + [blocked], {r["id"] for r in rows}) == rows
    assert reserve_candidates(QUERY, "demo", rows + [blocked]) == rows + [blocked]
    assert not clause_candidate(split_parts(QUERY)[1], blocked, 0, "demo")


def test_recover_distinct_graded_sources_without_promoting_a_related_distractor():
    left, right = answers(llm_rerank_score=8.5)
    related = hit("context", right["content"], llm_rerank_score=3)
    capped = [left, related, hit("n"), right]
    saved = deepcopy(capped)
    assert restore_complements(QUERY, "demo", capped, capped)[:2] == [left, right]
    assert capped == saved
    assert (
        restore_complements("Как обновляли снимок?", "demo", capped, capped) is capped
    )


def test_candidate_features_work_on_titles_slugs_and_bodies_without_fuzzy_ids():
    part = "Почему в обёртке плагина из кэша 12 мая 2025 года возникла ошибка HTTP 503?"
    title = "2025-05-12 plugin-cache wrapper returned HTTP 503."
    assert clause_terms(part) & clause_terms(title) >= {
        "plugin",
        "cache",
        "wrapper",
        "2025-05-12",
        "http-503",
    }
    assert clause_terms("ui-branding-integration") >= {
        "interface",
        "brand",
        "integration",
    }
    wrong = hit(
        "wrong", "ZX-370 integrated a new interface and brand.", semantic_rank=1
    )
    assert not clause_candidate(
        "Какой интерфейс интегрировали в ZX-37?", wrong, 0, "demo"
    )


def test_shared_overview_keeps_a_second_source_with_missing_specifics():
    query = (
        "How did Cedar release packaging change? How did Atlas handle cache refresh?"
    )
    overview = hit(
        "overview",
        "Cedar release packaging and Atlas cache.",
        semantic_rank=1,
        lexical_rank=1,
    )
    detail = hit("detail", "Atlas refresh started hourly.", semantic_rank=4)
    rows = [overview, hit("n"), hit("m"), detail]
    assert reserve_candidates(query, "demo", rows)[:2] == [overview, detail]


def test_generated_terms_and_future_work_are_not_clause_candidates():
    part = split_parts(QUERY)[1]
    for label in ("Next", "Synonyms", "Questions"):
        row = hit(
            "later",
            "No result.\n" + label + ": Cedar branding integrated a new UI.",
            semantic_rank=1,
        )
        assert not clause_candidate(part, row, 0, "demo")


def test_one_compound_name_or_wrong_http_status_cannot_reserve_a_slot():
    name = hit("name", "Sapphire-Bridge announced.", semantic_rank=1)
    assert not clause_candidate("Как восстановить Sapphire-Bridge?", name, 0, "demo")
    part = "В чём причины ошибки HTTP 503 при записи?"
    wrong = hit(
        "wrong", "HTTP 403 write error root cause was a policy.", semantic_rank=1
    )
    right = hit("right", "HTTP 503 write error root cause was load.", semantic_rank=2)
    assert not clause_candidate(part, wrong, 0, "demo")
    assert clause_candidate(part, right, 0, "demo")
    assert rank_clause(part, "demo", [wrong, right])[0] is right
