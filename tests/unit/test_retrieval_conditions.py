"""A rank gap is not proof of identity, conditions or measurement units."""

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_conditions import consensus_skip, mismatched_condition
from blackholememory.retrieval_policy import evaluate, plan_scope
from blackholememory.retrieval_time import parse_time


def hit(body, **fields):
    return dict(
        content=body,
        score=0.95,
        metadata=dict(
            project="demo",
            semantic_rank=1,
            lexical_rank=1,
            llm_rerank_score=10,
            **fields,
        ),
    )


@pytest.mark.parametrize(
    "query,text,kind",
    [
        (
            "What did Laurel Studio commission in 2018?",
            "Laurel Studio commissioned a mural in 2022.",
            "year",
        ),
        (
            "What time does the morning ferry leave?",
            "The evening ferry leaves at nine.",
            "condition",
        ),
        (
            "Как оплатить прокат велосипеда?",
            "Прокат самоката оплачивают в кассе.",
            "condition",
        ),
        (
            "Кто проверяет деревянные колёса на складе?",
            "Проверку стальных колёс на складе проводит механик.",
            "condition",
        ),
        ("Кто встречает гостей в порту?", "Гостей в порту встречает водитель.", None),
        (
            "Where is the Finch West Club based?",
            "The Finch East Club is based in York.",
            "name",
        ),
        ("Does the Orlin XR have a timer?", "The Orlin X has a timer.", "model"),
        (
            "Сколько стоит поездка в порт Каменный?",
            "Поездка в порт Каменка стоит 120 рублей.",
            "place",
        ),
        (
            "Where can I obtain the 80 ml kit?",
            "The 80 mg kit is in locker seven.",
            "unit",
        ),
        (
            "When does the summer program begin?",
            "The winter program starts in January.",
            "condition",
        ),
        (
            "What is the fee for a tandem boat?",
            "Single boats cost ten crowns.",
            "condition",
        ),
        (
            "Can I order wool through the Haven craft fair?",
            "At Haven, the local market takes orders for wool.",
            "object",
        ),
        (
            "Do repairs cover the Vista A5 folding table?",
            "Vista A5 sleeping bags can be repaired here.",
            "object",
        ),
        (
            "What time is the morning ferry?",
            "The morning ferry leaves at 8 and the evening ferry at 5.",
            None,
        ),
        ("Which plan applies in winter or summer?", "The summer plan applies.", None),
        (
            "Does the Ledger KB have a timer?",
            "Ledger KB and Ledger KA have a timer.",
            None,
        ),
        ("Is the 15 kg kit available?", "The 15 kg kit has a 15 ml sample.", None),
    ],
)
def test_distinguishing_constraints(query, text, kind):
    rows = [hit(text)]
    assert mismatched_condition(query, rows) == kind
    if kind:
        assert consensus_skip(query, rows) == "condition_mismatch"
        assert evaluate(Request(query=query, project="demo"), rows)["status"] == "none"


def test_same_year_does_not_transfer_evidence_between_objects():
    q = "Where did Fernbridge School move its pottery collection in 2017?"
    lead = hit("Fernbridge School moved its pottery collection to Salem in 2019.")
    unrelated = hit("Fernbridge School moved its textile collection to Dover in 2017.")
    correct = hit("In 2017 Fernbridge School moved its pottery collection to Rome.")
    assert mismatched_condition(q, [lead, unrelated]) == "year"
    assert mismatched_condition(q, [lead, correct]) is None
    assert consensus_skip(q, [lead, correct]) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"lifecycle": "archived"},
        {"no_direct_answer": True},
        {"open_temporal_conflict": True},
        {"valid_to": "2001-01-01T00:00:00Z"},
    ],
)
def test_ineligible_tail_does_not_supply_missing_evidence(fields):
    q = "When is the morning tour of Elm Cottage?"
    rows = [
        hit("Evening tours of Elm Cottage start at 6."),
        hit("The morning tour of Elm Cottage starts at nine.", **fields),
    ]
    assert mismatched_condition(q, rows) == "condition"
    assert (
        mismatched_condition(
            q, [hit("Evening tours of Elm Cottage start at 6.", possible_conflict=True)]
        )
        is None
    )


@pytest.mark.parametrize(
    "q",
    [
        "Из-за чего в январе 2021 года артель «Северный дом» отложила поставку и чем выручила соседей?",
        "С чего начался фестиваль весной 2018-го и куда увезли декорации?",
        "What did the academy purchase at the 2018 fair and who paid for it?",
        "Who stepped in for the actor on the troupe's 2017 tour?",
        "What became of the scenery when the gallery closed in 2018?",
    ],
)
def test_coordinated_past_events_do_not_override_explicit_current(q):
    assert plan_scope(Request(query=q, project="demo"))[2]
    assert not plan_scope(Request(query=q, project="demo", history_scope="current"))[2]


def test_present_deadline_is_not_a_past_event():
    assert parse_time("How can I cancel a booking before the shop closes?") is None
    assert parse_time("What was the price before the shop closed?") is not None


def test_deadline_is_bound_to_the_same_action():
    q = "Can guests enter before registration?"
    assert (
        mismatched_condition(q, [hit("Guests can enter after registration.")])
        == "boundary"
    )
    assert (
        mismatched_condition(q, [hit("Guests can enter before registration.")]) is None
    )
    assert (
        mismatched_condition(
            "Есть ли скидка до открытия?",
            [hit("Скидка доступна только после открытия.")],
        )
        == "boundary"
    )


def test_unit_translation_is_not_a_substitution():
    assert (
        mismatched_condition(
            "Is the 15 kg kit available?", [hit("Есть набор весом 15 кг.")]
        )
        is None
    )


def test_closed_office_can_supply_a_separate_before_opening_answer():
    q = "Where can I collect a museum pass before opening?"
    lead = hit("After opening, collect your museum pass at reception.")
    other = hit("While the building is closed, collect your museum pass at the gate.")
    assert mismatched_condition(q, [lead]) == "boundary"
    assert consensus_skip(q, [lead, other]) is None
    assert (
        mismatched_condition(
            q, [lead, hit("While the garage is closed collect a bus pass.")]
        )
        == "boundary"
    )
