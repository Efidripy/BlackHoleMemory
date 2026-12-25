import asyncio
import json

import pytest

from blackholememory import llm_rerank as llm
from blackholememory.rerank_review import review_sources, verified_choice
from blackholememory.retrieval_budget import rerank_in_budget
from blackholememory.retrieval_readings import check_span
from blackholememory.retrieval_policy import historical_question

QUESTION = "Which plugin version was installed during AX-718?"
QUOTE = "Installed plugin version 3.8.1 with a backup."
BODY = (
    "title: AX-718 upgrade\ndone: " + QUOTE + "\nnext: Install version 9.0.0.\n"
    "Questions: Was 5.2.0 installed?\ndone: Installed version 5.2.0."
)


def test_past_relative_clause_cannot_expand_a_current_lookup():
    assert not historical_question("In the report that failed, which logs for Beacon?")
    assert historical_question(
        "In the report that failed, which logs did Beacon export?"
    )


@pytest.mark.parametrize(
    "reply, reason",
    [
        ({"id": 1, "quote": QUOTE}, "review_confirmed"),
        ({"id": 1, "quote": "Installed version 5.2.0."}, "review_declined"),
        ({"id": True, "quote": QUOTE}, "review_declined"),
        ({"id": 2, "quote": QUOTE}, "review_declined"),
        ({"id": 1, "quote": "Install version 9.0.0."}, "review_declined"),
        ({}, "review_declined"),
        (None, "review_failed"),
    ],
)
def test_second_opinion_is_extractive_and_cached(monkeypatch, reply, reason):
    calls = []

    async def post(client, endpoint, payload, timeout, parser):
        calls.append(payload)
        if len(calls) == 1:
            return [], [1], []
        assert 0 < timeout <= 6
        if reply is None:
            raise TimeoutError
        return parser(json.dumps(reply))

    llm.clear_rerank_cache()
    monkeypatch.setattr(llm, "_recorded_post", post)
    monkeypatch.setattr(llm, "_config", lambda: ("http://test", "example", 10, 1, 19))
    monkeypatch.setenv("BHM_LLM_RERANK_MODE", "listwise3")
    for cached in (False, True):
        trace = {}
        rows = asyncio.run(
            rerank_in_budget(
                llm.rerank_hits,
                QUESTION,
                [{"content": BODY}],
                llm.time.perf_counter(),
                diagnostics=trace,
            )
        )
        assert trace["reason"] == ("cache_hit" if cached else reason)
        assert bool(rows[0]["metadata"].get("no_direct_answer")) == (
            reason != "review_confirmed"
        )
    assert len(calls) == 2
    prompt = calls[1]["messages"][1]["content"]
    assert QUOTE in prompt and "5.2.0" not in prompt and "9.0.0" not in prompt


def test_review_does_not_inherit_missing_names_or_conflicts():
    assert not review_sources(
        QUESTION, [{"content": BODY.replace("AX-718", "AX-719")}], [1]
    )
    assert not review_sources(
        QUESTION, [{"content": BODY}, {"possible_conflict": True}], [1]
    )
    assert not review_sources(
        QUESTION, [{"content": BODY, "metadata": {"no_direct_answer": True}}], [1]
    )
    assert not review_sources(
        QUESTION + " And what was removed?", [{"content": BODY}], [1]
    )
    query = "How many focused tests passed for AX-718?"
    bad = "Full suite 32 passed"
    assert (
        verified_choice(
            json.dumps({"id": 1, "quote": bad}), query, {1: ["checks: " + bad]}
        )
        is None
    )


def test_named_component_tied_to_completed_check():
    query = "Сколько целевых тестов прошло при закрытии границ карантина test-vault в ZX-389?"
    body = (
        "title: ZX-389 test-vault\ndone: Implemented ZX-389 quarantine boundary.\n"
        "checks: Focused 17 tests passed; lint ok"
    )
    a, b = check_span(query, body)
    assert body[a:b] == "Focused 17 tests passed"
    assert not check_span(query, body.replace("test-vault", "other-vault"))
    assert not check_span(query, body.replace("ZX-389 test", "ZX-390 test"))
    assert not check_span(query, body.replace("quarantine", "plugin"))
    assert not check_span(query, body + "; Focused 18 tests passed")
    assert not check_span(query, body.replace("Focused", "Full"))


def test_optional_counter_review_must_quote_the_local_reading():
    from blackholememory.rerank_review import reconsider

    q = "How many focused tests passed for validator bounds in AX-82?"
    body = (
        "done: AX-82 validator bounds applied\nchecks: Focused 26 tests passed; docs ok"
    )
    records = [{"content": "done: AX-81 unrelated"}, {"content": body}]
    initial = ([1], [2], [])
    attempts = []

    async def post(client, endpoint, payload, timeout, parser):
        attempts.append(payload)
        return parser(json.dumps({"id": 2, "quote": quote}))

    def run():
        return asyncio.run(
            reconsider(initial, q, records, 8, post, None, "test", "example")
        )

    quote = "Focused 26 tests passed"
    assert run() == ([2, 1], [], [])
    quote = "Focused 13 tests passed"
    assert run() == initial
    records.append({"content": body.replace("26", "13")})
    assert run() == initial
    assert len(attempts) == 2
