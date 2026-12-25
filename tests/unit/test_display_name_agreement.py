import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_corroboration import missing_subjects
from blackholememory.retrieval_inflection import (
    display_name_query,
    inflected_pair_query,
)
from blackholememory.retrieval_policy import evaluate


@pytest.mark.parametrize(
    "base, inflected",
    [
        ("Северный дворец", "Северного дворца"),
        ("Синий ларец", "Синему ларцу"),
        ("Морской каток", "Морским катком"),
        ("Тихий городок", "Тихом городке"),
        ("Горный поток", "Горном потоке"),
        ("Дальний уголок", "Дальнем уголке"),
        ("Пять башен", "Пяти башен"),
        ("Шесть скал", "Шести скалах"),
        ("Восемь рек", "Восьми рекам"),
        ("Десять стран", "Десятью странами"),
    ],
)
def test_quoted_mutations_require_agreement_in_both_directions(base, inflected):
    for requested, source in ((base, inflected), (inflected, base)):
        query = f"Какие часы работы у «{requested}»?"
        rows = [{"content": f"В расписании указано «{source}». Вход до шести."}]
        assert not missing_subjects(query, rows)


@pytest.mark.parametrize(
    "other",
    [
        "Северном дворца",
        "Северный дворце",
        "Северном творце",
        "Северном дворике",
        "Южном дворце",
        "Дворце Северном",
        "Северном дворце-2",
    ],
)
def test_fleeting_vowel_cannot_establish_identity_alone(other):
    assert missing_subjects(
        "Где вход в «Северный дворец»?", [{"content": f"В «{other}» вход с торца."}]
    )


@pytest.mark.parametrize("other", ["Шести скалами", "Пяти скалах", "Шести складах"])
def test_numeral_and_governed_noun_are_one_unit(other):
    assert missing_subjects(
        "Где вход в «Шесть скал»?", [{"content": f"В «{other}» вход с торца."}]
    )


def test_inflection_cannot_use_code_appendices_or_disjoint_sources():
    query = "Где вход в «Северный дворец»?"
    for rows in (
        [{"content": "В `Северном дворце` вход с торца."}],
        [{"content": "Справка.\nСинонимы: «Северном дворце»"}],
        [{"content": "«Северном»"}, {"content": "«дворце»"}],
    ):
        assert missing_subjects(query, rows)
    rows = [{"content": "В «Северном дворце» вход с торца."}]
    for prefix in ("literal", "exact spelling", "точное название", "дословная строка"):
        assert missing_subjects(f"{prefix} «Северный дворец»?", rows)
    assert (
        display_name_query(
            "Где `id` у «Гранита»?", [{"content": "«Гранит» хранит журнал."}]
        )
        == "Где `id` у «Гранита»?"
    )


def test_lexical_retry_uses_the_leading_assertion_and_preserves_quote_style():
    query = "Где в «Северном дворце» хранится журнал?"
    row = {
        "project": "demo",
        "content": 'В музее "Северный дворец" журнал хранится в архиве.',
    }
    expected = query.replace("Северном дворце", "Северный дворец")
    assert inflected_pair_query(query, [row]) == expected
    assert (
        inflected_pair_query(query, [{"project": "demo", "content": "Запись."}, row])
        == query
    )
    for metadata in (
        {"lifecycle": "archived"},
        {"project": "foreign"},
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"llm_rerank_score": 1},
    ):
        assert inflected_pair_query(query, [dict(row, metadata=metadata)]) == query
    for restricted in (
        f"Дословно {query}",
        f"Сравни с «Западный дворец». {query}",
        f"Для `demo` {query}",
    ):
        assert inflected_pair_query(restricted, [row]) == restricted


@pytest.mark.parametrize(
    "body",
    [
        "В музее «Северный дворец» открыта выставка.",
        "В музее «Северный дворец» открыта выставка. У «Кварца» журнал в архиве.",
        "В музее «Северный дворец» выставка, а у «Кварца» журнал в архиве.",
        "В музее «Северный дворец» открыта выставка.\nЖурнал находится в архиве.",
        "Журнал находится в архиве.\nСинонимы: «Северный дворец»",
        "«Северный дворец» и «Западный дворец» делят журнал.",
        "В музее «Северный творец» журнал в архиве.",
    ],
)
def test_lexical_retry_rejects_an_unrelated_topic_or_ambiguous_source(body):
    query = "Где в «Северном дворце» хранится журнал?"
    assert inflected_pair_query(query, [{"project": "demo", "content": body}]) == query


def test_lexical_retry_never_upgrades_to_confident_or_changes_the_request():
    query = "Когда начинается приём посетителей на смотровую площадку музея «Северный дворец»?"
    request = Request(query=query, project="demo")
    row = {
        "project": "demo",
        "score": 0.94,
        "content": "На смотровую площадку «Северного дворца» пускают с 10 часов.",
    }
    result = evaluate(request, [row])
    assert (result["status"], result["reason"]) == ("weak", "inflected_display_name")
    assert request.query == query
    result = evaluate(request, [dict(row, metadata={"possible_conflict": True})])
    assert result["reason"] != "inflected_display_name"
