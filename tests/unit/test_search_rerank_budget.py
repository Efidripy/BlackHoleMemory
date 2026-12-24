"""Offline tail-latency, fallback, private timing and grade-cache contracts."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from blackholememory import llm_rerank as llm
from blackholememory import retrieval_budget as budget
from blackholememory.rerank_cache import ScoreCache
from blackholememory.resource_limits import BHM_SEARCH_HTTP_TIMEOUT_SECONDS


def _hits():
    return [
        {"id": name, "metadata": {"source_id": name}, "content": "private text"}
        for name in ("first", "second")
    ]


async def _run(fn, trace, *, age=0.0, hits=None):
    return await budget.rerank_in_budget(
        fn,
        "private query",
        _hits() if hits is None else hits,
        time.perf_counter() - age,
        diagnostics=trace,
    )


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(llm, "_CACHE", ScoreCache())
    monkeypatch.setattr(
        llm, "_config", lambda: ("https://mock.invalid/v1", "fixture", 2, 2, 12)
    )
    monkeypatch.setattr(llm, "rerank_uses_paid", lambda: False)
    monkeypatch.setattr(llm, "local_chat_kwargs", lambda: {})
    monkeypatch.setattr(llm, "auth_headers", lambda: {})
    monkeypatch.setenv("BHM_LLM_RERANK_MODE", "listwise3")
    monkeypatch.setenv("BHM_LLM_RERANK_SKIP_GAP", "0")
    monkeypatch.setenv("BHM_LLM_RERANK_BLEND", "0")
    monkeypatch.setenv("BHM_PAID_RERANK", "0")

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

    monkeypatch.setattr(llm.httpx, "AsyncClient", Client)
    return llm._CACHE


def test_total_cutoff_and_model_cap_are_separate(monkeypatch):
    monkeypatch.delenv("BHM_LLM_RERANK_TIMEOUT_S", raising=False)
    calls = []

    async def rank(query, hits):
        calls.append(True)
        return hits[::-1]

    trace = {}
    assert asyncio.run(_run(rank, trace))[0]["id"] == "second"
    assert trace["deadline_ms"] == 15_000 and trace["reason"] == "ranked"
    assert 15 < budget._RERANK_CUTOFF < BHM_SEARCH_HTTP_TIMEOUT_SECONDS
    assert asyncio.run(_run(rank, trace, age=budget._RERANK_CUTOFF - 1.5))[0]["id"] == "second"
    assert 0 < trace["deadline_ms"] <= 1500
    assert asyncio.run(_run(rank, trace, age=budget._RERANK_CUTOFF + 1)) == _hits()
    assert trace["reason"] == "budget_exhausted" and not trace["deadline_ms"]
    assert asyncio.run(_run(rank, trace, hits=[])) == []
    assert trace["reason"] == "empty" and len(calls) == 2


@pytest.mark.parametrize("configured, expected", [("15", 15), ("2.75", 2.75), ("999", 15)])
def test_model_and_outer_deadline_share_one_cap(monkeypatch, configured, expected):
    monkeypatch.setenv("BHM_LLM_RERANK_TIMEOUT_S", configured)
    monkeypatch.setenv("BHM_LLM_RERANK", "1")
    monkeypatch.setenv("BHM_LLM_RERANK_BASE_URL", "https://mock.invalid/v1")
    monkeypatch.setenv("BHM_LLM_RERANK_MODEL", "fixture")
    monkeypatch.setattr(llm, "rerank_uses_paid", lambda: False)
    assert llm._config()[-1] == expected

    async def rank(query, hits):
        return hits[::-1]

    trace = {}
    assert asyncio.run(_run(rank, trace))[0]["id"] == "second"
    assert trace["deadline_ms"] == expected * 1000


@pytest.mark.parametrize("value", ["not-a-number", "", "inf", "-inf", "NaN", "0", "-1"])
def test_invalid_timeout_never_starts_scoring(monkeypatch, value):
    monkeypatch.setenv("BHM_LLM_RERANK_TIMEOUT_S", value)

    async def unexpected(*args):
        pytest.fail("invalid timeout must not dispatch")

    trace = {}
    assert asyncio.run(_run(unexpected, trace)) == _hits()
    assert not trace["enabled"] and trace["reason"] == "invalid_timeout"
    assert trace["deadline_ms"] == 0


@pytest.mark.parametrize("elapsed, accepted", [(14.5, True), (15.0, False)])
def test_slow_result_checked_against_wall_clock_before_timer_runs(monkeypatch, elapsed, accepted):
    monkeypatch.setenv("BHM_LLM_RERANK_TIMEOUT_S", "15")
    now = 100.0
    monkeypatch.setattr(budget, "time", SimpleNamespace(perf_counter=lambda: now))

    async def slow(query, hits):
        nonlocal now
        now += elapsed
        return hits[::-1]

    trace = {}
    result = asyncio.run(budget.rerank_in_budget(slow, "query", _hits(), now - 4, diagnostics=trace))
    assert trace["duration_ms"] == elapsed * 1000
    assert trace["reason"] == ("ranked" if accepted else "deadline")
    assert result == (_hits()[::-1] if accepted else _hits())


def test_external_cancellation_stops_shared_work_without_caching(model, monkeypatch):
    monkeypatch.setenv("BHM_LLM_RERANK_TIMEOUT_S", "15")

    async def exercise():
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def pending(*args):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        monkeypatch.setattr(llm, "_request_listwise3", pending)
        trace = {}
        task = asyncio.create_task(_run(llm.rerank_hits, trace))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(stopped.wait(), 1)
        assert trace["reason"] == "cancelled" and not model._values and not model._pending

    asyncio.run(exercise())


def test_deadline_cancels_last_waiter_and_retry_can_cache_success(model, monkeypatch):
    calls = []

    async def exercise():
        stopped = asyncio.Event()

        async def response(*_):
            calls.append(1)
            if len(calls) == 1:
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            return [2], [], [1]

        monkeypatch.setattr(llm, "_request_listwise3", response)
        monkeypatch.setattr(budget, "_MODEL_BUDGET_SECONDS", 0.05)
        trace = {}
        assert await _run(llm.rerank_hits, trace) == _hits()
        assert trace["status"] == "timed_out" and trace["reason"] == "deadline"
        await asyncio.wait_for(stopped.wait(), timeout=1)
        assert not model._values and not model._pending
        monkeypatch.setattr(budget, "_MODEL_BUDGET_SECONDS", 2)
        assert (await _run(llm.rerank_hits, trace))[0]["id"] == "second"
        assert not trace["cached"] and trace["cache_lookups"] == 1
        assert (await _run(llm.rerank_hits, trace))[0]["id"] == "second"
        assert trace["cached"] and trace["cache_hits"] == 1
        assert trace["reason"] == "cache_hit" and len(calls) == 2
        assert "private" not in json.dumps(trace)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "error, state, reason",
    [
        (httpx.ReadTimeout("private endpoint"), "timed_out", "provider_timeout"),
        (httpx.ConnectError("private endpoint"), "failed", "transport_error"),
        (ValueError("private response"), "failed", "provider_error"),
    ],
)
@pytest.mark.parametrize("mode", ["listwise3", "pointwise"])
def test_error_cannot_look_successful_or_leak_data(
    model, monkeypatch, caplog, error, state, reason, mode
):
    async def raises(*args):
        raise error

    monkeypatch.setenv("BHM_LLM_RERANK_MODE", mode)
    monkeypatch.setattr(llm, "_request_listwise3", raises)
    monkeypatch.setattr(llm, "_request_score", raises)
    trace = {}
    assert asyncio.run(_run(llm.rerank_hits, trace)) == _hits()
    assert trace["status"] == state and trace["reason"] == reason
    assert not trace["cached"] and not model._values
    assert "private" not in caplog.text + json.dumps(trace)


@pytest.mark.parametrize(
    "status, content, returned_model, finish_reason, reason",
    [
        (503, "private upstream failure", "fixture", "stop", "http_error"),
        (200, "private malformed output", "fixture", "stop", "invalid_response"),
        (200, '{"direct_answers": [', "fixture", "length", "truncated_response"),
        (200, '{"direct_answers": [2]}', "fixture", "length", "truncated_response"),
        (200, '{"direct_answers": [2]}', "private model", "stop", "model_mismatch"),
        (200, '{"irrelevant": [1, 2]}', "fixture", "stop", "ranked"),
    ],
)
def test_provider_response_outcome_is_bounded(
    model, monkeypatch, caplog, status, content, returned_model, finish_reason, reason
):
    token_limits = []

    async def post(self, url, **kwargs):
        token_limits.append(kwargs["json"]["max_tokens"])
        return httpx.Response(
            status,
            request=httpx.Request("POST", url),
            json={
                "model": returned_model,
                "choices": [{"finish_reason": finish_reason, "message": {"content": content}}],
            },
        )

    monkeypatch.setattr(llm.httpx.AsyncClient, "post", post, raising=False)
    monkeypatch.setattr(llm, "rerank_uses_paid", lambda: True)
    monkeypatch.setattr(llm, "outbound", lambda value: value)
    calls = []
    monkeypatch.setattr(llm, "record_call", lambda task, ok, _: calls.append((task, ok)))
    trace = {}
    result = asyncio.run(_run(llm.rerank_hits, trace))
    assert token_limits == [768]
    assert trace["reason"] == reason
    completed = reason == "ranked"
    assert trace["status"] == ("completed" if completed else "failed")
    assert calls == [("rerank", completed)]
    if completed:
        assert all(hit["metadata"].get("no_direct_answer") for hit in result)
    else:
        assert result == _hits()
        assert not model._values and not trace["cached"]
    assert "private" not in caplog.text + json.dumps(trace)


def test_diagnostics_are_request_local_in_concurrent_calls(model, monkeypatch):
    async def score(*args):
        await asyncio.sleep(0)
        return 9.0

    async def exercise():
        monkeypatch.setenv("BHM_LLM_RERANK_MODE", "pointwise")
        monkeypatch.setattr(llm, "_request_score", score)
        await _run(llm.rerank_hits, {})
        warm, mixed = {}, {}
        changed = _hits()
        changed[0]["content"] = "changed"
        await asyncio.gather(
            _run(llm.rerank_hits, warm), _run(llm.rerank_hits, mixed, hits=changed)
        )
        assert warm["cached"] and warm["cache_hits"] == warm["cache_lookups"] == 2
        assert (
            not mixed["cached"]
            and mixed["cache_hits"] == 1
            and mixed["cache_lookups"] == 2
        )
        assert budget._CURRENT.get() is None

    asyncio.run(exercise())


def test_disabled_and_confident_bypass(model, monkeypatch):
    trace = {}
    monkeypatch.setattr(llm, "_confident_head", lambda _: True)
    assert asyncio.run(_run(llm.rerank_hits, trace)) == _hits()
    assert trace["reason"] == "confident_head" and trace["status"] == "skipped"
    monkeypatch.setattr(llm, "_config", lambda: None)
    assert asyncio.run(_run(llm.rerank_hits, trace)) == _hits()
    assert not trace["enabled"] and trace["status"] == "disabled"


def test_cold_paid_config_does_not_block_loop_or_start_late_inference(
    model, monkeypatch
):
    monkeypatch.setenv("BHM_PAID_RERANK", "1")
    monkeypatch.setenv("BHM_LLM_RERANK", "1")
    monkeypatch.setattr(budget, "_MODEL_BUDGET_SECONDS", 0.05)
    release = threading.Event()

    def slow_config():
        release.wait(2)
        return None

    monkeypatch.setattr(llm, "_config", slow_config)

    async def exercise():
        trace = {}
        try:
            assert await _run(llm.rerank_hits, trace) == _hits()
            assert trace["reason"] == "deadline" and trace["duration_ms"] < 1000
            assert not model._pending
        finally:
            release.set()

    asyncio.run(exercise())
