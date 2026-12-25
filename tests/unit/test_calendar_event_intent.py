from datetime import datetime, timezone

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import plan_scope


@pytest.mark.parametrize(
    "query",
    [
        "Сколько денег волонтеры собрали в 2014 году?",
        "Какой музей весной 2013 года переехал в центр?",
        "Сколько деревьев посадили в октябре 2017 года и сколько прижилось?",
        "Кто в 2010 году провёл первый мастер-класс?",
        "Сколько писем успели прочитать летом 1997 года?",
        "Сколько книг читатели собрали в 1998?",
        "Кто выиграл турнир в 2012 году?",
        "How many passengers rode the ferry in 2011?",
        "Who won the regional cup in 2013?",
        "In 2009, who built the new bridge?",
        "When did the station reopen after repairs in 2005 and who cut the ribbon?",
        "Who won the race in 2008 and who rode the longest stage?",
        "Сколько заявок собрали в 2015 и кто выиграл конкурс?",
    ],
)
def test_past_calendar_events(query):
    req = Request(project="demo", query=query)
    planned, history, inferred = plan_scope(req)
    assert inferred and history.scope == "all"
    assert not planned.include_logs and not planned.include_archived
    assert req.history_scope is None
    for explicit in (
        {"history_scope": "current"},
        {"include_historical": False},
        {"freshness_days": 5},
        {"as_of": "2011-06-01"},
        {"projects": ["demo"]},
    ):
        restricted = Request(query=query, **explicit)
        assert plan_scope(restricted)[0] is restricted
        assert not plan_scope(restricted)[2]


@pytest.mark.parametrize(
    "query",
    [
        "How many passengers rode the ferry?",
        "Who won the round in 2016.2?",
        "Who won the round in v2016?",
        "Who won the round in ISSUE-2016?",
        "Who won the round in 2016-preview?",
        "Who won the round in 2016_version?",
        "Who won the round in 2016/17?",
        "Who won the round in 2016 build?",
        "Сколько пакетов собрали в версии 2016?",
        "Сколько пакетов собрали в 2016.3?",
        "Сколько пакетов собрали в TASK-2016?",
        "Сколько писем успеют прочитать летом 2997 года?",
        "Кто в 2010 году провёл мастер-класс и кто ведёт его сейчас?",
        "Сколько пакетов собрали в 2016-preview?",
        "Сколько средств планировали собрать в 2016?",
        "Сколько денег собрали по плану в 2016?",
        "Who won the planned election in 2017?",
        "Who won the scheduled race in 2017?",
        "Who won the tournament in 2099?",
        "When did the station reopen in 2999?",
        "When did the hall reopen in 2010 and who cut the ribbon in 2999?",
        "Who owns the trophy the captain won in 2016?",
        "Сколько денег планировали собрать в 2019 году?",
        "Who won in 2013 and who owns the venue?",
        "Сколько книг собрали в 2099 году?",
        f"Who won the race in {datetime.now(timezone.utc).year}?",
        "Where is the trophy won in 2016?",
        "Кто сейчас хранит деньги, которые собрали в 2016 году?",
        "Who won the race in 2016 and who leads the team?",
        "Who won the race in 2016 and how do I sign up?",
        "Who won in 2002? Who cut the ribbon?",
        "When did the hall reopen in 2010 and who will cut the ribbon?",
        "When did the hall reopen in 2010 and who cut the ribbon in 2099?",
        "Сколько денег собрали в 2015 году и где хранятся средства?",
        "Сколько денег собрали в 2015 году и сколько соберут завтра?",
        "What is the current year in 2016?",
        "Who uses the file won.txt in 2018?",
    ],
)
def test_year_is_not_permission(query):
    assert not plan_scope(Request(query=query))[2]
