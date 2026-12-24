from __future__ import annotations

import asyncio
import math

import httpx
import pytest

from blackholememory import bhm_mcp, bhm_mcp_base
from blackholememory.agents import developer_agent
from blackholememory.agents.developer_agent import BHMRestClient, LocalLLMClient
from blackholememory.local_endpoint_policy import MAX_RESPONSE_BYTES, LocalEndpointError
from blackholememory.mcp_streamable_http_base import DEFAULT_DISPATCH_TIMEOUT_SECONDS
from blackholememory.resource_limits import (
    BHM_CODE_GRAPH_HTTP_TIMEOUT_SECONDS,
    BHM_CODE_INDEX_HTTP_TIMEOUT_SECONDS,
    BHM_CODE_STATUS_HTTP_TIMEOUT_SECONDS,
    BHM_INTERNAL_HTTP_TIMEOUT_SECONDS,
    BHM_SEARCH_HTTP_TIMEOUT_SECONDS,
    LLM_HTTP_TIMEOUT_SECONDS,
)


def test_bhm_rest_client_requires_local_endpoint() -> None:
    with pytest.raises(ValueError, match="loopback/private"):
        BHMRestClient("https://example.com/api", timeout=3)


def test_bhm_rest_client_disables_proxy_redirects_and_bounds_response(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def post(self, path: str, *, json: dict[str, object]):
            captured["path"] = path
            captured["json"] = json
            class FakeResponse:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {"ok": True}

            return FakeResponse()

    monkeypatch.setattr(developer_agent, "configured_caller_token", lambda: "test-token")
    monkeypatch.setattr(developer_agent.httpx, "Client", FakeClient)

    result = BHMRestClient("http://127.0.0.1:8000", timeout=3).post("/bhm/search", {"query": "x"})
    assert result == {"ok": True}
    assert captured["trust_env"] is False
    assert captured["follow_redirects"] is False
    assert captured["timeout"] == 3.0
    client = BHMRestClient("http://127.0.0.1:8000", timeout=999)
    client.post("/bhm/search", {"query": "x"})
    assert captured["timeout"] == BHM_SEARCH_HTTP_TIMEOUT_SECONDS
    client.post("/bhm/memories/batch-link", {"items": []})
    assert captured["timeout"] == BHM_INTERNAL_HTTP_TIMEOUT_SECONDS

    oversized = httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError, match="bounded limit"):
        developer_agent._bounded_httpx_json(oversized)


def test_owned_agent_http_clients_clamp_and_reject_non_finite_timeouts() -> None:
    assert developer_agent.BHMAgentExecutor.timeout == LLM_HTTP_TIMEOUT_SECONDS
    assert BHMRestClient("http://127.0.0.1:8000", timeout=999).timeout == float(BHM_INTERNAL_HTTP_TIMEOUT_SECONDS)
    assert LocalLLMClient("http://127.0.0.1:13666/v1", "test-model", "", 999).timeout == float(LLM_HTTP_TIMEOUT_SECONDS)

    with pytest.raises(ValueError, match="finite"):
        BHMRestClient("http://127.0.0.1:8000", timeout=math.inf)
    with pytest.raises(ValueError, match="finite"):
        LocalLLMClient("http://127.0.0.1:13666/v1", "test-model", "", math.nan)


def test_local_llm_generation_clients_disable_proxy_redirects(monkeypatch) -> None:
    captured: list[dict[str, object]] = []

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            captured.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

    monkeypatch.setattr(developer_agent.httpx, "AsyncClient", FakeAsyncClient)
    llm = LocalLLMClient("http://127.0.0.1:13666/v1", "test-model", "", 5)

    async def fake_variant(client, task_query, domain, context, headers, index, temperature):
        assert client is not None
        return "solution", {"prompt": 1, "completion": 1, "total": 2}

    async def fake_completion(messages, temperature, client=None, headers=None, proactive_memory_context=""):
        assert client is not None
        return "code", {"prompt": 1, "completion": 1, "total": 2}

    monkeypatch.setattr(llm, "_generate_solution_variant", fake_variant)
    monkeypatch.setattr(llm, "_chat_completion_async", fake_completion)

    solutions, _ = asyncio.run(llm._generate_solutions_async("task", "domain", [], 1))
    code_variants, _ = asyncio.run(llm._generate_code_from_plan_async("task", "domain", "plan", [], 1))

    assert solutions == ["solution"]
    assert code_variants == ["code"]
    assert len(captured) == 2
    assert all(kwargs["trust_env"] is False for kwargs in captured)
    assert all(kwargs["follow_redirects"] is False for kwargs in captured)
    assert all(kwargs["timeout"] == 5.0 for kwargs in captured)


