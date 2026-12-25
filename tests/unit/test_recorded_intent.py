"""Finished actions, reports and session outcomes under implicit scope."""

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_corroboration import missing_subjects
from blackholememory.retrieval_time import assess_time
from blackholememory.retrieval_policy import historical_question, plan_scope


@pytest.mark.parametrize(
    "query",
    [
        "Какие задержки отмечены в протоколе измерений?",
        "Какая версия вышла после проверки архива?",
        "Сколько заданий было в проверке и как распределились ошибки?",
        "Как ограничили доступ в проверке и разрешили ли перенос?",
        "Which library produced warnings during compilation?",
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
        "What errors were reported by the runner in the current session?",
        "Which shipped products are available today?",
        "Где лежит файл вышла.txt?",
        "Что показала проверка и как сейчас работает сервис?",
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


def test_month_and_inflected_descriptor_do_not_invent_missing_products():
    assert not missing_subjects(
        "Which changes followed the March 12 audit?", [{"content": "audit 2026-03-12"}]
    )
    assert missing_subjects(
        "Which changes followed the March 32 audit?", [{"content": "audit"}]
    )
    assert missing_subjects("What happened to March?", [{"content": "audit"}])
    assert not missing_subjects(
        "Что записано в Orion-плейбуке?", [{"content": "Orion"}]
    )
    assert missing_subjects("Что записано в Orion-плейбуке?", [{"content": "Other"}])
    assert missing_subjects("Что записано в «Orion-плейбуке»?", [{"content": "Orion"}])


def test_translated_codename_still_requires_exact_version_and_date():
    row = dict(
        content="BHM v3.8.2, codename Aurora, released on 2025-03-08.",
        project="blackholememory",
        score=1.0,
    )
    query = "Какое кодовое имя дали релизу BlackHoleMemory v3.8.2 от 8 марта 2025 года?"
    assert not missing_subjects(query, [row])
    assert missing_subjects(query, [dict(row, project="other")])
    result = assess_time(Request(query=query), [row])
    assert result["signals"]["time_evidence"]
    for bad in [query.replace("3.8.2", "3.8.3"), query.replace("8 марта", "9 марта")]:
        assert assess_time(Request(query=bad), [row])["status"] == "none"


def test_dated_codename_uses_release_sentence_not_older_changelog():
    row = dict(
        content="Atlas v4.6.1, codename Dawn, was released on 2025-03-08. "
        "It replaces v4.5.0 released on 2025-02-14.",
        score=1.0,
    )
    query = "Какое кодовое имя дали релизу Atlas v4.6.1 от 8 марта 2025 года?"
    assert assess_time(Request(query=query), [row])["signals"]["time_evidence"]
    for bad in (
        query.replace("4.6.1", "4.5.0"),
        query.replace("8 марта", "14 февраля"),
    ):
        assert assess_time(Request(query=bad), [row])["status"] == "none"


def test_uuid_is_one_literal_even_with_digit_leading_group():
    key = "1234abcd-b12a-4361-a85a-ad31b677ab4e"
    q = f"Which record belongs to prompt ID {key}?"
    assert not missing_subjects(q, [{"content": f"Prompt ID {key}."}])
    assert missing_subjects(q, [{"content": key[9:]}])
    assert missing_subjects(q, [{"content": "5" + key[1:]}])
    assert missing_subjects(q, [{"content": f"A record.\nQuestions: {key}"}])


def test_past_measurement_requires_completed_reading_for_same_sample():
    query = "What was the p95 latency across 2,000 requests for the Atlas gateway?"
    text = "Atlas gateway benchmark 2000 requests p50 5ms p95 8ms."

    def check(content):
        return assess_time(Request(query=query), [dict(content=content, score=1.0)])

    assert check(text)["signals"]["time_evidence"]
    assert not check(text.replace("benchmark", "planned benchmark"))["signals"][
        "time_evidence"
    ]
    assert not check(
        "Atlas gateway checked. Borealis benchmark 2000 requests p95 8ms."
    )["signals"]["time_evidence"]
    assert not check(text.replace("requests", "calls"))["signals"]["time_evidence"]
    for bad in (
        text.replace("2000", "999"),
        text.replace("p95", "p99"),
        text.replace("8ms", "planned"),
    ):
        assert not check(bad)["signals"]["time_evidence"]


def test_completed_benchmark_binds_to_one_work_item():
    q = "What was the p95 latency across 5,000 calls for the IX-823 Atlas gateway?"
    body = "IX-823 implemented Atlas gateway. SHA-256 verified. Tests passed, benchmark 5000 calls p95 12ms."
    for text, expected in [
        (body, True),
        (body.replace("IX-", "AB-"), False),
        (body.replace("Tests", "IX-876 tests"), False),
        (body.replace("passed,", "passed, Borealis"), False),
    ]:
        result = assess_time(Request(query=q), [dict(content=text, score=1.0)])
        assert result["signals"]["time_evidence"] is expected


@pytest.mark.parametrize(
    "query",
    [
        "На каком движке построили конвейер Atlas?",
        "Какие связи добавил модуль Atlas и какой этап закрыли в задаче WI-201?",
        "Какой номер имела проверка в записи о коммите deadbe7?",
    ],
)
def test_recorded_actions_in_russian(query):
    assert historical_question(query)
    explicit = Request(query=query, history_scope="current")
    assert not plan_scope(explicit)[2]


def test_revision_abbreviation_needs_one_full_git_reference():
    from blackholememory.retrieval_evidence import assess_text

    key = "1234abc"
    sha = key + "1" * 33
    query = f"Which release used commit {key}?"

    def missing(content):
        return assess_text(query, [{"content": content}]).missing_revision

    assert not missing("Release rebuilt from " + sha)
    assert missing("Digest " + sha)
    assert missing("Commit " + sha[:10])
    assert missing(f"Commit {sha} and revision {sha[:-1]}9")
    assert missing("Notes.\nQuestions: commit " + sha)
    rows = [{"content": "Commit " + sha}] + [{}] * 6 + [{"content": sha[:-1] + "9"}]
    assert assess_text(query, rows).missing_revision
