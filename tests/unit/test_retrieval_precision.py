"""Exact candidate selection and evidence must agree across retrieval routes."""

import sqlite3

import pytest

from blackholememory.retrieval_clauses import local_evidence
from blackholememory.retrieval_corroboration import (
    missing_identifiers,
    missing_subjects,
)
from blackholememory.retrieval_evidence import assess_text
from blackholememory.retrieval_references import (
    ReferenceReader,
    lookup_keys,
    references,
    reserve_references,
)
from blackholememory.retrieval_time import parse_time


def row(text, **meta):
    return {"content": text, "metadata": {"project": "demo", **meta}}


@pytest.mark.parametrize(
    "key,other",
    [
        ("ZX-81.9c", "ZX-81.9"),
        ("ZX-81.9c", "ZX-81.9cd"),
        ("ZX-81.9", "ZX-81.9c"),
        ("ZX-81b", "ZX-81"),
        ("ZX-81-A", "ZX-81-B"),
        ("ZX-81.9c-CANARY7", "ZX-81.9c"),
        ("ZX-81.9c-CANARY7", "ZX-81.9c-CANARY8"),
        ("ZX-81.9c-CANARY7", "ZX-81.9-CANARY7"),
        ("ZX-81.9c", "ZX-81.9c-CANARY7"),
        ("ZX-81ab-EU-WEST", "ZX-81ab-EU"),
        ("v5.3.2-FAST-TRACK", "v5.3.1-FAST-TRACK"),
        ("v5.3.2-FAST-TRACK", "v5.3.2-FAST-TRACK-extra"),
    ],
)
def test_whole_suffix_and_release_tag(key, other):
    assert references(f"See {key}.") == (key.lower(),)
    assert not missing_identifiers(key, [row(key)])
    assert missing_identifiers(key, [row(other, llm_rerank_score=10)])
    assert reserve_references(key, "demo", [], [row(other)]) == []


def test_revision_comparison_needs_both_revisions_even_with_a_grade():
    q = "Compare revision abcdefa and f192837"
    first = row("Commit abcdefa.", llm_rerank_score=10)
    assert assess_text(q, [first, row("f192837c")]).missing_revision
    assert not assess_text(q, [first, row("f192837")]).missing_revision
    assert not lookup_keys("defaced outside", query=True)
    assert not lookup_keys("123456789", query=True)


def test_missing_name_in_english_question_is_not_a_graded_match():
    rows = [row("Restart the Atlas service.", llm_rerank_score=10)]
    assert missing_subjects("How do we restart Orion?", rows)
    assert not missing_subjects("How do we restart Atlas?", rows)
    assert not missing_subjects("restart Orion", rows)


@pytest.mark.parametrize(
    "nearby",
    ["R19-Q.72", "R19-Q.72-Cobalt6", "R19-X.72-Cobalt5", "R19-Q.72 and Cobalt5"],
)
def test_phase_tag_must_be_contiguous_and_match_every_segment(nearby):
    key = "R19-Q.72-Cobalt5"
    assert references(key) == (key.lower(),)
    assert not missing_identifiers(key, [row(key + ".")])
    assert missing_identifiers(key, [row(nearby, llm_rerank_score=10)])
    direct = row("R19-Q.72 completed.")
    assert reserve_references("R19-Q.72", "demo", [], [row(key), direct]) == [direct]


@pytest.mark.parametrize("field", ["title", "task_id", "conversation_notes: task_id"])
def test_task_slug_is_only_a_reference_in_structured_fields(field):
    preamble = "demo hybrid session record:\n"
    line = f"{field}: ZW-450.7b-PLAN-REVIEW\n"
    body = preamble + line + "done: accepted"
    assert not missing_identifiers("ZW-450.7b", [row(body)])
    for wrong in ("ZW-450.7", "ZW-450.7c", "ZW-450"):
        assert missing_identifiers(wrong, [row(body)])
    assert missing_identifiers("ZW-450.7b", [row(line)])
    assert missing_identifiers("ZW-450.7b", [row(preamble + "Questions: ZW-450.7b?")])
    assert missing_identifiers(
        "ZW-450.7b", [row(preamble + "done: ZW-450.7b-PLAN-REVIEW")]
    )


def test_lookup_uses_current_revision_then_checks_exact_boundaries(tmp_path):
    from types import SimpleNamespace
    from blackholememory.retrieval_references import title_candidates

    path = tmp_path / "revisions.db"

    class Reader(ReferenceReader):
        def _read_connection(self):
            return sqlite3.connect(path)

    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE memories(memory_id, project, lifecycle, updated_at, title, current_revision_id);
        CREATE INDEX idx_memories_project_lifecycle_time ON memories(project,lifecycle,updated_at DESC,memory_id);
        CREATE TABLE memory_revisions(memory_id, revision_id, content);
        INSERT INTO memories VALUES('a','demo','active',1,'Report','current');
        INSERT INTO memory_revisions VALUES('a','old','Commit a123abc.');
        INSERT INTO memory_revisions VALUES('a','current','Commit f123abc.');
    """)
    db.close()
    service = SimpleNamespace(repository=Reader())
    assert not title_candidates(service, "demo", ("a123abc",), set())
    assert not title_candidates(service, "other", ("f123abc",), set())
    assert not title_candidates(service, "demo", ("f123abc",), {"a"})
    assert title_candidates(service, "demo", ("f123abc",), set())[0]["id"] == "a"


def test_calendar_lookup_and_complete_release():
    assert parse_time("Release v5.3.2-FAST-TRACK").versions == ("5.3.2-fast-track",)
    for day in ("5 мая 2025", "May 5, 2025", "05.05.2025", "2025-05-05"):
        assert lookup_keys(day, query=True) == ("2025-05-05",)
        match = row("2025-05-05 Orion completed.")
        assert reserve_references(
            f"Orion {day}", "demo", [], [row("2025-05-06 Orion"), match]
        ) == [match]
    assert not lookup_keys("31 февраля 2025", query=True)


def test_metadata_candidate_needs_a_matching_body(tmp_path):
    path = tmp_path / "references.db"

    class Reader(ReferenceReader):
        def _read_connection(self):
            return sqlite3.connect(path)

    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE memories(memory_id, project, lifecycle, updated_at, title, upsert_key);
        CREATE INDEX idx_memories_project_lifecycle_time ON memories(project,lifecycle,updated_at DESC,memory_id);
        INSERT INTO memories VALUES('a','demo','active',1,NULL,'session:ZX-81.9c-other');
        INSERT INTO memories VALUES('b','other','active',1,NULL,'ZX-81.9c');
        INSERT INTO memories VALUES('c','demo','archived',1,NULL,'ZX-81.9c');
    """)
    db.close()
    key = "ZX-81.9c"
    assert Reader().find_title_references("demo", references(key)) == ["a"]
    assert (
        reserve_references(key, "demo", [], [row("No fact.\nQuestions: ZX-81.9c?")])
        == []
    )


def test_same_assertion_does_not_depend_on_which_channel_found_it():
    query = "Where are ZX-81 gateway logs stored?"
    text = "ZX-81 gateway logs are stored in the support directory."
    proof = local_evidence(query, [row(text, retrieval_route="title_reference")])
    assert proof and proof == local_evidence(
        query, [row(text, semantic_rank=11, raw_qdrant_score=0.73)]
    )
    for fields in (
        {"no_direct_answer": True},
        {"llm_rerank_score": 2},
        {"possible_conflict": True},
    ):
        assert not local_evidence(query, [row(text, **fields)])
    assert not local_evidence(query, [row(text.replace("ZX-81", "ZX-81b"))])
