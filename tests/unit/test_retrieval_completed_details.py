"""Completed actions must bind the requested detail to the same task and subject."""

import pytest

from blackholememory.api_models import MemoryAdvancedSearchRequest as Request
from blackholememory.retrieval_policy import evaluate
from blackholememory.retrieval_structured import structured_evidence


def hit(done, **metadata):
    return {
        "content": f"Demo hybrid session record:\ntitle: ZX-86 change\ndone: {done}\nnext: review",
        "metadata": {
            "project": "demo",
            "semantic_rank": 2,
            "lexical_rank": 21,
            "raw_qdrant_score": 0.65,
            **metadata,
        },
    }


STAGE = "На каком этапе обработки пакетных запросов HTTP и REST в ZX-86 решили проверять границы проекта?"
ACTION = (
    "Batch HTTP/REST project-scope boundary implemented; validation before first write"
)
LOCATION = "Где после внедрения ZX-86 можно было посмотреть digest, состояние и аренду контракта REST?"
ENDPOINT = "REST contract digest/state/lease in /demo/status"


@pytest.mark.parametrize("query,text", [(STAGE, ACTION), (LOCATION, ENDPOINT)])
def test_only_completed_detail_with_original_offsets(query, text):
    row = hit(text + "; other information")
    (proof,) = structured_evidence(query, [row])
    assert row["content"][proof["start"] : proof["end"]].strip() == text
    result = evaluate(Request(query=query, project="demo"), [row])
    assert result["status"] == "weak"
    assert not structured_evidence(query, [row, row])
    assert not structured_evidence(query, [row, hit(text, project="elsewhere")])
    for fields in (
        {"llm_rerank_score": 1},
        {"possible_conflict": True},
        {"no_direct_answer": True},
        {"semantic_rank": 8},
        {"lexical_rank": 60},
        {"reviewed_relevance": True},
    ):
        assert not structured_evidence(query, [hit(text, **fields)])


@pytest.mark.parametrize(
    "query,done",
    [
        (STAGE, ACTION.replace("REST", "FTP")),
        (STAGE, ACTION.replace("validation", "another service")),
        (STAGE, ACTION.replace("before", "if")),
        (STAGE, ACTION.replace("before", "")),
        (STAGE, "Planned " + ACTION),
        (LOCATION, ENDPOINT.replace("lease", "backup")),
        (LOCATION, ENDPOINT.replace("in /demo/status", "; cache in /demo/status")),
        (LOCATION, ENDPOINT.replace("in /demo/status", ", backup in /demo/status")),
        (LOCATION, ENDPOINT.replace("in /demo/status", "\nnext: in /demo/status")),
        (LOCATION, ENDPOINT + "; ZX-87 enabled"),
        (LOCATION.replace("после внедрения", "после отката"), ENDPOINT),
        (LOCATION.replace("ZX-86", "ZX-86a"), ENDPOINT),
    ],
)
def test_missing_relation_or_wrong_scope(query, done):
    assert not structured_evidence(query, [hit(done)])
