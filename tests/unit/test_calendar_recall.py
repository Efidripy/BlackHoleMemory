"""Calendar scope is separate from the evidence needed to answer a question."""

from types import SimpleNamespace

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import plan_scope
from blackholememory.retrieval_time import assess_time, parse_time, rank_temporal


@pytest.mark.parametrize(
    "query",
    [
        "Откуда и куда переехали участники в 2004 году?",
        "Где и когда стартовал марафон летом 2006 года?",
        "Кто в 2011 году выиграл кубок и сколько зрителей пришло на финал?",
        "Сколько посетителей ушло в мае 2008 года?",
        "Что вышло 20 мая 2011 года?",
        "How many artists moved from the capital in 1996?",
        "Which teams joined the league in 2005 and how many fans attended?",
        "Who arrived at the airport in March 2001?",
    ],
)
def test_dated_events_share_a_predicate_or_a_year(query):
    original = Request(query=query, project="demo")
    updated, history, inferred = plan_scope(original)
    assert inferred and history.scope == "all"
    assert updated.include_historical and not updated.include_archived
    assert not updated.include_logs and original.history_scope is None
    for fields in (
        {"history_scope": "current"},
        {"include_historical": False},
        {"history_scope": "recent"},
        {"freshness_days": 3},
        {"valid_from": "2021-06-02"},
        {"as_of": "2021-06-02"},
    ):
        scoped = Request(query=query, project="demo", **fields)
        planned, _, inferred = plan_scope(scoped)
        assert planned is scoped and not inferred


@pytest.mark.parametrize(
    "query",
    [
        "Who joined in 2014 if the project passed review?",
        "Who joined in 2014 and who keeps the records?",
        "What are the settings for users who joined in 2015?",
        "Which volunteers moved to the new site in 2015 and who runs it now?",
        "Which teams joined in 2011-preview?",
        "Which teams joined in 2011.4?",
        "Who joined in 2011-03-15?",
        "Who joined in ISSUE-2011?",
        "Who joined in 2997?",
        "How many people attended the planned opening in 2016?",
        "Где настройки клиентов, которые пришли в 2015 году?",
        "Если гости пришли в 2015 году, сколько билетов нужно?",
        "Откуда и куда переехала команда в 2012 году и где она работает?",
        "Кто пришёл в 2013 году и какие условия действуют сейчас?",
        "Откуда и куда планировали переехать в 2007 году?",
        "Кто пришёл в 2013 году? Куда переехал клуб?",
        "Сколько гостей пришло в версии 2019?",
    ],
)
def test_other_intent_cannot_borrow_a_year(query):
    assert not plan_scope(Request(query=query))[2]


@pytest.mark.parametrize(
    ("query", "statement", "distractor"),
    [
        (
            "Кем работала Мария Зорина до перехода в школу в 2014 году?",
            "До перевода в школу в 2014 году Мария Зорина была бухгалтером.",
            "После перевода в школу в 2014 году Мария Зорина была директором.",
        ),
        (
            "Where did Amy Sanders work before joining Silver Hall in 2014?",
            "Before joining Silver Hall in 2014, Amy Sanders worked at the port.",
            "After joining Silver Hall in 2014, Amy Sanders worked in the library.",
        ),
    ],
)
def test_prior_job_requires_the_relation_and_year_in_one_statement(query, statement, distractor):
    assert parse_time(query).event_year == 2014
    req = SimpleNamespace(query=query)
    for body in (
        distractor,
        statement.replace("2014", "2013"),
        statement.replace("Мария", "Софья").replace("Amy", "Vera"),
        statement.replace("2014", "2015") + " In 2014 the school opened.",
        statement.replace("2014", "2014.2"),
    ):
        rows = [{"content": body, "score": 0.94, "valid_from": "2014-02-01"}]
        assert not assess_time(req, rows)["signals"]["time_evidence"]
    ranked = rank_temporal(query, [{"content": distractor}, {"content": statement}])
    assert ranked[0]["content"] == statement
    assert ranked[0]["metadata"]["time_evidence"]["basis"] == "date_mention"
    assert assess_time(req, ranked)["signals"]["time_evidence"]
