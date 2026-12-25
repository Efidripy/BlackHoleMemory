"""Measurements assist selection without overriding identity, time or scope."""

import sqlite3
from types import SimpleNamespace

import pytest

from blackholememory.retrieval_measurement_hints import (
    admit_measurements,
    measurement_hints,
    reserve_measurements,
)
from blackholememory.retrieval_policy import prepare_review


def hit(key, text, **meta):
    return dict(
        id=key, project="demo", content=text, metadata=dict(source_id=key, **meta)
    )


QUERY = "Which database replication latency test measured 350 ms?"


@pytest.mark.parametrize(
    "body",
    [
        "Database replication latency 350s",
        "Database replication latency 1350ms",
        "Database replication latency 350.01ms",
        "Database replication latency 800ms. Processed 350 ms.",
        "Database replication latency 350 requests",
        "next: Database replication latency 350 ms",
        "title: database replication latency 350ms\ndone: Unrelated change",
        "done: pending\nrisks: database replication latency 350ms",
        "Cache time 350ms\nkeywords: database replication latency",
    ],
)
def test_unrelated_or_wrong_unit_cannot_promote(body):
    assert not admit_measurements(QUERY, "demo", [hit("a", body)])


def test_sql_candidates_rechecked_after_hydration(tmp_path):
    path = tmp_path / "records.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
          CREATE TABLE memories(memory_id,project,lifecycle,current_revision_id,title);
          CREATE TABLE memory_revisions(memory_id, revision_id, content);
          INSERT INTO memories VALUES ('a','demo','active','r1',''),
            ('b','other','active','r2',''), ('c','demo','archived','r3',''),
            ('d','demo','active','r5','');
          INSERT INTO memory_revisions VALUES ('a','r1','350ms'), ('b','r2','350ms'),
            ('c','r3','350ms'), ('d','r4','350ms'), ('d','r5','deleted');
        """)
    db.close()
    repo = SimpleNamespace(_read_connection=lambda: sqlite3.connect(path))
    suggestions = measurement_hints(SimpleNamespace(repository=repo), "demo", QUERY)
    assert [r["id"] for r in suggestions] == ["a"]
    row = suggestions[0]
    head = [hit("b", "Unrelated")]
    row["content"] = "Some other work 350ms"
    assert prepare_review(QUERY, "demo", head, suggestions, None) == head
    row["content"] = "checks: database replication latency 350 мс"
    assert not prepare_review(QUERY, "demo", [], suggestions, None)
    assert row in prepare_review(QUERY, "demo", head, suggestions, None)


@pytest.mark.parametrize(
    "flags",
    [
        {"possible_conflict": True},
        {"reviewed_relevance": True},
        {"project": "other"},
        {"no_direct_answer": True},
        {"llm_rerank_score": 8},
    ],
)
def test_ineligible_row_stays_put(flags):
    assert not admit_measurements(
        QUERY, "demo", [hit("a", "database replication latency 350ms", **flags)]
    )


def test_id_and_value_are_both_required():
    row = hit("a", "AX-104 database replication latency 350ms")
    assert not admit_measurements("BX-114 " + QUERY, "demo", [row])
    assert admit_measurements("AX-104 " + QUERY, "demo", [row]) == [row]


def test_unit_is_not_a_calendar_year():
    row = hit("a", "database replication latency 2000ms")
    assert admit_measurements(QUERY.replace("350", "2000"), "demo", [row]) == [row]


def test_distinctive_count_preserves_other_project_and_leaders():
    rows = [hit(str(i), "Topic only") for i in range(24)]
    rows[6]["metadata"]["project"] = "other"
    rows[-1]["content"] = "checks: replication benchmark processed 1234 packets"
    order = reserve_measurements(
        "Which replication benchmark processed 1,234 packets?", "demo", rows
    )
    assert order[:7] == rows[:7]
    assert order[7] is rows[-1] and order[8:] == rows[7:-1]
    assert not admit_measurements(
        "Задержка replication benchmark 1,234 сек", "demo", rows
    )
