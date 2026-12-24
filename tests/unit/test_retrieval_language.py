"""Local bilingual evidence cannot bypass explicit identity or polarity."""

from __future__ import annotations

from copy import deepcopy

import pytest

from blackholememory.retrieval_language import (
    compare_language,
    language_bonus,
    vector_query,
)


def test_search_visibility_hint_is_bounded_and_requires_both_topic_and_action():
    for q in [
        "Почему скрыты результаты низкой релевантности?",
        "Why are low confidence results hidden?",
    ]:
        assert vector_query(q).startswith(q + " ")
        assert "answerability" in vector_query(q)
    for q in [
        "Скрыть файл",
        "Как оценить релевантность?",
        "Hidden result revision 54ac0da",
        "Hidden files in relevance search",
        "hide confidence results " + "x" * 400,
    ]:
        assert vector_query(q) == q


def test_negation_stays_with_its_own_named_subject():
    assert compare_language(
        "хранение памяти", "Atlas хранит память, Orion не используется."
    ).supported
    assert not compare_language(
        "хранение памяти", "Atlas не хранит память, Orion используется."
    ).safe


@pytest.mark.parametrize(
    ("query", "answer"),
    [
        (
            "Как восстановить резервную копию Qdrant?",
            "Qdrant backup restored successfully.",
        ),
        ("Как восстановить базу данных?", "Database recovery completed."),
        (
            "Где расположены журналы ошибок службы?",
            "Ошибки записываются в журнал сервиса.",
        ),
        ("Where can I find server logs?", "Журналы сервера лежат в каталоге."),
        ("Ошибка подключения к серверу", "Сервер отклонил соединение с ошибкой."),
        ("Как перезапустить API?", "Для перезапуска API выполните команду."),
        ("Как запустить службу?", "Service startup instructions."),
        ("Где хранятся журналы?", "Log storage overview."),
        ("Сервер с включённым кешем", "Включён кэш сервера."),
        ("How to configure the database?", "Настройки базы данных."),
        ("Пропала очередь задач", "Проверьте состояние очереди и задач."),
        ("Проверить версии плагинов", "Plugin version check."),
        ("Задержка поиска", "Retrieval latency."),
        ("Обновление драйверов", "Driver updates."),
        ("Сбой сервиса", "При сбое службы перезапустите агент."),
        ("Ветка репозитория", "Repository branch."),
        ("Журналы ошибок API", "API error log."),
        ("Qdrant restart after failure", "Перезапуск Qdrant после сбоя."),
        ("Включить поиск", "Search enabled."),
        ("Тайм-аут очереди сервиса", "Service queue timeout."),
        ("Резервное копирование сервера", "Server backups."),
        ("Запуск отключенного сервиса", "Start disabled service."),
        ("Как отключить кэш?", "Cache is disabled."),
    ],
)
def test_inflection_and_domain_translation(query, answer):
    match = compare_language(query, answer)
    assert match.safe and match.supported
    assert match.matched >= 2 and match.expanded
    assert match.coverage == pytest.approx(match.matched / match.total)
    assert 0 < language_bonus(query, answer) <= 0.12


@pytest.mark.parametrize(
    ("query", "answer"),
    [
        ("Как восстановить базу данных Qdrant?", "Database recovery for PostgreSQL."),
        ("How to restore the Kubernetes cluster?", "Restore the Docker cluster."),
        ("Release 2.1.1 backup", "Резервная копия релиза 2.1.10."),
        ("Release 2.1 backup", "Резервная копия релиза 2.1.1."),
        ("service_write error logs", "service_read error logs."),
        ("MCP server errors", "HTTP server errors."),
        ("Служба build-17 запуск", "Служба build-18 запущена."),
        ("Запуск сервера 23dcfec", "Запуск сервера 023dcfec."),
        ("Почему не запускается служба?", "Служба запускается."),
        ("Перезапуск сервера", "Сервер не перезапускать."),
        ("How to restart a service?", "Don't restart the service."),
        ("Как отключить кэш Redis?", "Кэш Redis включён."),
        ("Разрешено подключение агента", "Agent connection forbidden."),
        ("Включение поиска и кеша", "Отключение кеша и поиска."),
        ("Как запустить службу приложений?", "Остановите службу приложений."),
        ("Как установить драйвер сервера?", "Драйвер сервера удалён."),
        ("Search enabled", "Search."),
        ("C++ plugin error", "C# plugin errors."),
        ("C:/work/settings.json service logs", "C:/other/settings.json service logs."),
    ],
)
def test_identity_and_polarity_guards(query, answer):
    match = compare_language(query, answer)
    assert not match.safe and not match.supported
    assert language_bonus(query, answer) == 0


@pytest.mark.parametrize(
    ("query", "answer"),
    [
        ("Ошибка подключения Qdrant", "Вопросы: Ошибка подключения Qdrant"),
        (
            "Ошибка подключения Qdrant",
            "Рабочая запись.\nВопросы: Ошибка подключения Qdrant",
        ),
        (
            "Database recovery",
            "Old.\nQuestions: Database recovery\nQuestions: Database recovery",
        ),
        ("перезапуск службы", "Перезапуск.\nНовая служба."),
        ("восстановить базу данных", "recovery; database"),
        ("BHM API MCP", "BHM API MCP"),
        ("Какой статус проекта?", "Состояние проекта."),
        ("Как как как?", "Пример."),
        ("лог журнал logs", "logs"),
        ("индекс", "Индексация"),
        ("", "content"),
        ("a" * 513, "content"),
        ("Ошибка агента", "x" * 12288 + "\nОшибка агента"),
        ("поиск сервиса", "поиск " + "ф" * 1100 + " сервиса"),
        ("Как удалить сервис?", "Удалённый сервис настроен."),
        ("Кто проверил запуск?", "Перезапуск сервиса."),
    ],
)
def test_single_weak_coincidence_or_non_answer_not_supported(query, answer):
    assert not compare_language(query, answer).supported
    assert language_bonus(query, answer) == 0


