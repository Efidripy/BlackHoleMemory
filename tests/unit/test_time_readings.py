"""Temporal readings require evidence for the requested precision."""

from types import SimpleNamespace

import pytest

from blackholememory.retrieval_time import assess_time, parse_time, rank_temporal


@pytest.mark.parametrize(
    "query",
    [
        "Что на складе упаковывают раньше, книги или посуду?",
        "Что моют раньше на кухне: тарелки или чашки и сколько воды берут?",
    ],
)
def test_present_choice_of_steps(query):
    assert parse_time(query) is None


@pytest.mark.parametrize(
    ("query", "kind"),
    [
        ("Что меняли раньше, кабель или разъём?", "past"),
        ("Что на складе упаковывают раньше и сейчас, книги или посуду?", "comparison"),
        ("Что моют раньше, пол или окна, и как давно?", "past"),
        ("Что моют раньше, пол или окна, в версии 2.4?", "version"),
        ("Что моют раньше, пол или окна, 2021-08-03?", "date"),
        ("Что было раньше, канал или мост?", "past"),
        ("What was the current default in 2014?", "comparison"),
        ("What was changed in release v2.4 in 2014?", "version"),
    ],
)
def test_existing_readings_survive(query, kind):
    intent = parse_time(query)
    assert intent.intent == kind
    assert intent.event_year is None


def evidence(query, body):
    rows = [{"content": body, "score": 0.94}]
    return assess_time(SimpleNamespace(query=query), rows)["signals"]["time_evidence"]


def test_bind_calendar_year_to_same_statement():
    q = "What was the winning color in the 2014 Arctic relay?"
    assert evidence(q, "In the 2014 Arctic relay, blue won.")
    for body in (
        "In the 2015 Arctic relay, blue won.",
        "The Arctic relay ended. In 2014 the race changed.",
        "In the 2014 Arctic relay, blue was expected to win.",
        "In 2014 the Arctic relay is currently red.",
        "Arctic relay ticket number 2014 was blue.",
        "In the 2014 and 2015 Arctic relay, blue won.",
    ):
        assert not evidence(q, body)


def test_date_question_needs_a_calendar_day():
    q = "For the Arctic relay in 2014, what was the date and how many runners competed?"
    count = {"content": "In 2014 the Arctic relay had 31 runners."}
    day = {"content": "The Arctic relay took place on April 3, 2014."}
    assert not evidence(q, count["content"])
    assert not evidence(q, "The Arctic relay took place on April 31, 2014.")
    assert not evidence(q, "The Arctic relay took place on April 3, 2015.")
    assert evidence(q, day["content"])
    ranked = rank_temporal(q, [count, day])
    assert ranked[0]["metadata"]["time_evidence"]["basis"] == "date_mention"
    assert ranked[1] == count


@pytest.mark.parametrize(
    "query",
    [
        "What was the Arctic relay in 2099?",
        "What was the age of the Arctic relay in 2014?",
        "What was the previous Arctic relay in 2014?",
        "What was planned for the Arctic relay in 2014?",
        "What was the default configuration of Arctic relay in 2014?",
        "What was the Arctic relay as of 2014?",
    ],
)
def test_year_alone_cannot_answer_other_time_requirements(query):
    assert not evidence(
        query, "In 2014 the Arctic relay ran. In 2099 the Arctic relay ran."
    )
