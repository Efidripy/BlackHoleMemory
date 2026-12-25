from datetime import datetime, timezone

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import plan_scope


@pytest.mark.parametrize(
    "query",
    [
        "In the winter of 1998, which city hosted the delegation?",
        "How many runners made it home during the 2012 relay?",
        "Which symbol marked the finish at the 2014 exhibition?",
        "Какая колонна шла впереди в мае 2011 года?",
        "Где в 2018 году проходила встреча и сколько часов тогда выделили?",
        "Сколько статей вошло в сборник за 2008 год?",
        "Кто вошёл в состав совета осенью 1999 года?",
    ],
)
def test_dated_narrative(query):
    request = Request(project="demo", query=query)
    planned, history, inferred = plan_scope(request)
    assert inferred and history.scope == "all"
    assert not planned.include_logs and not planned.include_archived
    assert request.history_scope is None
    assert not plan_scope(Request(query=query, history_scope="current"))[2]


@pytest.mark.parametrize(
    "query",
    [
        "Which hosted services at the 2013 conference?",
        "Which records marked for review in 2010?",
        "Which symbol marked the finish at the 2014.2 release?",
        "Which city hosted the delegation during the 2012 build?",
        "Who hosted the service in APP-2013?",
        "Who hosted the service in 2012-preview?",
        "Which city hosted the delegation in the winter of 2099?",
        f"Who hosted the delegation at the {datetime.now(timezone.utc).year} meeting?",
        "Which city hosted the delegation during the planned 2013 tour?",
        "Which city hosted the delegation in 2012 and who leads it now?",
        "In this scenario, which city hosted the delegation in 2012?",
        "Which setting marked the default in 2012?",
        "Где сейчас хранится сборник, в который вошло пять статей за 2013 год?",
        "Где проходила встреча по сценарию 2013 года?",
        "Кто вошёл бы в совет в 2014 году?",
        "Что вошло в версию 2016.2?",
        "Что вошло в TASK-2016?",
        "Какая настройка вошла в конфигурацию за 2016 год?",
        "Где проходила встреча в 2011 году и где находятся материалы?",
        "Какая колонна шла впереди в 2999 году?",
    ],
)
def test_non_event_or_unverified_year(query):
    assert not plan_scope(Request(query=query))[2]
