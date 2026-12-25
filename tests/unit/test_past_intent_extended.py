"""Completed actions can establish intent without a date or ticket number."""

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import historical_question, plan_scope


@pytest.mark.parametrize(
    "question",
    [
        "Как измеритель обработал пропуск и какую оценку дал рецензент?",
        "Что рекомендовали проверить перед тем, как применять исправление?",
        "Как трактовали сбой и какие условия требовались для повтора?",
        "Что произошло с базой и какие таблицы упоминались в докладе?",
        "Какое время зафиксировали для cache-current-west?",
        "Какие пороги зафиксировали и какие результаты внесли в актуальную сводку?",
        "How many checks passed after the upgrade?",
        "Which failed after deployment?",
        "How many failed checks passed on retry?",
        "Кто обработал повторную заявку?",
        "What fed the index and which change accompanied its release?",
        "With ZX-831 on hold, which checks passed and what were the results?",
    ],
)
def test_completed_actions_in_each_question(question):
    assert historical_question(question)
    for fields in ({"history_scope": "current"}, {"include_historical": False}):
        request = Request(query=question, **fields)
        planned, _, inferred = plan_scope(request)
        assert planned is request and not inferred


@pytest.mark.parametrize(
    "question",
    [
        "Как обработал ошибку агент и где найти журнал?",
        "Как трактовали сбой и что делать?",
        "Какую оценку дал агент и что требуется для повтора?",
        "Что рекомендовали и как проверить результат?",
        "Какие записи внесли в актуальный отчёт и каков текущий статус?",
        "Какой результат покажет завтра проверка после того, как агент обработал сбой?",
        "Где лежит файл обработал.txt?",
        "Which checks passed and what is the status?",
        "Which checks passed and which checks will run next?",
        "Where can I see which checks passed?",
        "Which queue is available after the worker failed?",
        "Which failed checks need a retry?",
        "How many failed checks?",
        "What about the recorded values?",
        "Which completed jobs qualify for automatic cleanup?",
        "Which recently completed jobs qualify for automatic cleanup?",
        "Какие логи доступны после того как агент обработал сбой?",
        "What does the report say about how many checks passed?",
        "Which tests passed for cache-current-west today?",
        "What about failed-checks, reported.csv or `completed`?",
        "With ZX-831 on hold, which tests passed and how do I rerun them?",
    ],
)
def test_completed_word_cannot_override_a_nonhistorical_request(question):
    assert not historical_question(question)
