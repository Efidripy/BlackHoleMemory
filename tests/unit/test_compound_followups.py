"""A follow-up must cite its own answer for the same subject."""

from types import SimpleNamespace

import pytest

from blackholememory import retrieval_parts as parts
from blackholememory.memory_search_compact import (
    apply_abstain,
    compact_search_response,
    finalize_search_response,
)

QUERY = "How do I restart Vega and where are its logs?"
START = "Restart Vega with the launcher."
LOGS = "Vega logs are stored on disk."


def hit(text, **meta):
    return {"content": text, "metadata": {"project": "demo", **meta}}


def page(rows, query=QUERY, status="confident"):
    decision = parts.assess_parts(query, rows, {"status": status})
    return {"query": query, "memories": rows, "answerability": decision}


@pytest.mark.parametrize(
    "query,first,second",
    [
        (QUERY, START, LOGS),
        ("Где журналы Vega и как её перезапустить?", LOGS, START),
        (
            "Как перезапустить службу «Тихая Вега» и на каком порту она слушает?",
            "Перезапустить службу «Тихая Вега» можно кнопкой.",
            "«Тихая Вега» слушает на порту 5200.",
        ),
        (
            "How do I restart the Blue Heron service and what port does it use?",
            "Restart the Blue Heron service with the launcher.",
            "Blue Heron uses port 5200.",
        ),
    ],
)
def test_only_the_named_subject_can_answer_a_followup(query, first, second):
    rows = [
        hit(first),
        hit("Orion logs are on disk."),
        hit("Orion uses port 6100."),
        hit(second),
    ]
    response = page(rows, query)
    signals = response["answerability"]["signals"]
    assert signals["parts"]["positions"] == [1, 4]
    ref = signals["part_evidence"][1]
    assert second[ref["start"] : ref["end"]] == second
    assert parts.rank_parts(query, rows)[1] is rows[3]


@pytest.mark.parametrize(
    "wrong",
    [
        hit("Orion logs are stored on disk."),
        hit("Vega is ready and Orion logs are on disk."),
        hit("Vega logs are not on disk."),
        hit("Vega logs."),
        hit("Questions: " + LOGS),
        hit(LOGS, project="other"),
        hit(LOGS, llm_rerank_score=3),
        hit(LOGS, possible_conflict=True),
        hit(LOGS, lifecycle="archived"),
    ],
)
@pytest.mark.parametrize("detail", ["compact", "full"])
def test_partial_page_marks_only_the_visible_citation(wrong, detail):
    result = finalize_search_response(
        page([hit(START), wrong]), SimpleNamespace(detail=detail)
    )
    decision = result["answerability"]
    assert decision["status"] == "weak" and decision["reason"] == "incomplete_parts"
    assert decision["signals"]["parts"]["positions"] == [1, None]
    assert result["memories"][0]["confirmed_parts"] == [1]
    assert "confirmed_parts" not in result["memories"][1]
    assert "confirmed_parts" not in wrong


def test_multiple_names_and_explicit_names_are_not_substituted():
    query = "Где журналы Vega и Orion и как её перезапустить?"
    clauses = parts.split_parts(query)
    assert parts.resolved_parts(clauses) == clauses
    assert (
        page([hit(START)], query)["answerability"]["signals"]["parts"]["positions"][1]
        is None
    )
    clauses = ["How do I restart Vega", "where are its logs for Orion"]
    assert parts.resolved_parts(clauses) == clauses


def test_followup_chain_keeps_original_keys_and_does_not_promote_a_refusal():
    query = QUERY[:-1] + " and what port does it use?"
    clauses = parts.split_parts(query)
    assert parts.resolved_parts(clauses) == [
        "How do I restart Vega",
        "where are Vega logs",
        "what port does Vega use",
    ]
    assert clauses[1] == "where are its logs"
    result = page([hit(START), hit(LOGS), hit("Vega uses port 8100.")], query, "none")
    assert result["answerability"]["signals"]["parts"]["covered"] == 3
    assert all(
        "confirmed_parts" not in row
        for row in compact_search_response(result)["memories"]
    )
    hidden = apply_abstain(result, SimpleNamespace(abstain=True))
    assert (
        not hidden["memories"]
        and "part_evidence" not in hidden["answerability"]["signals"]
    )


def test_compact_excerpt_never_labels_an_omitted_clause():
    text = START + " A long unrelated passage." * 20 + " " + LOGS
    result = page([hit(text)])
    both = compact_search_response(result, snippet_chars=80)["memories"][0]
    assert both["snippet"] == f"{START} … {LOGS}" and both["has_more"]
    assert both["confirmed_parts"] == [1, 2]
    short = compact_search_response(result, snippet_chars=len(START))["memories"][0]
    assert short["snippet"] == START and short["confirmed_parts"] == [1]
    assert (
        "confirmed_parts"
        not in compact_search_response(result, snippet_chars=9)["memories"][0]
    )


def test_question_boundaries_preserve_reported_speech():
    assert parts.split_parts("Где журнал и как сообщить, что работа закончена?") == [
        "Где журнал",
        "как сообщить что работа закончена",
    ]
    assert parts.split_parts("Where is the office, and do I need a pass?") == [
        "Where is the office",
        "do I need a pass",
    ]


@pytest.mark.parametrize("count", [0, 1, 2, 3, 5, 23, 24, 25])
def test_initial_coverage_reuses_ranking_evidence(monkeypatch, count):
    rows = [hit(START), hit(LOGS, project="other"), *[hit("Noise.")] * count, hit(LOGS)]
    if count < 3:
        rows = rows[:count]
    ranked = parts.rank_parts(QUERY, rows)
    expected = parts.assess_parts(QUERY, ranked[:3], {})["signals"]["parts"]
    original = parts._coverage
    calls = []

    def counted(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(parts, "_coverage", counted)
    assert parts.initial_coverage(QUERY, rows) == expected
    assert len(calls) == 1
