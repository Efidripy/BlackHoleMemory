"""Historical intent and admission to the scorer are separate decisions."""

from copy import deepcopy

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_decisions import reserve_decisions
from blackholememory.retrieval_policy import historical_question, plan_scope


def _row(text, project="demo", **metadata):
    return {"memory": text, "score": 0.6, "metadata": {"project": project, **metadata}}


def _background():
    return [_row(f"Service audit {i}.") for i in range(10)]


@pytest.mark.parametrize(
    "query,account",
    [
        (
            "What caused the Orion ranking regression, and how was it fixed?",
            "Причина регрессии ранжирования Orion — штраф за длину, исправили вес.",
        ),
        (
            "Как устранили регрессию «Atlas search» и какого результата добились?",
            "Fixed Atlas search regression by disabling the old cache. Result: 8/9.",
        ),
        (
            "Как изменилась точность в эксперименте с гибридным поиском и чем он закончился?",
            "Hybrid retrieval improved precision to 83%.",
        ),
        (
            "Какая архитектурная причина заставила команду разделить запись и чтение?",
            "Разделили запись и чтение из-за взаимных блокировок.",
        ),
        (
            "Почему выбрали Vega?",
            "Decision: selected Vega. Rationale: bounded write latency.",
        ),
        (
            "Why did we choose Orion for storage?",
            "Для хранения выбрали Orion, поскольку он поддерживает репликацию.",
        ),
        (
            "Почему отказались от Sirius в пользу Vega?",
            "Chose Vega instead of Sirius because the latter required a network.",
        ),
    ],
)
def test_past_accounts_reach_scorer_without_changing_scores_or_membership(
    query, account
):
    req = Request(query=query, project="demo")
    _, scope, inferred = plan_scope(req)
    assert inferred and scope.include_historical and not req.include_historical
    rows = _background() + [_row(account)]
    before = deepcopy(rows)
    ranked = reserve_decisions(query, "demo", rows)
    assert ranked == [rows[0], rows[-1], *rows[1:-1]]
    assert ranked[1] is rows[-1] and rows == before
    assert reserve_decisions(query, "demo", ranked) == ranked


@pytest.mark.parametrize(
    "query",
    [
        "Почему сейчас выбрали Orion?",
        "Как исправили сбой Orion и где найти журнал?",
        "Какую архитектуру выберут для Orion в будущем?",
        "Что будет, если Orion уже выбрали?",
        "Why should we choose the storage that Orion selected?",
        "What caused the outage and how do we restore the service?",
        "What will we do if Orion caused a regression?",
        "How will we handle the 2027 incident if Orion caused it?",
        "Why is Orion used for storage today?",
        "Why choose Orion for storage?",
    ],
)
def test_status_future_and_mixed_requests_keep_scope_and_order(query):
    rows = _background() + [
        _row("Orion was chosen for storage because it is portable.")
    ]
    assert not historical_question(query)
    assert reserve_decisions(query, "demo", rows) is rows


@pytest.mark.parametrize(
    "filters",
    [
        {"history_scope": "current"},
        {"include_historical": False},
        {"event_role": "decision"},
        {"freshness_days": 5},
        {"as_of": "2025-03-14"},
    ],
)
def test_explicit_scope_wins_over_compound_question(filters):
    query = "What caused the outage and how was it fixed?"
    req = Request(query=query, project="demo", **filters)
    planned, _, inferred = plan_scope(req)
    assert planned is req and not inferred


def test_protected_and_foreign_positions_are_fixed():
    account = "Selected Orion because it supports snapshots."
    protected = [
        _row(account, project="other"),
        _row(account, reviewed_relevance=True),
        _row(account, no_direct_answer=True),
        _row(account, open_temporal_conflict=True),
        _row(account, llm_rerank_score=9),
        _row(account, llm_rerank_score=0),
        _row(account, time_evidence=True),
        {"project": "demo", "content": account, "possible_conflict": True},
    ]
    rows = [
        _row("Leader."),
        *protected[:3],
        _row("Noise."),
        *protected[3:],
        _row(account),
    ]
    ranked = reserve_decisions("Why was Orion selected?", "demo", rows)
    assert ranked[4] is rows[-1] and ranked[-1] is rows[4]
    assert all(ranked[i] is rows[i] for i in range(len(rows) - 1) if i != 4)


@pytest.mark.parametrize(
    "account",
    [
        "We chose Orion for storage.",
        "We chose Sirius for storage because it is cheap.",
        "Reason unknown for Orion storage.",
        "We should choose Orion for storage because it is cheap.",
        "Orion storage is local. We chose Sirius because it is cheap.",
        "Orion storage is local, but we chose Sirius because it is cheap.",
        "Why was Orion selected for storage because of cost?",
        "Questions: Was Orion selected for storage because of cost?",
        "Next: Orion chosen for storage because it is cheap.",
        "Notes.\nKeywords: Orion storage because cost.",
    ],
)
def test_reason_must_match_subject_in_factual_text(account):
    rows = _background() + [_row(account)]
    assert (
        reserve_decisions("Why was Orion selected for storage?", "demo", rows) is rows
    )
