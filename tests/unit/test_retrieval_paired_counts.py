"""Independent, exact citations for two focused-test questions."""

import pytest

from blackholememory.retrieval_paired_counts import paired_counts

EN = "How many targeted tests passed for Atlas in ZX-42 and Orion in ZX-73?"
RU = "Сколько целевых тестов прошло при доработке записи отчётов Atlas в ZX-42 и отчётов валидаторов Orion в ZX-73?"
FIRST = "Targeted 27 passed 2 warnings"
SECOND = "31 focused tests passed with 1 warning"


def receipt(key, topic, checks, **meta):
    return {
        "content": (
            "Demo hybrid session record:\r\n"
            f"title: {key} {topic}\r\n"
            f"done: {key} read-only validation complete.\r\n"
            "next: review remaining items ZX-74\r\n"
            f"checks: lint pass;  {checks}; full pytest 809 passed.\r\n"
            "Вопросы: сколько целевых тестов прошло?\r\n"
        ),
        "metadata": {
            "project": "demo",
            "source_id": key,
            "retrieval_route": "title_reference",
            **meta,
        },
    }


def first(checks=FIRST, **meta):
    return receipt("ZX-42", "Atlas report writers", checks, **meta)


def second(checks=SECOND, **meta):
    return receipt("ZX-73", "Orion validator report", checks, **meta)


@pytest.mark.parametrize(
    "query",
    [
        EN,
        RU,
        "How many focused tests passed in ZX-42 and ZX-73?",
        "Сколько целевых тестов прошло в ZX-42 и сколько целевых тестов прошло в ZX-73?",
    ],
)
def test_preserves_query_order_and_original_offsets(query):
    rows = [
        second(llm_rerank_score=9),
        receipt("ZX-55", "Other", "Targeted 1 passed", llm_rerank_score=1),
        first(llm_rerank_score=8),
    ]
    proof = paired_counts(query, rows)
    assert [(p["part"], p["position"]) for p in proof] == [(1, 3), (2, 1)]
    assert [
        rows[p["position"] - 1]["content"][p["start"] : p["end"]] for p in proof
    ] == [FIRST, SECOND]


def test_ungraded_separate_equal_counts_are_not_a_duplicate():
    rows = [first("17 целевых тестов прошли"), second("Focused tests: 17 passed")]
    assert len(paired_counts(RU, rows)) == 2


@pytest.mark.parametrize("grades", [(None, None), (8.5, 9.0)])
def test_independent_ranked_sources_without_a_title_lookup(grades):
    rows = [
        factory(
            retrieval_route="hybrid",
            raw_qdrant_score=0.61,
            lexical_rank=14,
            semantic_rank=3,
            llm_rerank_score=grade,
        )
        for factory, grade in zip((first, second), grades, strict=True)
    ]
    assert len(paired_counts(RU, rows)) == 2
    rows[1]["metadata"]["raw_qdrant_score"] = 0.3
    assert not paired_counts(RU, rows)


@pytest.mark.parametrize(
    "query",
    [
        EN.replace("Orion", "Atlas"),
        RU.replace("валидаторов", "загрузчика"),
        RU.replace("записи", "чтения"),
        EN.replace("ZX-73", "ZX-42"),
        EN.replace("ZX-73", "ZX-73a"),
        EN.replace("and", "or"),
        EN.replace("passed", "will pass"),
        EN.replace("passed", "did not pass"),
        EN.replace("targeted", "full"),
        EN.replace("Orion in ", ""),
        EN.replace("?", " and ZX-61?"),
        EN.replace("?", " after approval?"),
        EN.replace("?", " in 2024?"),
        EN.replace("?", " and how many warnings?"),
    ],
)
def test_both_requested_subjects_must_match(query):
    assert paired_counts(query, [first(), second()]) == []


@pytest.mark.parametrize(
    "checks",
    [
        "full 123 passed",
        "targeted 15 failed",
        "targeted 14.5 passed",
        "targeted -10 passed",
        "targeted 10 passed or 20",
        "Targeted 10 passed; focused 18 passed",
        "Targeted 10 passed; focused results unknown",
        "Targeted 10 passed; ZX-11 full 100 passed",
        "Targeted 10 passed; not confirmed",
        "Targeted 10 passed; planned",
        "Targeted 10 passed; invalidated",
        "Targeted 10 passed; only a guess",
        "Targeted 10 passed\nchecks: lint pass",
        "Targeted 10 passed\ndone: ZX-73 confirmed",
        "lint pass\nВопросы: focused 10 passed",
    ],
)
def test_no_fallback_to_adjacent_counts_or_ambiguous_checks(checks):
    assert paired_counts(EN, [first(checks), second()]) == []


@pytest.mark.parametrize(
    "metadata",
    [
        {"project": "another"},
        {"project": ""},
        {"source_id": "ZX-73"},
        {"source_id": ["bad"]},
        {"llm_rerank_score": 4.99},
        {"llm_rerank_score": float("nan")},
        {"llm_rerank_score": False},
        {"possible_conflict": True},
        {"open_temporal_conflict": True},
        {"reviewed_relevance": True},
        {"no_direct_answer": True},
        {"lifecycle": "archived"},
        {"observed_at": "2999-02-01T00:00:00Z"},
        {"valid_from": "2999-02-01T00:00:00Z"},
        {"valid_to": "2000-02-01T00:00:00Z"},
        {"valid_from": "invalid"},
        {"semantic_rank": 55},
        {"lexical_rank": 74},
        {"retrieval_route": "other"},
        {"retrieval_route": "other", "semantic_rank": 1, "score": 0.1},
    ],
)
def test_rejects_untrusted_or_out_of_scope_records(metadata):
    assert paired_counts(EN, [first(**metadata), second()]) == []


def test_incomplete_duplicate_or_conflicting_page():
    one, two = first(), second()
    assert not paired_counts(EN, [one])
    assert not paired_counts(EN, [one, one])
    assert not paired_counts(EN, [one, two, first()])
    assert not paired_counts(EN, [one, two, first("targeted 97 passed")])
    assert not paired_counts(EN, [dict(one, id="shared"), dict(two, id="shared")])
    assert not paired_counts(EN, [dict(one, metadata="bad"), two])
    assert not paired_counts(EN, [dict(one, project="other"), two])
    assert not paired_counts(EN, [dict(one, llm_rerank_score=1), two])
    assert not paired_counts(
        EN, [dict(one, content=one["content"] + two["content"]), two]
    )
    for change in ("planned", "not done", "if approved", "ZX-73", "example"):
        altered = one["content"].replace("validation complete", change)
        assert not paired_counts(EN, [dict(one, content=altered), two])
