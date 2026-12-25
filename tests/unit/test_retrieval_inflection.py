import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_corroboration import missing_subjects
from blackholememory.retrieval_inflection import display_name_query
from blackholememory.retrieval_policy import evaluate


def source(text, **meta):
    return {"content": text, "project": "demo", "score": 0.9, "metadata": meta}


@pytest.mark.parametrize(
    "asked,recorded",
    [
        ("Радуги", "Радуга"),
        ("Кварца", "Кварц"),
        ("Апреле", "Апрель"),
        ("Западном", "Западный"),
        ("Соснах", "Сосны"),
    ],
)
def test_quoted_display_names_in_prose(asked, recorded):
    rows = [source(f"«{recorded}» хранит журнал в архиве.")]
    q = f"Где журнал у «{asked}»?"
    assert display_name_query(q, rows) == f"Где журнал у «{recorded}»?"
    decision = evaluate(Request(query=q, project="demo"), rows)
    assert (
        decision["status"] == "weak" and decision["reason"] == "inflected_display_name"
    )


@pytest.mark.parametrize(
    "q",
    [
        "Где журнал у «Радугин»?",
        "Где журнал у «Радуги-9»?",
        "Где журнал у «Raduga»?",
        "Где журнал у " + chr(96) + "Радуги" + chr(96) + "?",
        "Какой идентификатор у «Радуги»?",
        "Где журнал у «РАДУГИ»?",
        "Что такое «Радуги»?",
        "Что у «Радуги» и где журнал у «Радуга»?",
    ],
)
def test_nearby_names_and_code_are_not_aliases(q):
    assert display_name_query(q, [source("«Радуга» хранит журнал.")]) == q


def test_names_require_unambiguous_scoped_factual_sources():
    q = "Где журнал у «Кварца»?"
    for rows in (
        [source("Кварц нужен для часов.")],
        [source("Неизвестно.\nQuestions: «Кварц» хранит журнал?")],
        [source("«Кварц» хранит журнал.", llm_rerank_score=1)],
        [source("«Кварц» хранит журнал.", possible_conflict=True)],
        [source("«Кварц» хранит журнал."), source("«Кварцо» хранит журнал.")],
        [source("Заметка."), dict(source("«Кварц» хранит журнал."), project="other")],
    ):
        assert display_name_query(q, rows) == q


def test_question_words_do_not_erase_proper_names():
    rows = [source("Atlas stores logs. Beacon runs backup jobs.")]
    assert not missing_subjects(
        "Where are Atlas logs; Whose backup jobs run in Beacon?", rows
    )
    assert missing_subjects(
        "Where are Atlas logs; Whose backup jobs run in Solstice?", rows
    )


def test_title_can_identify_a_subject_only_for_a_matching_assertion():
    q = "Каков срок хранения журналов у «Кварца»?"
    title = "Кварц · правила хранения"
    fact = source("Срок хранения журналов — 14 суток.", raw_title=title)
    assert display_name_query(q, [fact]) == q.replace("Кварца", "Кварц")
    for other in (
        "Схема маршрутизации согласована.",
        "Next: хранение журналов 14 суток.",
        "Срок хранения журналов?",
        "Справка.\nQuestions: Каков срок хранения журналов?",
    ):
        assert display_name_query(q, [source(other, raw_title=title)]) == q
    assert display_name_query(q, [dict(fact, title="Проверка Пульса")]) == q
    assert (
        display_name_query(
            q, [source(fact["content"], raw_title=title, no_direct_answer=True)]
        )
        == q
    )


def test_title_cannot_borrow_the_topic_from_another_question():
    q = "Где настроить маршрутизатор у «Кварца»? Каков срок хранения журналов у «Гранита»?"
    row = source("Срок хранения журналов — 14 суток.", raw_title="Кварц")
    assert display_name_query(q, [row]) == q
