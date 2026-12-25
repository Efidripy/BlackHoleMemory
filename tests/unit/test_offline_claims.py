from copy import deepcopy
from types import SimpleNamespace

import pytest

from blackholememory.retrieval_parts import evidence_window
from blackholememory.retrieval_report_evidence import recover_report

BASE = {"reason": "low_query_coverage", "status": "none", "signals": {}}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("BHM_LLM_RERANK", "0")


def row(key, body):
    return {"project": "demo", "id": key, "content": body}


def report(key, done, fields):
    return row(
        key, f"demo hybrid session record:\ntitle: {key}\ndone: {done}\n{fields}"
    )


def recover(query, rows, base=BASE):
    return recover_report(SimpleNamespace(query=query), rows, base)


def verify(query, rows, expected, changes):
    result = recover(query, rows)
    assert result["status"] == "weak"
    assert [
        rows[ref["position"] - 1]["content"][ref["start"] : ref["end"]].strip()
        for ref in result["signals"]["part_evidence"]
    ] == expected
    for i, original, replacement in changes:
        changed = deepcopy(rows)
        assert original in changed[i]["content"]
        changed[i]["content"] = changed[i]["content"].replace(original, replacement)
        assert recover(query, changed) == BASE, (original, replacement)
    assert recover(query, rows[:1]) == BASE


def test_measurement_requires_order_and_verified_owner():
    query = (
        "Какой диапазон задержки sync наблюдали после перезапуска на этапе XX-314 "
        "и сколько записей насчитывал реестр лимитов при проверке XY-051?"
    )
    latency = "sync latency 12–43ms"
    registry = "реестре лимитов (registry, 87 записей)"
    rows = [
        report("XX-314", "restarted sync", "checks: restart; " + latency),
        row("registry", f"Таймаут задан в {registry}.\nРешение XY-051 проверено."),
    ]
    verify(
        query,
        rows,
        [latency, registry],
        [
            (0, "restarted", "not restarted"),
            (0, "restart;", "restart pending;"),
            (0, "restart; " + latency, latency + "; restart"),
            (0, "12–43", "43–12"),
            (0, "sync latency", "api latency"),
            (0, "checks:", "next:"),
            (1, "задан", "не задан"),
            (1, "проверено", "запланировано"),
            (1, "XY-051", "XY-052"),
            (1, "87 записей", "87 проверок"),
            (1, "Таймаут", "Риски: таймаут"),
            (1, "Таймаут", "Вопросы: таймаут"),
        ],
    )


def test_current_session_and_rule_do_not_imply_finished_action():
    query = (
        "В каком состоянии находилась сессия RPC после NX-310 "
        "и что потребовали указывать явно для отдельных ресурсов в NX-320?"
    )
    status = "Current RPC session active"
    rule = "Per-resource operations require explicit namespace"
    rows = [
        report("NX-310", "NX-310 closed", "checks: PASS\nrisks/notes: " + status),
        report(
            "NX-320",
            "implemented per-resource scopes",
            "checks: PASS\ndecisions: " + rule,
        ),
    ]
    verify(
        query,
        rows,
        [status, rule],
        [
            (0, "RPC", "REST"),
            (0, "closed", "planned"),
            (0, "Current", "If current"),
            (0, "active", "active; current RPC session idle"),
            (0, "Current", "Previously"),
            (1, "implemented", "proposed"),
            (1, "explicit", "optional"),
            (1, "decisions:", "next:"),
            (1, "namespace", "namespace; unless localhost"),
            (1, "require", "may require"),
        ],
    )
    assert recover(query.replace("потребовали указывать", "указали"), rows) == BASE
    paraphrase = "What was the RPC session status after NX-310 and what did per-resource routes require explicitly in NX-320?"
    assert recover(paraphrase, rows) == BASE
    rows[1]["content"] = rows[1]["content"].replace("operations", "routes")
    assert recover(paraphrase, rows)["status"] == "weak"


def test_report_preserves_residual_work_and_explicit_negative():
    query = (
        "Что осталось нерешённым по SLA после CC-721 "
        "и отправляли ли поисковый запрос при проверке CC-722?"
    )
    backlog = "Index SLA backlog is pre-existing and untouched"
    negative = "No external search request"
    rows = [
        report("CC-721", "audit closed", "checks: PASS\nrisks/notes: " + backlog),
        report(
            "CC-722",
            "Hardened live-search transport",
            "checks: PASS\nrisks/notes: " + negative,
        ),
    ]
    verify(
        query,
        rows,
        [backlog, negative],
        [
            (0, "untouched", "drained"),
            (0, "SLA", "SEC"),
            (0, "audit closed", "if audit closed"),
            (1, "No external", "External"),
            (1, "No external", "Maybe no external"),
            (1, "request", "request; one request sent"),
            (1, "risks/notes:", "next:"),
        ],
    )


def test_partial_window_requires_both_quotes_for_the_requested_day():
    query = (
        "When Z8 Polaris 2D was first validated, what did an operator need to view live data, "
        "and how many Aurora integration tests passed during the July 19 Polaris refresh check?"
    )
    requirement = "Live data view requires a signed UI token."
    count = "aurora integration tests: 8 passed"
    rows = [
        report(
            "Z8 Polaris 2D",
            "Z8 installed and validated",
            "checks: PASS\nrisks/notes: " + requirement,
        ),
        *[row(str(i), "unrelated") for i in range(4)],
        row(
            "suite",
            "2024-07-19 demo\ndone: Aurora Polaris updated\nchecks: 3 passed; "
            + count
            + "; browser refreshed",
        ),
    ]
    partial = {
        "reason": "partial_query_coverage",
        "status": "weak",
        "signals": {
            "parts": {
                "total": 2,
                "covered": 0,
                "status": "context_only",
                "positions": [None, None],
            },
            "evidence_window": {"size": 5, "complete": False},
        },
    }
    original = deepcopy(partial)
    result = evidence_window(recover(query, rows, partial), rows)
    assert result["signals"]["parts"]["positions"] == [1, 6]
    assert result["signals"]["evidence_window"] == {
        "size": 6,
        "complete": True,
        "missing_parts": [],
    }
    assert partial == original
    assert (
        recover(query, rows, dict(partial, status="confident"))["status"] == "confident"
    )
    for flag in ("possible_conflict", "open_temporal_conflict", "no_direct_answer"):
        unsafe = deepcopy(rows)
        unsafe[5][flag] = True
        assert recover(query, unsafe, partial) is partial
    other = dict(
        rows[5], id="other", content=rows[5]["content"].replace("8 passed", "9 passed")
    )
    assert recover(query, [*rows, other], partial) is partial
    assert recover(query, rows[:5], partial) is partial
    assert recover(query.replace("July 19", "July 20"), rows, partial) is partial
    verify(
        query,
        rows,
        [requirement, count],
        [
            (0, "validated", "not validated"),
            (0, "requires", "might require"),
            (0, "risks/notes", "next"),
            (5, "aurora integration", "other integration"),
            (5, "browser refreshed", "browser not refreshed"),
            (5, "8 passed", "8 failed"),
        ],
    )
