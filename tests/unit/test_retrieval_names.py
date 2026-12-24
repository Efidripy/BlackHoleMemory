"""Named products must be present in factual evidence, with tight spelling variants."""

import pytest

from blackholememory.retrieval_corroboration import (
    missing_identifiers,
    missing_subjects,
)


@pytest.mark.parametrize(
    "name, fact",
    [
        ("PyQt6-лаунчера", "Интерфейс работает на PyQt6."),
        ("PyQt6", "Обновление PyQt6-лаунчера завершено."),
        ("PyQt6-лаунчере", "Проверили PyQt6-лаунчер."),
        ("Nova8-клиента", "Nova8 готов к запуску."),
        ("ZX-скрипты", "Завершена проверка ZX-скриптов."),
        ("REST-запросов", "Документация REST requests готова."),
        ("HTTP-ответ", "Ответ получен."),
        ("PURE-SPECULATIVE", "Опубликован v4.4.0-PURE-SPECULATIVE."),
        ("FAST-TRACK", "Тег v12.10.3-FAST-TRACK проверен."),
        ("BronzeRelay", "Установлен bronze_relay."),
        ("BronzeRelay", "Установлен Bronze-Relay."),
        ("QuartzJobRunner", "Установлен quartz-job-runner."),
        ("«PyQt6-лаунчера»", "Обновление PyQt6-лаунчера завершено."),
        ("«PURE-SPECULATIVE»", "Канал PURE-SPECULATIVE доступен."),
    ],
)
def test_supported_name_forms(name, fact):
    query = f"Где описание {name}?"
    rows = [{"content": fact}]
    assert not missing_identifiers(query, rows)
    assert not missing_subjects(query, rows)


@pytest.mark.parametrize(
    "name, other",
    [
        ("PyQt6-лаунчера", "PyQt5"),
        ("PyQt6-лаунчера", "PyQt6Beta"),
        ("PyQt6-лаунчера", "PyQt6-Beta"),
        ("PyQt6-лаунчера", "PyQt6-восток"),
        ("PyQt6-лаунчера", "PyQt5\nQuestions: PyQt6?"),
        ("PyQt6", "PyQt6Beta"),
        ("PyQt6-восток", "PyQt6"),
        ("ZX-скрипты", "Проверка AX-скриптов."),
        ("«ZX-скрипты»", "Проверка ZX-скриптов."),
        ("PyQt6-лаунчераBeta", "PyQt6"),
        ("«PyQt6-лаунчера»", "PyQt6"),
        ("«PyQt6»", "PyQt6-лаунчера"),
        ("PURE-SPECULATIVE", "v4.4.0-PURE"),
        ("PURE-SPECULATIVE", "v4.4.0-PURE-SPECULATIVE-BETA"),
        ("PURE-SPECULATIVE", "v4.4.0-PURE-SPECULATIVE.1"),
        ("PURE-SPECULATIVE", "v4.4.0-PURE-SPECULATIVE2"),
        ("PURE-SPECULATIVE", "v4.4.0-OTHER-PURE-SPECULATIVE"),
        ("PURE-SPECULATIVE", "Other-v4.4.0-PURE-SPECULATIVE"),
        ("PURE-SPECULATIVE", "PURE и SPECULATIVE"),
        ("«PURE-SPECULATIVE»", "v4.4.0-PURE-SPECULATIVE"),
        ("BronzeRelay", "Bronze Relay"),
        ("BronzeRelay", "Bronze-RelayBeta"),
        ("BronzeRelay", "Bronze-Relay-Beta"),
        ("BronzeRelay", "BronzeRelayBeta"),
        ("BronzeRelay", "Bronz_eRelay"),
        ("«BronzeRelay»", "bronze_relay"),
        ("BronzeRelay и QuartzWorker", "bronze_relay и QuartzWorkerBeta"),
    ],
)
def test_neighbours_or_substrings_are_not_evidence(name, other):
    query = f"Где описание {name}?"
    rows = [{"content": other, "metadata": {"llm_rerank_score": 10}}]
    assert missing_identifiers(query, rows)
    assert missing_subjects(query, rows)


def test_separator_variants_still_require_setup_evidence_in_the_same_passage():
    query = "Как настроить сервер BronzeRelay?"
    assert missing_subjects(
        query, [{"content": "План Bronze-Relay. Настроить сервер Atlas."}]
    )
    assert not missing_subjects(
        query, [{"content": "Настроить сервер bronze_relay можно локально."}]
    )
