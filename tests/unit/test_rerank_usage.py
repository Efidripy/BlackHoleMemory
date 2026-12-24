"""Offline paid rerank usage, including incomplete and rejected responses."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from blackholememory import llm_rerank as llm
from blackholememory import paid_llm
from blackholememory.rerank_cache import ScoreCache


@pytest.fixture
def replies(monkeypatch):
    with paid_llm._METRIC_LOCK:
        paid_llm._METRICS.clear()
    pending = []

    async def post(self, url, **kwargs):
        response = pending.pop(0)
        if isinstance(response, BaseException):
            raise response
        return httpx.Response(200, request=httpx.Request("POST", url), json=response)

    monkeypatch.setattr(llm.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(
        llm, "_config", lambda: ("https://mock.invalid/v1", "fixture", 2, 1, 15)
    )
    monkeypatch.setattr(llm, "_CACHE", ScoreCache())
    monkeypatch.setattr(llm, "rerank_uses_paid", lambda: True)
    monkeypatch.setattr(llm, "auth_headers", lambda: {})
    monkeypatch.setattr(llm, "local_chat_kwargs", lambda: {})
    monkeypatch.setattr(llm, "outbound", lambda value: value)
    monkeypatch.setenv("BHM_LLM_RERANK_MODE", "listwise3")
    monkeypatch.setenv("BHM_LLM_RERANK_SKIP_GAP", "0")
    yield pending
    with paid_llm._METRIC_LOCK:
        paid_llm._METRICS.clear()


def _reply(usage, *, finish="stop"):
    return {
        "model": "fixture",
        "choices": [
            {
                "message": {"content": '{"direct_answers":[1],"irrelevant":[2]}'},
                "finish_reason": finish,
            }
        ],
        "usage": usage,
    }


def _run(query="private search"):
    rows = [
        {"id": name, "content": "private body", "metadata": {}}
        for name in ("left", "right")
    ]
    return asyncio.run(llm.rerank_hits(query, rows))


def test_cache_does_not_double_count_usage_and_zero_reasoning_is_measured(replies):
    replies.extend(
        [
            _reply(
                {
                    "prompt_tokens": 40,
                    "completion_tokens": 9,
                    "completion_tokens_details": {
                        "reasoning_tokens": 0,
                        "private note": 92,
                    },
                    "user_id": 314159,
                    "prompt": "private query",
                }
            ),
            _reply({"prompt_tokens": 13, "completion_tokens": 2}),
            _reply(
                {
                    "prompt_tokens": 30,
                    "completion_tokens": 24,
                    "completion_tokens_details": {"reasoning_tokens": 17},
                }
            ),
        ]
    )
    assert _run() == _run()
    first = paid_llm.snapshot()["rerank"]
    assert first["calls"] == first["usage_calls"] == first["reasoning_calls"] == 1
    assert first["reasoning_tokens"] == 0
    _run("two")
    _run("three")
    assert not replies
    metrics = paid_llm.snapshot()["rerank"]
    assert metrics["calls"] == metrics["usage_calls"] == 3
    assert metrics["reasoning_calls"] == 2
    assert metrics["prompt_tokens"] == 83
    assert metrics["completion_tokens"] == 35
    assert metrics["reasoning_tokens"] == 17
    encoded = json.dumps(metrics)
    for forbidden in (
        "private",
        "user_id",
        "314159",
        "completion_tokens_details",
        "fixture",
    ):
        assert forbidden not in encoded


@pytest.mark.parametrize(
    "value", [None, -1, True, 2**80, 1.5, "12", {"private": 5}, [1]]
)
def test_invalid_usage_never_changes_a_valid_answer(replies, value):
    replies.extend(
        [
            _reply(value),
            _reply(
                {
                    "prompt_tokens": value,
                    "completion_tokens": value,
                    "completion_tokens_details": {"reasoning_tokens": value},
                }
            ),
        ]
    )
    for query in ("first", "second"):
        assert _run(query)[0]["metadata"]["llm_rerank_score"] == 10
    metrics = paid_llm.snapshot()["rerank"]
    assert metrics["calls"] == 2 and metrics["errors"] == 0
    assert metrics["usage_calls"] == metrics["reasoning_calls"] == 0
    assert (
        metrics["prompt_tokens"]
        == metrics["completion_tokens"]
        == metrics["reasoning_tokens"]
        == 0
    )


def test_rejected_response_can_report_usage_but_timeout_cannot(replies):
    replies.extend(
        [TimeoutError(), _reply({"completion_tokens": 768}, finish="length")]
    )
    for query in ("timeout", "truncated"):
        assert not _run(query)[0]["metadata"]
    metrics = paid_llm.snapshot()["rerank"]
    assert metrics["errors"] == metrics["calls"] == 2
    assert metrics["last_error_class"] == "_TruncatedResponse"
    assert metrics["usage_calls"] == 1
    assert metrics["completion_tokens"] == 768 and metrics["reasoning_calls"] == 0


def test_usage_extraction_failure_does_not_override_result_or_provider_error(
    replies, monkeypatch, caplog
):
    def broken(_):
        raise RuntimeError("private response")

    monkeypatch.setattr(llm, "record_rerank_usage", broken)
    replies.extend([_reply({"completion_tokens": 1}), _reply({}, finish="length")])
    assert _run()[0]["metadata"]["llm_rerank_score"] == 10
    assert not _run("second")[0]["metadata"]
    metrics = paid_llm.snapshot()["rerank"]
    assert metrics["calls"] == 2 and metrics["errors"] == 1
    assert metrics["last_error_class"] == "_TruncatedResponse"
    assert "private response" not in caplog.text


def test_local_completion_does_not_enter_paid_metrics(replies, monkeypatch):
    monkeypatch.setattr(llm, "rerank_uses_paid", lambda: False)
    replies.append(_reply({"prompt_tokens": 17}))
    assert _run()[0]["metadata"]["llm_rerank_score"] == 10
    assert paid_llm.snapshot() == {}
