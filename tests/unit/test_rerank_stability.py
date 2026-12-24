"""Cold prompt bounds and repeat-request stability without an inference service."""

import asyncio

from blackholememory import llm_rerank
from blackholememory.llm_rerank import _listwise3_candidate_text


def test_focused_passage_contains_late_fact_and_excludes_generated_text():
    body = ("Routine maintenance completed. " * 85) + "Iris controller uses a 95 second timeout."
    generated = "\nSynonyms: Iris uses a made-up value.\nQuestions: Which timeout does Iris use?"
    blocks = _listwise3_candidate_text([{"content": body + generated}], "Iris controller timeout")
    assert "Iris controller uses a 95 second timeout." in blocks[0]
    assert "made-up" not in blocks[0]
    assert "Which timeout" not in blocks[0]
    assert len(blocks[0]) < 500


def test_full_shortlist_keeps_all_candidates_within_combined_prompt_budget():
    hits = [{"title": "x" * 1000, "content": "ordinary background " * 400} for _ in range(30)]
    blocks = _listwise3_candidate_text(hits, "cross language paraphrase")
    assert len(blocks) == 30
    assert len("\n".join(blocks)) <= 11_000
    assert all(f'id="{index}"' in block and "ordinary background" in block for index, block in enumerate(blocks, 1))


def test_same_trimmed_question_reuses_real_grade_but_keeps_internal_whitespace(monkeypatch):
    observed = []
    monkeypatch.setattr(llm_rerank, "_config", lambda: ("http://example.test", "model", 1, 1, 1.0))
    monkeypatch.setattr(llm_rerank, "auth_headers", lambda: {})
    monkeypatch.setattr(llm_rerank, "rerank_uses_paid", lambda: False)
    monkeypatch.setattr(llm_rerank, "local_chat_kwargs", lambda: {})
    monkeypatch.setenv("BHM_LLM_RERANK_MODE", "listwise3")
    monkeypatch.setattr(llm_rerank, "_CACHE", llm_rerank.ScoreCache())

    async def request(client, endpoint, model, query, selected, timeout):
        observed.append(query)
        return [1], [], []

    monkeypatch.setattr(llm_rerank, "_request_listwise3", request)
    for query in ("  code sample\n", "code sample", "code  sample"):
        result = asyncio.run(llm_rerank.rerank_hits(query, [{"id": "test", "content": "code"}]))
        assert result[0]["metadata"]["llm_rerank_score"] == 10.0
    assert observed == ["code sample", "code  sample"]


def test_russian_query_can_focus_on_late_english_evidence():
    body = "Generic project news. " * 85 + "The export enforces a size limit for archived logs."
    query = "Какие ограничения ввели на размер архивов при экспорте журналов?"
    block = _listwise3_candidate_text([{"content": body}], query)[0]
    assert "size limit for archived logs" in block


def test_default_listwise_candidate_budget_and_operator_override(monkeypatch):
    monkeypatch.setattr(llm_rerank, "rerank_uses_paid", lambda: False)
    monkeypatch.setenv("BHM_LLM_RERANK", "1")
    monkeypatch.setenv("BHM_LLM_RERANK_BASE_URL", "http://example.test")
    monkeypatch.setenv("BHM_LLM_RERANK_MODEL", "test")
    monkeypatch.delenv("BHM_LLM_RERANK_TOP_N", raising=False)
    monkeypatch.setenv("BHM_LLM_RERANK_MODE", "listwise3")
    assert llm_rerank._config()[2] == 10
    monkeypatch.setenv("BHM_LLM_RERANK_TOP_N", "21")
    assert llm_rerank._config()[2] == 21
    monkeypatch.delenv("BHM_LLM_RERANK_TOP_N")
    monkeypatch.setenv("BHM_LLM_RERANK_MODE", "pointwise")
    assert llm_rerank._config()[2] == 15
