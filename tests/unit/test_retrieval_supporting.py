from copy import deepcopy

import pytest

from blackholememory.retrieval_supporting import supporting_answer


BASE = {
    "status": "none",
    "reason": "low_query_coverage",
    "signals": {"top_score": 0.62},
}
QUERY = (
    "Which ADR clarified the default scheduler role for Orion and consolidated "
    "earlier engineering decisions about safe migration for new environments?"
)
BODY = (
    "ADR-0140 fixed the default scheduler role for Orion: execution runs under a "
    "limited worker account. The entry consolidated deployment rules."
)


def source(body=BODY, **metadata):
    return {
        "id": "test-item",
        "content": body,
        "score": 0.62,
        "metadata": {"semantic_rank": 2, "lexical_rank": 1, **metadata},
    }


def test_one_supported_candidate_in_first_three_can_promote_to_weak():
    base = deepcopy(BASE)
    rows = [source("Unrelated connection rules apply to the build."), source()]
    before = deepcopy(rows)
    result = supporting_answer(QUERY, rows, base)
    assert result == {
        "status": "weak",
        "reason": "supporting_passage_match",
        "signals": {"top_score": 0.62, "supporting_candidate_rank": 2},
    }
    assert base == BASE
    assert rows == before


@pytest.mark.parametrize(
    "base",
    [
        {"status": "weak", "reason": "partial_query_coverage", "signals": {}},
        {"status": "none", "reason": "revision_not_found", "signals": {}},
        {**BASE, "signals": {"possible_conflict": True}},
        {**BASE, "signals": {"open_temporal_conflict": True}},
        {**BASE, "signals": {"time_intent": "date", "time_evidence": False}},
    ],
)
def test_preserves_other_decisions_and_conflicts(base):
    assert supporting_answer(QUERY, [source()], base) is base


@pytest.mark.parametrize(
    "metadata",
    [
        {"llm_rerank_score": 4},
        {"llm_rerank_score": float("nan")},
        {"llm_rerank_score": "unknown"},
        {"possible_conflict": True},
        {"open_temporal_conflict": True},
        {"no_direct_answer": True},
        {"semantic_rank": 6},
        {"lexical_rank": 8},
    ],
)
def test_cannot_promote_an_ineligible_candidate(metadata):
    assert supporting_answer(QUERY, [source(**metadata)], BASE) is BASE


@pytest.mark.parametrize(
    "query",
    [
        QUERY.replace("Orion", "Orion Zephyr"),
        QUERY.replace("Orion", "Orion velvetEstuary"),
        QUERY.replace("Orion", "Orion v2.4.0"),
        QUERY.replace("Orion", "Orion item-999"),
        QUERY.replace("Orion", '"Orion deployment"'),
        QUERY.replace("Orion", "Orion NOT_PRESENT"),
    ],
)
def test_missing_literal_anchor_prevents_promotion(query):
    assert supporting_answer(query, [source()], BASE) is BASE


@pytest.mark.parametrize(
    "body",
    [
        QUERY,
        f"{QUERY.removesuffix('?')}. The document about shipping covers unrelated new material ADR-0140.",
        f"# {BODY}\nThe component is deployed behind a proxy.",
        f"Status: {BODY}\nThe component is deployed behind a proxy.",
        f"Синонимы: {BODY}",
        f"Introduction for a different scheduler.\n**Questions:** {BODY}",
        f"Introduction for a different scheduler.\n## Aliases\n{BODY}",
        BODY.replace("ADR-0140", "Policy"),
    ],
)
def test_no_support_from_question_echo_headers_appendix_or_missing_adr(body):
    row = {**source(body), "title": BODY}
    assert supporting_answer(QUERY, [row], BASE) is BASE


def test_cannot_combine_names_and_assertions_across_records():
    first = source("Orion is a component that ships with the regional distribution.")
    second = source(BODY.replace("Orion", "Triton"))
    assert supporting_answer(QUERY, [first, second], BASE) is BASE


def test_rank_four_is_ineligible():
    rows = [source("Legacy data remains in private storage.") for _ in range(3)]
    assert supporting_answer(QUERY, [*rows, source()], BASE) is BASE


def test_ru_case_inflections_can_contribute_alongside_a_literal_name():
    q = (
        "Какое правило действует для Claude после повторной неудачной приёмки "
        "задачи и кому передаётся исполнение?"
    )
    body = (
        "Правило Claude применяется при повторной неудачной приёмке задачи. "
        "Исполнение поручается другому участнику с новым сроком."
    )
    assert supporting_answer(q, [source(body)], BASE)["status"] == "weak"


def test_relevant_passage_does_not_override_explicitly_bad_first_grade():
    rows = [source("Other policies apply here.", llm_rerank_score=3), source()]
    assert supporting_answer(QUERY, rows, BASE) is BASE


def test_translated_assertion_needs_joint_leader_and_respects_quantities():
    query = "Какой лимит снимков задаёт политика основного хранилища?"
    text = "The primary storage snapshot policy sets a limit of 20 daily snapshots."
    row = source(text, semantic_rank=1, lexical_rank=1)
    assert supporting_answer(query, [row], BASE)["status"] == "weak"
    assert supporting_answer(query, [source(text)], BASE) is BASE
    row["content"] = "The primary storage snapshot policy describes general limits."
    assert supporting_answer(query, [row], BASE) is BASE
    row["content"] = "Questions: " + text
    assert supporting_answer(query, [row], BASE) is BASE


def test_dated_decision_requires_named_subject_assertion_and_unique_day():
    query = "Какую настройку Orion выбрали 15 ноября после неудачи запуска?"
    row = source(
        "Done: Orion startup failure resolved by enabling the compatibility adapter."
    )
    row["title"] = "2024-11-15 report"
    result = supporting_answer(query, [row], BASE)
    assert (
        result["status"] == "weak" and result["reason"] == "supporting_dated_assertion"
    )
    other = {**row, "title": "2023-11-15 earlier report"}
    assert supporting_answer(query, [row, other], BASE) is BASE
    for bad in (
        query.replace("Orion", "Zenith"),
        query.replace("15 ноября", "17 ноября"),
        query.replace("15 ноября", "15 ноября 2023"),
        query.replace("15 ноября", "15 ноября для узла 42"),
    ):
        assert supporting_answer(bad, [row], BASE) is BASE
    for body in (
        "Next: Orion startup failure will be investigated.",
        "Done: Orion startup failure?",
        "Questions: " + row["content"],
    ):
        assert supporting_answer(query, [{**row, "content": body}], BASE) is BASE
    row["metadata"]["no_direct_answer"] = True
    assert supporting_answer(query, [row], BASE) is BASE


def test_second_dated_source_uses_its_own_date_and_must_pass_both_channels():
    query = "Какую настройку Orion выбрали 15 ноября после неудачи запуска?"
    lead = source("Another service was restarted.", lexical_rank=14)
    lead["title"] = "2024-11-18 status"
    second = source(
        "Done: Orion startup failure resolved by enabling the compatibility adapter."
    )
    second["title"] = "2024-11-15 report"
    result = supporting_answer(query, [lead, second], BASE)
    assert result["signals"]["supporting_candidate_rank"] == 2
    assert result["status"] == "weak"
    assert (
        supporting_answer(query.replace("15 ноября", "18 ноября"), [lead, second], BASE)
        is BASE
    )
    second["metadata"]["llm_rerank_score"] = 4.6
    assert supporting_answer(query, [lead, second], BASE) is BASE
    second["metadata"].update(llm_rerank_score=9, lexical_rank=15)
    assert supporting_answer(query, [lead, second], BASE) is BASE
