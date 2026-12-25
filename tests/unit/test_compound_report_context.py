"""A candidate report and a verified count are separate decisions."""

from types import SimpleNamespace

import pytest

from blackholememory.retrieval_clause_sources import reference_candidate, same_passage
from blackholememory.retrieval_parts import evidence_window
from blackholememory.retrieval_report_evidence import recover_report


def row(key, body, **meta):
    return {"id": key, "content": body, "project": "demo", "metadata": meta}


def test_checks_and_next_have_distinct_owners():
    body = (
        "demo checkpoint:\ndone: AB-419 storage audit completed.\n"
        "next: CD-532 migration plan requires backup.\n"
        "checks: worker_queue capacity 28"
    )
    report = row("r", body)
    assert reference_candidate("What worker_queue capacity did AB-419 record", report)
    assert reference_candidate("What migration plan followed AB-419 for CD-532", report)
    assert not reference_candidate(
        "What worker_queue capacity did CD-532 record", report
    )
    assert not same_passage(report, row("r", body.replace("28", "66")))
    assert not reference_candidate(
        "What worker_queue capacity did AB-419 record",
        row("r", body.replace("checks:", "Questions:")),
    )


def test_dated_report_and_filename_are_bounded_context():
    report = row("day", "2024-06-08 demo\ndone: Updated archive retrieval and search.")
    assert reference_candidate("What changed in June 8 archive retrieval", report)
    assert not reference_candidate("What changed in June 7 archive retrieval", report)
    assert not reference_candidate("What changed in June 8 database migration", report)
    plan = row("plan", "done: Set up installation via tools.py\nnext: Add preflight")
    assert reference_candidate("What installer change was deferred for tools.py", plan)
    assert not reference_candidate(
        "What installer change was deferred for tool.py", plan
    )


@pytest.mark.parametrize(
    "positions,grade,size",
    [([None, None], None, 7), ([1, None], None, 5), ([None, None], 6, 5)],
)
def test_ungraded_window_does_not_invent_proof(positions, grade, size):
    rows = [row(str(i), "topic", llm_rerank_score=grade) for i in range(7)]
    base = {"status": "weak", "signals": {"parts": {"positions": positions}}}
    result = evidence_window(base, rows)
    window = result["signals"]["evidence_window"]
    assert window["size"] == size and not window["complete"]
    assert window["missing_parts"] == [i + 1 for i, p in enumerate(positions) if not p]
    assert "evidence_window" not in base["signals"]


def test_parallel_suite_counts_keep_warnings_and_refuse_mixed_owners(monkeypatch):
    monkeypatch.setenv("BHM_LLM_RERANK", "0")
    request = SimpleNamespace(
        query="Сколько профильных тестов прошло при закрытии AZ-112 для отчётов R54 "
        "и сколько при проверке KT-912 для серии W27?"
    )
    left = (
        "demo checkpoint:\ndone: AZ-112 closed: R54 report validation.\n"
        "checks: Focused 23 passed/2 warnings; full pytest 129 passed"
    )
    right = "KT-912 завершён: W27.1 и W27.3. Focused 7 passed; full pytest 184 passed."
    base = {"status": "none", "reason": "low_query_coverage", "signals": {}}
    rows = [row("b", right), row("a", left)]
    result = recover_report(request, rows, base)
    assert result["status"] == "weak"
    assert [
        rows[p["position"] - 1]["content"][p["start"] : p["end"]]
        for p in result["signals"]["part_evidence"]
    ] == ["Focused 23 passed/2 warnings", "Focused 7 passed"]
    for changed in (
        right.replace("KT-912", "KT-912.1"),
        right.replace("W27.3", "W28.3"),
        right.replace("завершён", "не завершён"),
        right.replace("7 passed", "7 failed"),
        right.replace("Focused", "Questions: Focused"),
        right.replace("Focused", "Previously focused"),
        right + " Focused 9 passed.",
    ):
        assert recover_report(request, [row("b", changed), rows[1]], base) == base
    for changed in (
        left.replace("R54", "R540"),
        left.replace("checks:", "next:"),
        left.replace("Focused", "If focused"),
        left.replace("Focused", "ZZ-123 Focused"),
    ):
        assert recover_report(request, [rows[0], row("a", changed)], base) == base
    conflict = row("c", right.replace("7 passed", "9 passed"))
    assert recover_report(request, [*rows, conflict], base) == base
    assert (
        recover_report(request, [row("b", right, no_direct_answer=True), rows[1]], base)
        == base
    )
