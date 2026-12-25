"""Keep complementary exact sources available to full-query scoring."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from blackholememory.retrieval_policy import prepare_review
from blackholememory.retrieval_references import (
    ReferenceReader,
    lookup_keys,
    reserve_reference_pairs,
    reserve_references,
    title_candidates,
)


class Reader(ReferenceReader):
    def __init__(self, path):
        self.path = path

    def _read_connection(self):
        return sqlite3.connect(self.path)


@pytest.fixture
def reader(tmp_path):
    repo = Reader(tmp_path / "pairs.db")
    with closing(repo._read_connection()) as db:
        db.executescript("""
            CREATE TABLE memories(memory_id, project, lifecycle, updated_at, title, current_revision_id);
            CREATE INDEX idx_memories_project_lifecycle_time ON memories(project,lifecycle,updated_at DESC,memory_id);
            CREATE TABLE memory_revisions(memory_id, revision_id, content);
        """)
    return repo


def _hit(key, body, **metadata):
    return {
        "id": key,
        "content": body,
        "score": 0.0,
        "metadata": {"source_id": key, "project": "demo", **metadata},
    }


@pytest.mark.parametrize(
    "left,right,title",
    [
        ("12ab3f4", "57c28bd", ""),
        ("AC-341", "57c28bd", ""),
        ("AC-341", "BT-742", "AC-341"),
        ("AC-341", "BT-742", ""),
    ],
)
def test_current_body_lookup_is_per_key_and_project_local(reader, left, right, title):
    with closing(reader._read_connection()) as db:
        db.executemany(
            "INSERT INTO memories VALUES(?,?,?,?,?,?)",
            [
                ("a", "demo", "active", 1, title, "new-a"),
                ("b", "demo", "active", 2, "", "new-b"),
                ("x", "other", "active", 3, "", "new-x"),
                ("y", "demo", "archived", 4, "", "new-y"),
                ("z", "demo", "active", 5, "", "new-z"),
            ],
        )
        db.executemany(
            "INSERT INTO memory_revisions VALUES(?,?,?)",
            [
                ("a", "new-a", left),
                ("b", "new-b", right),
                ("x", "new-x", right),
                ("y", "new-y", right),
                ("z", "old-z", right),
                ("z", "new-z", "obsolete"),
            ],
        )
        db.commit()
    query = f"Compare {left} and {right}"
    keys = lookup_keys(query, query=True)
    service = SimpleNamespace(repository=reader)
    rows = title_candidates(service, "demo", keys, set())
    assert {row["id"] for row in rows} == {"a", "b"}
    assert all(row["score"] == 0 and "content" not in row for row in rows)
    assert [r["id"] for r in title_candidates(service, "demo", keys, {"a"})] == ["b"]


def test_title_match_does_not_hide_another_current_body_for_same_key(reader):
    with closing(reader._read_connection()) as db:
        db.executemany(
            "INSERT INTO memories VALUES(?, 'demo', 'active', 1, ?, ?)",
            [
                ("a", "AX-700 summary", "a1"),
                ("b", "Further evidence", "b1"),
                ("c", "BX-850 summary", "c1"),
            ],
        )
        db.executemany(
            "INSERT INTO memory_revisions(revision_id, memory_id, content) VALUES(?,?,?)",
            [
                ("a1", "a", "AX-700"),
                ("b1", "b", "AX-700 checks passed."),
                ("c1", "c", "BX-850"),
            ],
        )
        db.commit()
    rows = title_candidates(
        SimpleNamespace(repository=reader), "demo", ("ax-700", "bx-850"), set()
    )
    assert {row["id"] for row in rows} == {"a", "b", "c"}
    assert all("content" not in row for row in rows)


def test_digit_leading_revisions_are_not_dates():
    a = _hit("a", "Commit 12ab3f4.")
    b = _hit("b", "Commit 57c28bd.")
    assert prepare_review("Compare 12ab3f4 and 57c28bd", "demo", [], [b, a], None) == [
        a,
        b,
    ]
    assert not reserve_references("2025-02-12", "demo", [], [_hit("d", "2025-02-12")])


def test_common_body_reference_does_not_consume_the_other_keys_quota(reader):
    with closing(reader._read_connection()) as db:
        db.executemany(
            "INSERT INTO memories VALUES(?, 'demo', 'active', 1, '', ?)",
            [(str(i), i) for i in range(31)],
        )
        db.executemany(
            "INSERT INTO memory_revisions VALUES(?,?,?)",
            [(str(i), i, "AC-341" if i < 30 else "BT-742") for i in range(31)],
        )
        db.commit()
    service = SimpleNamespace(repository=reader)
    rows = title_candidates(service, "demo", ("ac-341", "bt-742"), set())
    assert [row["id"] for row in rows] == ["30"]


def test_clause_specific_sources_beat_shared_index_and_retain_original_scores():
    query = "What did AC-341 change in the parser and how did BT-742 repair backup?"
    index = _hit("summary", "Index: AC-341 and BT-742.")
    wrong = _hit("wrong", "AC-341 mentioned backup.")
    a = _hit("a", "AC-341 fixed parser.")
    b = _hit("b", "BT-742 restored backup.")
    rows = [index, wrong] + [_hit(str(i), "context") for i in range(10)] + [b, a]
    ranked = reserve_reference_pairs(query, "demo", rows)
    assert ranked[:2] == [a, b]
    assert {id(row) for row in ranked} == {id(row) for row in rows}
    assert all(
        row["score"] == 0 and "llm_rerank_score" not in row["metadata"]
        for row in ranked
    )
    assert reserve_reference_pairs(query, "demo", ranked) == ranked


def test_shared_summary_does_not_consume_both_slots():
    query = "Compare AC-341 and BT-742"
    first = _hit("a", "AC-341 and BT-742.")
    second = _hit("b", "AC-341 and BT-742.")
    rows = [_hit("f", "context"), _hit("g", "context")]
    assert reserve_references(query, "demo", rows, [first, second])[:2] == [
        first,
        second,
    ]


@pytest.mark.parametrize(
    "flag",
    [
        "no_direct_answer",
        "possible_conflict",
        "open_temporal_conflict",
        "time_evidence",
        "reviewed_relevance",
        "llm_rerank_score",
    ],
)
def test_pair_cannot_bypass_an_exclusion_or_revive_a_rejected_id(flag):
    query = "Compare AC-341 and BT-742"
    original = _hit("a", "AC-341", **{flag: 1})
    foreign = _hit("foreign", "BT-742", project="other")
    additions = [
        _hit("a", "AC-341"),
        _hit("foreign2", "BT-742", project="other"),
        _hit("suffix", "AC-341.1 BT-742b"),
        _hit("alias", "No facts.\n**Search terms**: AC-341 BT-742"),
        _hit("clipped", " " * 5994 + "AC-341.1"),
        _hit("b", "BT-742"),
    ]
    assert reserve_references(query, "demo", [original, foreign], additions) == [
        original,
        foreign,
        additions[-1],
    ]
