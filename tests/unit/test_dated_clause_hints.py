"""Compound evidence must remain local to the requested event and project."""

import sqlite3
from types import SimpleNamespace
import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_clause_hints import clause_hints, admit_hints
from blackholememory.retrieval_corroboration import missing_subjects
from blackholememory.retrieval_policy import (
    evaluate,
    historical_question,
    prepare_review,
)
from blackholememory.retrieval_references import (
    ReferenceReader,
    references,
    title_candidates,
)
from blackholememory.retrieval_time import rank_temporal


def hit(text, mid="a", title="", project="demo", **meta):
    return dict(
        id=mid,
        content=text,
        title=title,
        score=0.7,
        project=project,
        metadata=dict(source_id=mid, project=project, **meta),
    )


@pytest.mark.parametrize(
    "label,other", [("Orbit-V12", "Orbit-V120"), ("v3.7.1", "v3.7.10")]
)
def test_one_release_on_one_date(label, other):
    q = f"What was the release status of {label} on July 5, 2025?"
    request = Request(project="demo", query=q)
    wrong = [
        hit(f"{other} release status 2025-07-05 passed", llm_rerank_score=10),
        hit(f"{label} release status 2025-06-05 failed", "b"),
    ]
    assert evaluate(request, wrong)["status"] == "none"
    joined = hit(
        f"{label} release status 2025-06-05; {other} release status 2025-07-05 passed",
        "c",
    )
    assert evaluate(request, [joined])["status"] == "none"
    exact = hit(f"{label} release status 2025-07-05 passed", "d")
    assert rank_temporal(q, [*wrong, exact])[0]["id"] == "d"
    assert not missing_subjects(q, [exact])
    assert missing_subjects("What did July implement?", [exact])


def test_compact_task_labels_do_not_relax_ordinary_suffixes():
    text = "Demo hybrid session record:\ntitle: p42.7-wi512-light-parser-family\ndone: WI-512 adds parsers"
    assert "p42.7" in references(text)
    assert "p42.7" not in references(text.replace("WI-512", "WI-513"))
    assert "p42.7" not in references(text.split("title: ")[1])
    q = "Что добавили для HTTP-валидаторов в P42.7 WI-512?"
    assert not missing_subjects(q, [hit(text)])
    assert missing_subjects(q.replace("HTTP", "Orbit"), [hit(text)])
    assert historical_question(
        "При каких условиях ADR-027 разрешал обновление и где действовала замена?"
    )


def test_dated_release_task_reaches_review_and_is_not_a_free_text_alias():
    q = "Какой статус проверки Orbit-V12 зафиксировали 5 июля 2025 года?"
    body = "Demo hybrid session record:\ntitle: Orbit-V12-SERVICE-HEALTH-20250705 final check\ndone: Orbit validation complete."
    row = hit(body, "new", "2025-07-05 Orbit validation report")
    assert not missing_subjects(q, [row])
    assert missing_subjects(q, [hit(body.split("title: ")[1])])
    rows = prepare_review(q, "demo", [hit("unrelated")], [row], None)
    assert rows[0]["id"] == "new"
    assert (
        rank_temporal(q, rows)[0]["metadata"]["time_evidence"]["basis"]
        == "date_mention"
    )


class Repo(ReferenceReader):
    def __init__(self, path):
        self.path = path

    def _read_connection(self):
        return sqlite3.connect(self.path)


def test_hints_recheck_authoritative_passage_and_current_revision(tmp_path):
    repo = Repo(tmp_path / "hints.db")
    service = SimpleNamespace(repository=repo)
    with repo._read_connection() as db:
        db.executescript("""
        CREATE TABLE memories(memory_id, project, lifecycle, updated_at, title, upsert_key,current_revision_id);
        CREATE TABLE memory_revisions(revision_id,memory_id,content);
        CREATE INDEX idx_memories_project_lifecycle_time ON memories(project,lifecycle,updated_at DESC,memory_id);
        INSERT INTO memories VALUES('a','demo','active',1,'Quartz audit snapshot','x','r1'),
         ('b','demo','active',1,'Cobalt queue refresh','y','r2'),
         ('c','other','active',1,'Cobalt queue refresh','y','r3'),
         ('d','demo','archived',1,'Quartz audit snapshot','z','r4');
        INSERT INTO memory_revisions VALUES('r1','a','ADR-431 active'),('r0','a','ADR-555 retired');
        """)
    db.close()
    q = "How did the Quartz audit snapshot change and how did Cobalt queue refresh work?"
    assert {v["id"] for v in clause_hints(service, "demo", q)} == {"a", "b"}
    assert not clause_hints(service, "unknown", q)
    assert not clause_hints(service, "demo", q * 12)
    assert not admit_hints(
        q,
        "demo",
        [],
        [
            hit("no matching text", title="Quartz audit snapshot"),
            hit("Cobalt queue refresh", project="other"),
            hit("Quartz audit snapshot", possible_conflict=True),
        ],
    )
    assert [
        r["id"] for r in title_candidates(service, "demo", ("adr-431",), set())
    ] == ["a"]
    assert not title_candidates(service, "demo", ("adr-555",), set())


def test_paired_counts_must_be_in_scope():
    q = "How many focused tests passed for Quartz in ZX-42 and Orion in ZX-73?"
    rows = [
        hit(
            f"Demo hybrid session record:\ntitle: {key} {name}\ndone: {key} validation complete.\nchecks: targeted {count} passed 1 warning.",
            key,
            retrieval_route="title_reference",
            llm_rerank_score=9,
        )
        for key, name, count in [("ZX-42", "Quartz", 13), ("ZX-73", "Orion", 8)]
    ]
    request = Request(project="demo", query=q)
    result = evaluate(request, rows)
    assert result["reason"] == "paired_measurements"
    assert [s["position"] for s in result["signals"]["local_evidence"]] == [1, 2]
    assert (
        evaluate(request.model_copy(update={"as_of": "2026-02-01"}), rows)["reason"]
        != "paired_measurements"
    )
    assert evaluate(request, rows[:1])["status"] == "none"
