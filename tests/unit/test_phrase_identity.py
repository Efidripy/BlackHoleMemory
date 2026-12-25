import pytest

from blackholememory.retrieval_corroboration import missing_subjects
from blackholememory.retrieval_time import parse_time


@pytest.mark.parametrize(
    "body",
    [
        "У мастерской «Синий ветер» лимит 8.",
        "У мастерской «Красный туман» лимит 8.",
        "Синий и туман обсуждались вместе.",
        "Синий туманок закрыт.",
        "Лимит 8.\nВопросы: открыт ли «Синий туман»?",
        "Лимит 8.\nСинонимы: Синий туман",
    ],
)
def test_quoted_phrase_cannot_be_substituted(body):
    q = "Каков лимит мастерской «Синий туман»?"
    assert missing_subjects(
        q, [{"content": body}, {"title": "Синий", "content": "туман"}]
    )
    assert not missing_subjects(q, [{"content": "У мастерской СИНИЙ  ТУМАН лимит 8."}])


def test_weekday_is_required_and_only_normalized_as_a_day():
    q = "When does Beacon close on Fridays?"
    assert not missing_subjects(q, [{"content": "Beacon closes on Friday at noon."}])
    assert missing_subjects(q, [{"content": "Beacon closes on Tuesday at noon."}])
    assert missing_subjects("Who runs Fridays?", [{"content": "Friday operations."}])


def test_gerund_orders_steps_without_requesting_a_previous_state():
    assert not parse_time("What must I check before opening the gate?")
    assert parse_time("What was required before opening the gate?").intent == "past"
    assert parse_time(
        "What should I compare before and after the migration?"
    ).comparison


@pytest.mark.parametrize(
    "requested, source",
    [
        ("Дальнему острову", "Дальний остров"),
        ("Старого маяка", "Старый маяк"),
        ("Песню дождя", "Песни дождя"),
        ("Вечерней звезде", "Вечерняя звезда"),
        ("Морскими волнами", "Морские волны"),
        ("Малой студии", "Малая студия"),
        ("Ночным городам", "Ночные города"),
    ],
)
def test_quoted_display_names_keep_each_word_in_order(requested, source):
    q = f"Какие часы работы у «{requested}»?"
    assert not missing_subjects(q, [{"content": f"В «{source}» вход до шести."}])
    assert missing_subjects(
        q, [{"content": f"В «{' '.join(reversed(source.split()))}» вход до шести."}]
    )
    assert missing_subjects(q, [{"content": f"Вопросы: когда открыт «{source}»?"}])
    assert missing_subjects(q, [{"content": f"В «{source} Юг» вход до шести."}])
    assert missing_subjects(
        f"Где дословно встречается «{requested}»?", [{"content": f"«{source}»"}]
    )
