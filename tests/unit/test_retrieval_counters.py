import pytest

from blackholememory.retrieval_counters import counter_request, counter_span


PENDING = "Сколько ожидающих записей в outbox у WX-712?"
FAILED = "How many failed outbox entries were there in WX-712?"
DRAIN = "How many rows were processed by projection drain for WX-712?"
FOCUSED = "Сколько целевых тестов прошло в WX-712?"
SBOM = "Сколько компонентов в SBOM релиза 7.31.6?"


@pytest.mark.parametrize(
    ("question", "scope", "reading"),
    [
        (PENDING, "WX-712", "outbox pending=0, failed=128"),
        (PENDING, "WX-712", "projection_outbox_pending=327"),
        (FAILED, "WX-712", "outbox 71 pending and 5 failed"),
        ("Сколько ошибок в outbox WX-712?", "WX-712", "outbox ошибок: 53"),
        (
            "Сколько ожидающих и ошибочных записей в outbox WX-712?",
            "WX-712",
            "outbox ожидающих 87, ошибочных 3",
        ),
        (
            "How many outbox records were processed for WX-712?",
            "WX-712",
            "outbox processed 61 records",
        ),
        ("Сколько записей обработано в outbox WX-712?", "WX-712", "outbox drain 65/67"),
        (DRAIN, "WX-712", "projection drain 46/46"),
        (
            "Сколько записей обработано при выгрузке проекций в WX-712?",
            "WX-712",
            "Выгрузка проекций: обработано 314 записей",
        ),
        (
            "Сколько записей обработал projection drain в WX-712?",
            "WX-712",
            "projection drain processed=99",
        ),
        (FOCUSED, "WX-712", "73 focused tests passed"),
        (FOCUSED, "WX-712", "12 целевых тестов прошли"),
        (
            "How many full tests passed for WX-712?",
            "WX-712",
            "full pytest: 1045 passed",
        ),
        ("Сколько тестов прошло в полном прогоне WX-712?", "WX-712", "full 601 passed"),
        (SBOM, "релиз v7.31.6", "SBOM component count=27"),
        (
            "What was the SBOM count in v7.31.6?",
            "Release 7.31.6",
            "SBOM: 231 components.",
        ),
    ],
)
def test_counter_offsets(question, scope, reading):
    assert counter_request(question)
    for prefix in (
        f"  {scope}: ",
        f"Done: {scope} completed.\r\nNext: deploy later\r\nChecks: docs ok;  ",
        f"Сделано: {scope} завершён.\nПроверки: ",
        f"{scope}\nЛокальные результаты: ",
    ):
        source = (
            prefix + reading + "  \r\nРиски: не проверено\nСинонимы: outbox pending 555"
        )
        assert counter_span(question, source) == (
            len(prefix),
            len(prefix) + len(reading),
        )


@pytest.mark.parametrize(
    ("question", "source"),
    [
        (PENDING, "WX-712.1 outbox pending=21"),
        (PENDING, "WX-712a outbox pending=21"),
        (PENDING, "WX-712/blue outbox pending=21"),
        (PENDING, "WX-712 outbox failed=7; pending"),
        (PENDING, "WX-712 outbox pending=3.41"),
        (PENDING, "WX-712 outbox pending=1 pending=8"),
        (PENDING, "WX-712 outbox pending=7; pending=18"),
        (PENDING, "WX-712 outbox pending=7; outbox pending=18"),
        (PENDING, "WX-712 outbox pending=1 or 2"),
        (PENDING, "WX-712 outbox pending=-8"),
        (PENDING, "WX-712 outbox pending=8 ms"),
        (PENDING, "WX-712 outbox pending=8?"),
        (PENDING, "WX-712 outbox pending=8 if restored"),
        (PENDING, "Сделано: WX-712 не завершено\nПроверки: outbox pending=8"),
        (PENDING, "Done: WX-712 completed\nChecks: WX-713 outbox pending=8"),
        (PENDING, "Done: WX-712 completed\nChecks: Atlas outbox pending=8"),
        (PENDING, "Done: WX-712 completed\nChecks: Atlas; outbox pending=8"),
        (PENDING, "Done: WX-712 and Atlas\nChecks: outbox pending=8"),
        (PENDING, "Done: WX-712 completed\nChecks: outbox pending=8; unconfirmed"),
        (PENDING, "Done: WX-712 completed\nNext: outbox pending=8"),
        (PENDING, "Done: WX-712 completed\nSynonyms: outbox pending=8"),
        (PENDING, "Examples:\nWX-712 outbox pending=8"),
        (PENDING, "Checks: outbox pending=8\nDone: WX-712"),
        (PENDING, "План: WX-712 outbox pending=8"),
        (PENDING.replace("WX-712", "WX-712 Atlas"), "WX-712 outbox pending=8"),
        (PENDING.replace("WX-712", "WX-712 и WX-713"), "WX-712 outbox pending=8"),
        (
            PENDING.replace("WX-712", "WX-712 после восстановления"),
            "WX-712 outbox pending=8",
        ),
        (PENDING.replace("WX-712", "WX-712 при сбое"), "WX-712 outbox pending=8"),
        (PENDING.replace("WX-712", "релиза"), "WX-712 outbox pending=8"),
        (DRAIN, "WX-712 projection drain 18/17"),
        (DRAIN, "WX-712 outbox processed=17"),
        (DRAIN, "WX-712 projection drain 12/12; projection drain 8/9"),
        (SBOM, "7.31.60 SBOM count=3"),
        (SBOM, "7.31.6-rc1 SBOM components=3"),
        (SBOM, "7.31.6 SBOM failed; tests=27"),
        (SBOM, "7.31.6 SBOM: 12 packages"),
        (FOCUSED, "WX-712 full pytest 831 passed"),
        (FOCUSED, "WX-712 focused 3 failed"),
        (FOCUSED, "WX-712 focused 4 passed; results invalid"),
        (FOCUSED, "WX-712\nQuestions: WX-712 focused 9 passed?"),
        (FOCUSED, "WX-712 focused 4 passed\nChecks: focused 7 passed"),
        (" " * 513 + PENDING, "WX-712 outbox pending=8"),
        (PENDING, "WX-712 outbox pending=8\n" + "x" * 12288),
    ],
)
def test_reject_ambiguous_or_unrelated_counters(question, source):
    assert counter_span(question, source) is None
