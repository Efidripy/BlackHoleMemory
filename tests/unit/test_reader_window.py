"""The agent reads only the authorized prefix and preserves disputed context."""

import pytest

from blackholememory.agents.developer_agent._common_base import (
    _normalize_search_payload,
)
from blackholememory.agents.developer_agent._common_speculative import (
    SPECULATIVE_RAG_TEXT_LIMIT,
    _coerce_speculative_search_results,
    _format_speculative_memory_block,
)
from blackholememory.retrieval_parts import evidence_window
from blackholememory.retrieval_policy import _clause_budget


def page(size=5):
    return {
        "answerability": {
            "status": "weak",
            "signals": {"evidence_window": {"size": size}},
        },
        "memories": [
            {
                "id": str(i),
                "content": f"entry-{i} " + "x" * 1000,
                "metadata": {"semantic_type": "fact"},
            }
            for i in range(1, 9)
        ],
    }


@pytest.mark.parametrize("size", [3, 5, 7])
def test_reader_keeps_last_source_under_text_cap(size):
    payload = page(size)
    rows = _coerce_speculative_search_results(payload)
    assert len(rows) == len(_normalize_search_payload(payload)) == size
    text = _format_speculative_memory_block(rows)
    assert len(text) <= SPECULATIVE_RAG_TEXT_LIMIT
    assert all(f"entry-{i}" in text for i in range(1, size + 1))
    assert f"entry-{size + 1}" not in text


@pytest.mark.parametrize("invalid", [True, -1, 0, "7", 9, None])
def test_untrusted_size_and_refusal(invalid):
    payload = page(invalid)
    assert len(_coerce_speculative_search_results(payload)) == 3
    payload["answerability"]["status"] = "none"
    assert not _normalize_search_payload(payload)


@pytest.mark.parametrize("flag", ["open_temporal_conflict", "possible_conflict"])
@pytest.mark.parametrize("second,size", [(2, 3), (4, 5), (7, 7)])
def test_conflicting_simple_answer_includes_both_sides(flag, second, size):
    data = page()
    rows = data["memories"]
    for pos in (1, second):
        rows[pos - 1]["metadata"][flag] = True
    result = evidence_window({"status": "weak", "signals": {flag: True}}, rows)
    assert result["signals"]["evidence_window"] == {
        "size": size,
        "missing_parts": [],
        "complete": False,
    }
    data["answerability"] = result
    text = _format_speculative_memory_block(_coerce_speculative_search_results(data))
    assert "противоречия" in text and "entry-1" in text and f"entry-{second}" in text
    rows[second - 1]["metadata"]["lifecycle"] = "archived"
    rest = _format_speculative_memory_block(_coerce_speculative_search_results(data))
    assert (
        "противоречия" in rest
        and "entry-1" not in rest
        and f"entry-{second}" not in rest
    )


def test_missing_part_and_duplicate_conflict_do_not_become_confirmed_facts():
    data = page()
    data["answerability"]["signals"]["evidence_window"]["missing_parts"] = [2]
    for row in data["memories"][:2]:
        row["id"] = "duplicate"
        row["possible_conflict"] = True
    text = _format_speculative_memory_block(_coerce_speculative_search_results(data))
    assert "без подтверждения" in text and "противоречия" in text
    assert "entry-3" in text and "entry-1" not in text and "entry-2" not in text


def test_one_marked_side_does_not_claim_resolution_or_exceed_page():
    rows = page()["memories"][:4]
    decision = {"status": "weak", "signals": {"possible_conflict": True}}
    window = evidence_window(decision, rows)["signals"]["evidence_window"]
    assert window["size"] == 4 and not window["complete"]
    assert "evidence_window" not in decision["signals"]
    assert (
        "evidence_window"
        not in evidence_window(dict(decision, status="none"), rows)["signals"]
    )


def test_budget_uses_queue_size_and_remaining_time():
    assert _clause_budget(0, 0) == 0
    assert 4 < _clause_budget(0, 1) < _clause_budget(0, 2) < _clause_budget(0, 6) <= 8
    assert _clause_budget(8.5, 6) == 0.5
    assert _clause_budget(10, 2) == 0
