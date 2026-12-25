import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_inflection import display_name_query
from blackholememory.retrieval_policy import plan_scope
from blackholememory.retrieval_time import parse_time


@pytest.mark.parametrize(
    "query",
    [
        "Who opened the original museum and in which year did it happen?",
        "Откуда стартовал и где завершился поход в 2008 году?",
        "Когда открылся первый каток и сколько касс тогда работало?",
        "Сколько свечей зажгли на открытии в 2009 году?",
    ],
)
def test_completed_events_respect_explicit_filters(query):
    assert plan_scope(Request(query=query))[2]
    assert not plan_scope(Request(query=query, history_scope="current"))[2]


@pytest.mark.parametrize(
    "query",
    [
        "Кто открылся вчера и где сейчас работает касса?",
        "Откуда стартовал и где завершился поход в 2998 году?",
        "Who opened the gallery and who runs it now?",
        "What is the price of an opened package?",
        "Who opened the exhibition in 2998?",
        "Who opened the office on January 4, 2998?",
        "What happens when closed doors reopen?",
    ],
)
def test_current_and_future_questions_remain_scoped(query):
    assert not plan_scope(Request(query=query))[2]


def test_threshold_and_sort_order_are_not_past_states():
    assert parse_time("How many orders were submitted before staff can leave?").intent == "past"
    assert parse_time("How fast can I drive before the alarm has to sound?") is None
    assert parse_time("Is punctuation sorted before or after numbers?") is None
    assert parse_time("What was the speed before the change?").intent == "past"
    assert parse_time("What was sorted before or after numbers?").intent == "past"


def test_source_can_inflect_a_quoted_noun_but_not_code_or_another_subject():
    for query, source in (
        ("Где находится «Альфа»?", "Компания «Альфы» находится в Твери."),
        ("Какие цвета у «Альфы»?", "Открыт доступ в «Альфу»."),
    ):
        assert display_name_query(query, [{"content": source}]) == query
    q = "Какова глубина пруда в посёлке «Берег»?"
    row = {"project": "demo", "content": "В «Береге» глубина пруда 4 м."}
    assert display_name_query(q, [row]) == q.replace("Берег", "Береге")
    assert display_name_query(q.replace("посёлке", "идентификаторе"), [row]).endswith(
        "«Берег»?"
    )
    assert display_name_query(q, [dict(row, content="В «Береговом» глубина 4 м.")]) == q
    assert display_name_query(q, [dict(row, no_direct_answer=True)]) == q
