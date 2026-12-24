"""Historical intent and evidence routing under realistic spelling variation."""

import sqlite3

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest
from blackholememory.retrieval_policy import historical_question, plan_scope
from blackholememory.retrieval_references import (
    ReferenceReader,
    references,
    reserve_references,
)


@pytest.mark.parametrize(
    "query",
    [
        "Сколько минут заняла операция ZX-27 и что она показала?",
        "Какую версию клиента и сколько ошибок зафиксировала проверка ZX-12?",
        "Что подтвердили в ZX-81 и зачем?",
        "Сколько проверок прошло в ZX-109?",
        "Какие события проверяли в ZX-30? Захватывал ли обработчик ресурсы?",
        "Почему 2 июня 2024 года перевод сочли успешным?",
        "Какой код вернул сервер в ZX-71?",
        "Какие задачи запланировали после завершения выпуска?",
        "Could the client in commit c32fe61 retain a connection?",
        "In ZX-91, when was the change approved and what happened if a check failed?",
    ],
)
def test_past_events_and_elliptical_clauses(query):
    assert historical_question(query)
    for override in (
        dict(history_scope="current"),
        dict(include_historical=False),
        dict(freshness_days=2),
    ):
        request = MemoryAdvancedSearchRequest(query=query, project="demo", **override)
        assert not plan_scope(request)[2]


@pytest.mark.parametrize(
    "query",
    [
        "Какую версию выбрать и что показала проверка в ZX-27?",
        "Какую версию нужно установить и что зафиксировала проверка ZX-27?",
        "Какой код вернул сервер в ZX-71 и как исправить проблему?",
        "Где сейчас проверить, что вернул сервер в ZX-71?",
        "Какие проверки запланированы на следующий месяц в ZX-11?",
        "Could you check commit 18ac39b?",
        "Could the server accept this option in ZX-22?",
        "What is the reported status of ZX-22?",
        "What are the completed tasks for ZX-22?",
        "What is the current state after the checks passed in ZX-22?",
        "What happened in ZX-25 and where can I change the timeout?",
    ],
)
def test_no_implicit_history_for_mixed_or_prospective_request(query):
    assert not historical_question(query)


def test_slug_admission_does_not_spend_quota_on_numeric_neighbors(tmp_path):
    path = tmp_path / "references.db"

    class Repo(ReferenceReader):
        def _read_connection(self):
            return sqlite3.connect(path)

    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE memories(memory_id, project, lifecycle, updated_at, title, upsert_key);
            CREATE INDEX idx_memories_project_lifecycle_time ON memories(project,lifecycle,updated_at DESC,memory_id);
        """)
        db.executemany(
            "INSERT INTO memories VALUES(?, 'demo', 'active', ?, '', ?)",
            [
                ("exact", 0, "job:zx-104.1-release"),
                ("collapsed", 1, "job:queue-ax712-release"),
                ("phase", 2, "job:r11-q127-migration"),
                ("letter", 3, "job:zx-104.1b-release"),
                ("dotted", 4, "job:zx-104.1.3-release"),
                *((str(i), i + 5, f"job:zx-104.1{i}-release") for i in range(24)),
            ],
        )
    db.close()
    assert Repo().find_title_references(
        "demo", ("zx-104.1", "ax-712", "r11-q.127")
    ) == ["exact", "collapsed", "phase"]
    row = {"content": "Only AX-7120 was updated.", "metadata": {"project": "demo"}}
    assert reserve_references("AX-712", "demo", [], [row]) == []


def test_documented_endpoints_only():
    assert set(references("AA-101-AA-104")) == {"aa-101", "aa-104"}
    assert set(references("AA-101/103/104")) == {"aa-101", "aa-103", "aa-104"}
    assert "aa-101" not in references("AA-101-BETA")
    assert not references("2/3/2026 or 153/155")
    body = "Demo hybrid session record:\ntitle: Task AA-100.3b-batch-checks-20240101\ndone: passed"
    assert "aa-100.3b" in references(body)
    assert "aa-100.3" not in references(body)
    assert "aa-100.3b" not in references(body.split("\n")[1])