def test_repeated_aliases_do_not_inflate_evidence_or_bonus():
    result = compare_language("журнал журналы логи ошибка", "Лог ошибки")
    assert (result.matched, result.total, result.expanded) == (2, 2, 2)
    assert language_bonus("журнал ошибки", "журнал ошибки") == 0
    assert (
        compare_language(
            "ошибка подключения", "Ошибка связи. Сбой подключения. Ошибка подключения."
        ).expanded
        == 0
    )


def test_bonus_can_break_a_lexical_tie_but_never_changes_content_or_semantic_scores(
    monkeypatch,
):
    from blackholememory import app_core_hit as hits

    monkeypatch.setattr(hits, "lexical_score", lambda q, t: 0.0)
    candidates = [
        {"id": "other", "score": 0.83, "content": "Unrelated note.", "metadata": {}},
        {
            "id": "match",
            "score": 0.82,
            "content": "Service restart procedure.",
            "metadata": {},
        },
    ]
    original = deepcopy(candidates)
    results = hits._rank_hybrid_vector_hits("Перезапустить службу", candidates)
    by_id = {row["id"]: row for row in results}
    assert by_id["match"]["metadata"]["lexical_rank"] == 1
    assert by_id["other"]["metadata"]["semantic_rank"] == 1
    for old in original:
        row = by_id[old["id"]]
        assert (row["content"], row["score"]) == (old["content"], old["score"])


def test_expansion_never_uses_an_unverified_tag_as_body(monkeypatch):
    from blackholememory import app_core_hit as hits

    monkeypatch.setattr(hits, "lexical_score", lambda q, t: 0.0)
    candidates = [
        {"id": "first", "score": 0.9, "content": "Unrelated note.", "metadata": {}},
        {
            "id": "second",
            "score": 0.8,
            "content": "Another note.",
            "metadata": {"tags": ["Service restart procedure"]},
        },
    ]
    ranked = hits._rank_hybrid_vector_hits("Перезапустить службу", candidates)
    assert ranked[0]["id"] == "first"


@pytest.mark.parametrize(
    ("query", "record"),
    [
        (
            "Фильтрация кандидатов перед семантическим поиском",
            "Candidate filtering before semantic retrieval.",
        ),
        ("SQLite graph reindex coverage", "Покрытие переиндексации графа SQLite."),
        ("Тайм-ауты очереди", "Queue timeouts."),
        ("Постановка в очередь после повторной попытки", "Enqueue after retry."),
        (
            "Restart after Qdrant healthcheck",
            "Перезапуск Qdrant после проверки доступности.",
        ),
        ("Настройки резервного режима Qdrant", "Qdrant fallback mode configuration."),
        ("Queue tests passed", "Тесты очереди пройдены."),
        (
            "Архитектурное решение по архивации источников",
            "Architectural decision on source archival.",
        ),
        ("Диагностика перегрузки очереди", "Queue overload diagnostics."),
        ("Deploy only if Qdrant healthy", "Развёртывание только если Qdrant исправен."),
        (
            "Перезапуск если только не завершена миграция",
            "Restart unless migration completed.",
        ),
    ],
)
def test_technical_forms_match_across_languages(query, record):
    match = compare_language(query, record)
    assert match.supported
    assert match.coverage == 1.0
    assert language_bonus(query, record) > 0


@pytest.mark.parametrize(
    ("query", "record"),
    [
        ("Покрытие переиндексации графа", "Graph indexing coverage."),
        ("Настройка резервной копии Qdrant", "Qdrant fallback configuration."),
        ("Постановка в очередь после сбоя", "Dequeue after failure."),
        ("Диагностика очереди ops-17", "Diagnostics for queue ops-170."),
        ("Не пройдены тесты очереди", "Queue tests passed."),
        ("Пройдены тесты очереди", "Queue tests failed."),
        ("Запланирована индексация графа", "Graph index completed."),
        ("Deploy only if Qdrant healthy", "Deploy unless Qdrant healthy."),
        (
            "Перезапуск Qdrant после проверки доступности",
            "Restart Qdrant before healthcheck.",
        ),
        ("Сейчас проверяем индекс графа", "Previously verified the graph index."),
        ("Проверили индекс графа", "Verifying the graph index."),
        ("Проверили индекс графа", "The graph index will be verified."),
    ],
)
def test_new_aliases_preserve_identity_conditions_and_state(query, record):
    match = compare_language(query, record)
    assert not match.safe
    assert not match.supported
    assert language_bonus(query, record) == 0


def test_generic_translated_terms_add_no_corroboration_even_with_name():
    match = compare_language(
        "Процедура, условия и состояние проекта Qdrant",
        "Qdrant project status, procedure and conditions.",
    )
    assert match.safe and not match.supported and match.expanded == 0
    assert (
        language_bonus(
            "Процедура, условия и состояние проекта Qdrant",
            "Qdrant project status, procedure and conditions.",
        )
        == 0
    )
