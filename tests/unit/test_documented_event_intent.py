"""Recall decisions and past outcomes without widening explicit filters."""

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_corroboration import missing_identifiers
from blackholememory.retrieval_parts import split_parts
from blackholememory.retrieval_policy import historical_question, plan_scope
from blackholememory.retrieval_recall import concepts


@pytest.mark.parametrize(
    "query",
    [
        "Что предписывает ADR-274 для импорта?",
        "Какое правило допускается после AB-517?",
        "What limits applied after the March 13, 2025 migration?",
        "Under the AB-11 export policy, which documents require approval?",
        "For Orion, how did AB-11 change exports and how did AB-12 change imports?",
        "What went into P7.3 and what restrictions did P7.4 impose?",
        "Какие параметры появились в AB-57 и при каких условиях применяли AB-62?",
        "Сколько строк отправил обработчик после обновления и что затем изменила проверка?",
    ],
)
def test_documented_subjects_are_project_local(query):
    req = Request(project="demo", query=query)
    planned, history, inferred = plan_scope(req)
    assert history.include_historical and inferred
    assert (
        planned.project == req.project
        and not planned.include_archived
        and not planned.include_logs
    )
    for fields in (
        {"history_scope": "current"},
        {"include_historical": False},
        {"freshness_days": 4},
        {"projects": ["demo", "other"]},
        {"include_archived": True},
        {"memory_class": "semantic"},
    ):
        explicit = Request(query=query, **fields)
        assert plan_scope(explicit)[0] is explicit
        assert not plan_scope(explicit)[2]


@pytest.mark.parametrize(
    "query",
    [
        "Какая политика действует сейчас после AB-517?",
        "Как настроить импорт согласно ADR-274?",
        "What is required after the AB-11 change?",
        "What is the current policy under AB-11?",
        "What should we do according to policy AB-11?",
        "How to deploy after release AB-11?",
        "What did the policy require in AB-11 and where can I set it now?",
        "Что произошло в AB-11 и как исправить настройки?",
        "Which version is installed in AB-11?",
    ],
)
def test_task_labels_are_not_unconditional_history_consent(query):
    assert not historical_question(query)


def test_introductory_scope_is_not_a_third_question():
    assert (
        len(split_parts("For Atlas, how did AB-32 work and what did AB-45 add?")) == 2
    )
    assert (
        len(split_parts("Что изменили в AB-11 и при каких условиях приняли AB-12?"))
        == 2
    )
    assert not split_parts("Under the AB-39 policy, which actions require approval?")


@pytest.mark.parametrize(
    ("ru", "en"),
    [
        ("повторных", "retry"),
        ("перезагрузки", "reboot"),
        ("политике", "policy"),
        ("предупреждений", "warnings"),
        ("счётчиков", "counters"),
        ("контракте", "contract"),
    ],
)
def test_bilingual_candidate_hints(ru, en):
    assert concepts(ru) & concepts(en)


@pytest.mark.parametrize("code", ["orbit_cache_slot", "getOrbitStatus", "Nimbus38West"])
def test_name_must_not_be_inferred_from_its_components(code):
    query = f"Where is {code} documented?"
    assert missing_identifiers(
        query, [{"content": "Orbit cache slot and Nimbus 38 West"}]
    )
    assert not missing_identifiers(query, [{"content": f"Reference for {code}."}])


@pytest.mark.parametrize("name", ["AzureLynx_R7", "alpha_v2", "cachePool_aux_T93F"])
def test_versioned_resource_must_match_as_one_token(name):
    query = f"Which result was recorded for {name}?"
    for related in (name.replace("_", " "), name + "B", "old_" + name):
        assert missing_identifiers(query, [{"content": f"Result for {related}."}])
    assert not missing_identifiers(query, [{"content": f"Result for {name.upper()}."}])
