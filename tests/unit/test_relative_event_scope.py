"""Calendar and relative anchors qualify events, not unrelated settings."""

from datetime import datetime, timezone

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import plan_scope
from blackholememory.retrieval_time import assess_time, parse_time


@pytest.mark.parametrize(
    "query",
    [
        "Какой оркестр выступил в мае 2013-го и где его наградили?",
        "Почему в апреле 2012-го пришлось перенести концерт и где его провели?",
        "Сколько посетителей пришло на ярмарку весной 2016-го?",
        "Кто нашёл старую рукопись в 2008-м и куда её передали?",
        "Кто в 2011‑м выиграл кубок?",
        "Кто нашёл чемодан на прошлой неделе?",
        "Кто нашёл письмо три дня назад и куда его передали?",
        "Сколько саженцев посадили прошлой осенью?",
        "How late was the coastal train in 2006 and what held it up?",
        "Which team won the derby yesterday?",
        "Who held the trophy last winter?",
        "How many people attended the ceremony two weeks ago?",
    ],
)
def test_past_action_and_anchor_stay_within_explicit_filters(query):
    original = Request(query=query, project="demo")
    planned, scope, inferred = plan_scope(original)
    assert inferred and scope.scope == "all" and original.history_scope is None
    assert (
        planned.project == "demo"
        and not planned.include_archived
        and not planned.include_logs
    )
    for fields in (
        {"history_scope": "current"},
        {"history_scope": "recent"},
        {"include_historical": False},
        {"freshness_days": 14},
        {"as_of": "2013-04-04"},
        {"projects": ["demo"]},
    ):
        scoped = Request(query=query, **fields)
        planned, _, inferred = plan_scope(scoped)
        assert not inferred and planned is scoped


@pytest.mark.parametrize(
    "query",
    [
        "Кто нашёл ошибку в 2012-м релизе?",
        "Кто нашёл ошибку в 2012-м-preview?",
        "Кто нашёл ошибку в 2012-м.1?",
        "Кто нашёл ошибку в TASK-2012-м?",
        "Кто нашёл ошибку в версии 2012.1?",
        "Кто нашёл ошибку в версии 3.2 прошлой осенью?",
        "Кто нашёл письмо в 2998-м?",
        f"Кто нашёл письмо весной {datetime.now(timezone.utc).year}-го?",
        "Что было в настройках в 2998-м?",
        "Кто нашёл рукопись в 2014-м и где её найти?",
        "Кто нашёл письмо вчера и где оно сейчас?",
        "Где хранится документ, который нашли вчера?",
        "Кто отвечает за музей, который основали вчера?",
        "Кто планировал открыть мастерскую прошлой осенью?",
        "Кто нашёл скрипт в 2014-м? Где его установили?",
        "Who held the trophy last year and who runs the team?",
        "Who won the race yesterday and who will receive the trophy?",
        "Where is the trophy the school won last year?",
        "Who changed the current settings yesterday?",
        "Which settings were active last week?",
        "Who won the race in 2015 and what held it up in 2997?",
        "How many customers attended the planned opening yesterday?",
        "Who found the missing maps in 2018.2?",
    ],
)
def test_no_calendar_permission_for_other_intent(query):
    assert not plan_scope(Request(query=query))[2]


def test_ordinal_year_needs_an_explicit_matching_event():
    query = "Что было в летнем лагере в 2014-м?"
    assert parse_time(query).event_year == 2014
    req = Request(query=query)
    for date, expected in (
        ("2014 году", True),
        ("2014-м", True),
        ("2015-м", False),
        ("2014-preview", False),
    ):
        row = {"content": f"В летнем лагере в {date} состоялся турнир.", "score": 0.9}
        assert assess_time(req, [row])["signals"]["time_evidence"] is expected


@pytest.mark.parametrize(
    ("period", "statement", "expected"),
    [
        ("в июне", "в июне 2014 года", True),
        ("в июне", "12 июня 2014 года", True),
        ("в июне", "в сентябре 2014 года", False),
        ("в июне", "в 2014 году", False),
        ("летом", "летом 2014-го", True),
        ("летом", "осенью 2014 года", False),
    ],
)
def test_period_cannot_be_justified_by_year_alone(period, statement, expected):
    req = Request(query=f"Что было в летнем лагере {period} 2014-го?")
    row = {"content": f"В летнем лагере {statement} состоялся турнир.", "score": 0.9}
    assert assess_time(req, [row])["signals"]["time_evidence"] is expected


@pytest.mark.parametrize(
    "query",
    [
        "How much free time does the tour allow before the bus leaves?",
        "How long do we wait before the doors open?",
        "Which step comes before the final test?",
        "What can I do before breakfast?",
    ],
)
def test_present_order_has_no_prior_state(query):
    assert parse_time(query) is None
    assert not plan_scope(Request(query=query))[2]


@pytest.mark.parametrize(
    ("query", "kind"),
    [
        ("What did the passengers do before boarding?", "past"),
        ("How long was the wait before admission?", "past"),
        ("What do we know about the depot before it closed?", "past"),
        ("Which bus comes before and after the express?", "comparison"),
        ("What do we know about the terminal before 2014?", "past"),
        ("Which step comes before the final test in v3.4?", "version"),
    ],
)
def test_explicit_history_and_versions_survive_order_wording(query, kind):
    assert parse_time(query).intent == kind
