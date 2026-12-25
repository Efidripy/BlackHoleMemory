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


@pytest.mark.parametrize(
    ("question", "passage", "missing"),
    [
        ("Как выехать из Сосниц?", "Между Сосницами и озером курсирует автобус.", False),
        ("Как выехать из Сосниц?", "В Сосницах есть станция.", False),
        ("Как выехать из Сосниц?", "В Соснинцах есть станция.", True),
        ("Где касса филиала «Яр»?", "Билеты продаёт филиал «Бор».", True),
        ("Где касса филиала «Яр»?", "Филиал Яр открыл вторую кассу.", False),
        ("Who runs the show called Coral Ridge?", "Coral Ridge is run by Kim.", False),
    ],
)
def test_complete_names_and_plural_places(question, passage, missing):
    assert missing_subjects(question, [{"content": passage}]) is missing


def test_cannot_assemble_a_title_from_different_documents():
    rows = [{"content": "Kim hosts Coral Waves."}, {"content": "Ridge Radio opened."}]
    assert missing_subjects("Who hosts the show titled Coral Ridge?", rows)
