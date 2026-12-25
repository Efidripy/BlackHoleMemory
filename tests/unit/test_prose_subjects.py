"""Keep distinct names apart even when their passages have high topic overlap."""

import pytest

from blackholememory.retrieval_corroboration import missing_subjects


@pytest.mark.parametrize(
    ("question", "passage"),
    [
        ("Когда отплывает теплоход Вереск?", "Теплоход Верест отплывает в семь."),
        ("Сколько рейсов из Армона?", "Из Армана два рейса."),
        ("На какой платформе поезд Вельдор?", "Поезд Вельдок на третьей платформе."),
    ],
)
def test_neighbour_is_not_a_name_match(question, passage):
    assert missing_subjects(question, [{"content": passage}])


@pytest.mark.parametrize(
    ("question", "passage"),
    [
        ("Сколько рейсов из Армона?", "Армон обслуживает два рейса."),
        ("Когда рейс из Армона?", "В Армоне рейс в семь."),
        ("Когда рейс из Армона?", "В Армане рейс в семь, из Армона в восемь."),
        ("Время начала?", "Временная площадка открывается в восемь."),
        ("When does Oakridge close on a Friday?", "Oakridge closes at 9 on Fridays."),
    ],
)
def test_agreement_and_grammatical_capitals(question, passage):
    assert not missing_subjects(question, [{"content": passage}])


def test_weekday_is_still_required():
    assert missing_subjects(
        "When does Oakridge close on a Friday?",
        [{"content": "Oakridge closes at 9 on Thursdays."}],
    )
