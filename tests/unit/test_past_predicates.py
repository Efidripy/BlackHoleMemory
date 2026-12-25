"""Only a dated past predicate can authorize automatic calendar recall."""

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import plan_scope


@pytest.mark.parametrize(
    "query",
    [
        "Кто поливал клумбы на выставке 2007 года?",
        "Какая бригада ремонтировала причал в 2004 году?",
        "По какой причине в феврале 2003 года группа отменила поездку и куда направилась?",
        "Кто в 1998 году организовал шествие и сколько зрителей было в зале?",
        "Who decorated the stage for the 2001 autumn fair?",
        "Which artist painted the banner at the 1995 festival?",
        "What delayed the 1997 expedition?",
        "Who coordinated the 2003 games and what was the prize?",
        "Which backups succeeded in 2004?",
        "Which exports passed during 2005?",
        "What changed in 2006?",
    ],
)
def test_dated_predicate(query):
    original = Request(query=query)
    planned, scope, inferred = plan_scope(original)
    assert inferred and scope.scope == "all"
    assert not planned.include_archived and not planned.include_logs
    assert original.history_scope is None
    for control in ({"history_scope": "current"}, {"include_historical": False}):
        scoped = Request(query=query, **control)
        assert plan_scope(scoped)[0] is scoped


@pytest.mark.parametrize(
    "query",
    [
        "Who decorated the stage?",
        "Кто поливал клумбы?",
        "Who decorated the stage for the 2998 fair?",
        "Who decorated the stage for the 2001.4 release?",
        "Who decorated the stage for the 2001 beta build?",
        "Who decorated the stage for the planned 2001 fair?",
        "Who decorated the stage for the 2001 fair if it rained?",
        "Who decorated the stage for the 2001 fair and who manages it?",
        "What are the settings for the 2001 event?",
        "Which painted banners at the 2001 fair?",
        "Where is the artist who painted the banner in 2001?",
        "Кто поливал бы клумбы на выставке 2007 года?",
        "Кто поливал клумбы на выставке 2007 года и где их найти?",
        "Кто поливал клумбы в 2007 году и кто за ними ухаживает?",
        "Какой журнал за 2007 год?",
        "Где оригинал за 2007 год?",
        "Что за материал в 2007 году?",
        "Which guests who visited the 2002 exhibition?",
        "Which files uploaded in 2002?",
        "Which backups are stored in 2002?",
        "Which backups will succeed in 2002?",
        "Which backups succeeded in 2998?",
        "Где лежат материалы, которые готовила группа в 2002 году?",
        "Кто оформлял настройки в 2002 году?",
        "Кто оформлял заявку в версии 2002.1?",
        "Кто оформлял заявку в 2002 году по плану?",
        "Кто оформлял заявку в 2002 году и где она сейчас?",
    ],
)
def test_calendar_reference_does_not_authorize_unrelated_intent(query):
    assert not plan_scope(Request(query=query))[2]
