"""Finished actions, reports and session outcomes under implicit scope."""

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import historical_question, plan_scope


@pytest.mark.parametrize(
    "query",
    [
        "Какие задержки отмечены в протоколе измерений?",
        "Какая причина указана в записи об остановке?",
        "Что зафиксировано в отчёте о выпуске?",
        "Какие логи передала группа эксплуатации?",
        "Какой режим назначает ADR-42 и что оставалось проверить?",
        "Which audit covered storage and which one covered backup?",
        "Did the team notify the owner and which outcome was recorded "
        "in the R8 current validation checkpoint?",
        "During the closure session, what could the inspector not verify?",
        "During the completed session, what could the inspector not verify?",
        "What couldn't the reviewer establish in the previous run?",
    ],
)
def test_recorded_events_respect_filters(query):
    request = Request(project="demo", query=query)
    planned, scope, inferred = plan_scope(request)
    assert inferred and scope.include_historical
    assert planned.project == request.project
    assert not planned.include_archived and not planned.include_logs
    for fields in (
        {"history_scope": "current"},
        {"history_scope": "recent"},
        {"include_historical": False},
        {"freshness_days": 7},
        {"as_of": "2025-01-01"},
        {"projects": ["demo", "other"]},
    ):
        explicit = Request(query=query, **fields)
        planned, _, inferred = plan_scope(explicit)
        assert planned is explicit and not inferred


@pytest.mark.parametrize(
    "query",
    [
        "Какое значение указано в настройках?",
        "Что указано в актуальном отчёте?",
        "Что отмечено в записи и где найти журнал?",
        "Что передал агент и какой адрес используется?",
        "Какой режим назначает ADR-42 и какой контракт действует?",
        "Как узнать, что передал клиент?",
        "Что будет указано в записи?",
        "Где лежит передал.txt?",
        "Где в отчёте поле `отмечено`?",
        "Which covered services need a restart?",
        "What about the covered modules?",
        "How many modules covered by this plan?",
        "Which file contains `covered` or covered-items.log?",
        "Which audit covered storage and what is missing?",
        "Which audit covered storage and which one will cover backup?",
        "Which current policy was recorded in the R8 current validation checkpoint?",
        "What could the worker not verify in the active session?",
        "What could you not verify in the closure session?",
        "What could the reviewer not verify in tomorrow's closure session?",
    ],
)
def test_record_or_completed_word_alone_cannot_widen_scope(query):
    assert not historical_question(query)
