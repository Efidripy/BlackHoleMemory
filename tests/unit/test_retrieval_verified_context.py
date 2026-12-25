"""Regression cases for independent readings and one request's search budget."""

import asyncio
import time
from copy import deepcopy

import pytest

from blackholememory import retrieval_policy as policy
from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_corroboration import missing_subjects

QUERY = "How many focused tests passed for the filesystem boundary in OP-431?"
BODY = "done: Added OP-431 filesystem boundary.\nchecks: Focused 27 tests passed; lint passed."


def hit(body=BODY, grade=4.6, **metadata):
    return {
        "content": body,
        "metadata": {"llm_rerank_score": grade, "project": "demo", **metadata},
    }


def evaluate(*rows, **kwargs):
    leader = hit(BODY.replace("OP-431", "OP-430"), 10)
    return policy.evaluate(
        Request(query=QUERY, project="demo", **kwargs), [leader, *rows]
    )


def test_count_cites_independent_context_without_changing_scores():
    row = hit()
    old = deepcopy(row)
    result = evaluate(row)
    assert (result["status"], result["reason"]) == ("weak", "verified_check_count")
    (proof,) = result["signals"]["local_evidence"]
    assert proof["position"] == 2 and row == old
    assert BODY[proof["start"] : proof["end"]] == "Focused 27 tests passed"


@pytest.mark.parametrize(
    "rows",
    [
        [hit(grade=1.5)],
        [hit(no_direct_answer=True)],
        [hit(project="foreign")],
        [hit(possible_conflict=True)],
        [hit(lifecycle="archived")],
        [hit(valid_to="2000-01-01T00:00:00Z")],
        [hit(BODY.replace("27", "not 27"))],
        [hit(BODY.replace("Focused", "Integration"))],
        [hit(BODY.replace("OP-431", "OP-432"))],
        [hit(BODY.replace("Added", "Planned"))],
        [hit(), hit(BODY.replace("27", "11"))],
        [
            hit(),
            *[hit("Other topic.") for _ in range(3)],
            hit(BODY.replace("27", "11")),
        ],
    ],
)
def test_context_cannot_override_uncertainty(rows):
    assert evaluate(*rows)["status"] == "none"


def test_context_count_does_not_override_explicit_scope():
    assert evaluate(hit(), history_scope="all")["reason"] != "verified_check_count"


def test_inferred_history_keeps_count_proof_but_explicit_scope_does_not():
    from blackholememory.memory_search_service import (
        MemorySearchDependencies,
        MemorySearchService,
    )

    async def ready():
        return None

    async def search(*args, **kwargs):
        assert kwargs["include_historical"]
        rows = [hit(BODY.replace("OP-431", "OP-430"), 10), hit()]
        return [dict(row, id=str(i)) for i, row in enumerate(rows)], len(rows)

    service = MemorySearchService(
        MemorySearchDependencies(
            ensure_provider_warmup_ready=ready,
            effective_search_project=lambda p: p,
            federated_search=search,
            advanced_search=None,
            serialize_vector_hit=dict,
            emit_memory_pulses=lambda rows: None,
            is_fallback_grace_error=lambda exc: False,
            fallback_grace_memories_response=None,
            local_collection_name=lambda p: p,
            global_collection_name=lambda: "global",
        )
    )
    original = Request(query=QUERY, project="demo", abstain=False)
    result = asyncio.run(service.execute(original))
    assert result["retrieval"]["history"]["inferred"] is True
    assert result["answerability"]["reason"] == "verified_check_count"
    assert original.history_scope is None
    explicit = original.model_copy(
        update={"history_scope": "all", "include_historical": True}
    )
    result = asyncio.run(service.execute(explicit))
    assert not result["retrieval"]["history"]["inferred"]
    assert result["answerability"]["reason"] != "verified_check_count"


def test_english_auxiliary_after_period_is_not_a_required_person():
    rows = [hit("Lakeside offers one group booking.")]
    assert not missing_subjects(
        "We chose Lakeside. Will one group booking cover us?", rows
    )
    assert missing_subjects("Does Will lead the Lakeside tour?", rows)
    assert missing_subjects("We chose Lakeside. Will Redwood cover us?", rows)


@pytest.mark.parametrize("failure", [False, True])
def test_identical_followup_queries_share_only_the_current_page(monkeypatch, failure):
    query = "What port does Relay1 use? What port does Relay2 use?"
    parts = policy.split_parts(query)
    calls = []

    async def lookup(text, project, **kwargs):
        calls.append((text, project, kwargs["files"], kwargs["offset"]))
        if failure:
            raise TimeoutError
        return [], 0

    monkeypatch.setattr(
        policy, "clause_queries", lambda ps: dict.fromkeys(ps, "same lookup")
    )
    for project in ("a", "b"):
        diagnostics = []
        batches = asyncio.run(
            policy.lookup_parts(
                query,
                project,
                [],
                {"files": [project]},
                lookup,
                time.perf_counter(),
                diagnostics=diagnostics,
            )
        )
        assert batches == dict.fromkeys(parts, [])
        expected = ["timed_out"] * 2 if failure else ["completed", "reused"]
        assert [d["status"] for d in diagnostics] == expected
    assert calls == [("same lookup", p, [p], 0) for p in ("a", "b")]