def test_mcp_rest_client_disables_proxy_redirects_and_bounds_response(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        headers = {"content-length": "14"}
        content = b'{"ok":true}'

        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def get(self, path: str, *, params=None):
            captured["path"] = path
            captured["params"] = params
            return FakeResponse()

    monkeypatch.setattr(bhm_mcp_base, "_read_process_or_user_env_value", lambda _key: "t" * 32)
    monkeypatch.setattr(bhm_mcp.httpx, "Client", FakeClient)

    assert bhm_mcp._get("/health/ready") == {"ok": True}
    assert captured["trust_env"] is False
    assert captured["follow_redirects"] is False
    assert captured["timeout"] == float(BHM_INTERNAL_HTTP_TIMEOUT_SECONDS)
    assert captured["path"] == "/health/ready"

    oversized = httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError, match="bounded limit"):
        bhm_mcp._bounded_json_response(oversized)


def test_mcp_rest_client_rejects_remote_base_url_before_authenticated_transport(monkeypatch) -> None:
    monkeypatch.setattr(bhm_mcp_base, "DEFAULT_BASE_URL", "https://example.com/bhm")
    monkeypatch.setattr(bhm_mcp_base, "_read_process_or_user_env_value", lambda _key: "t" * 32)

    with pytest.raises(LocalEndpointError, match="loopback/private"):
        bhm_mcp._get("/health/ready")


def test_mcp_code_tools_use_operation_specific_timeouts(monkeypatch) -> None:
    captured: list[float] = []

    class FakeResponse:
        headers: dict[str, str] = {}
        content = b"{}"

        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {"ok": True}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.append(float(kwargs["timeout"]))

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def post(self, path: str, *, json=None):
            return FakeResponse()

    monkeypatch.setattr(bhm_mcp_base, "_read_process_or_user_env_value", lambda _key: "t" * 32)
    monkeypatch.setattr(bhm_mcp.httpx, "Client", FakeClient)

    assert BHM_INTERNAL_HTTP_TIMEOUT_SECONDS < BHM_SEARCH_HTTP_TIMEOUT_SECONDS < DEFAULT_DISPATCH_TIMEOUT_SECONDS
    for path in ("/bhm/search", "/bhm/context/compile", "/bhm/retrieval/explain"):
        bhm_mcp._post(path, {})
        assert captured.pop() == BHM_SEARCH_HTTP_TIMEOUT_SECONDS
    for path in ("/bhm/agent-context", "/bhm/search/advanced", "/bhm/search/by-source-ref"):
        bhm_mcp._post(path, {})
        assert captured.pop() == BHM_INTERNAL_HTTP_TIMEOUT_SECONDS
    bhm_mcp._post("/bhm/remember", {})
    bhm_mcp._post("/bhm/code-tools", {"operation": "status"})
    bhm_mcp._post("/bhm/code-tools", {"operation": "coverage"})
    bhm_mcp._post("/bhm/code-tools", {"operation": "projects"})
    bhm_mcp._post("/bhm/code-tools", {"operation": "index", "build_graph": True, "defer_graph": True})
    bhm_mcp._post("/bhm/code-tools", {"operation": "index", "graph_only": True})

    assert captured == [
        float(BHM_INTERNAL_HTTP_TIMEOUT_SECONDS),
        float(BHM_CODE_STATUS_HTTP_TIMEOUT_SECONDS),
        float(BHM_CODE_STATUS_HTTP_TIMEOUT_SECONDS),
        float(BHM_CODE_STATUS_HTTP_TIMEOUT_SECONDS),
        float(BHM_CODE_INDEX_HTTP_TIMEOUT_SECONDS),
        float(BHM_CODE_GRAPH_HTTP_TIMEOUT_SECONDS),
    ]


def test_model_headers_without_injected_client_preserve_gateway_auth(monkeypatch):
    captured = {}

    class Client:
        def __init__(self, **options):
            captured.update(options)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            captured["closed"] = True

        async def post(self, url, *, json, headers, timeout):
            captured.update(headers=headers, timeout=timeout)
            return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    model = LocalLLMClient("http://127.0.0.1:13666/v1", "test-model", "test-only", 5, allow_paid=False)
    asyncio.run(model._chat_completion_async(
        [{"role": "user", "content": "test"}], 0, headers={"X-Test": "extra", "authorization": "wrong"}
    ))
    assert captured["headers"]["Authorization"] == "Bearer test-only"
    assert captured["headers"]["X-Test"] == "extra"
    assert captured["timeout"] == 5
    assert captured["closed"] and not captured["trust_env"] and not captured["follow_redirects"]
