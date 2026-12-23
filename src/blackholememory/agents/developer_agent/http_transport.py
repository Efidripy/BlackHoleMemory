"""Async model requests with gateway-owned authentication and timeouts."""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from ...llm_gateway import GatewayRequest, GatewayResult, LocalLLMGateway


async def complete_http(
    gateway: LocalLLMGateway,
    request: GatewayRequest,
    client: httpx.AsyncClient | None,
    headers: Mapping[str, str] | None,
) -> GatewayResult:
    async def transport(url, payload, request_headers, timeout):
        merged = httpx.Headers(headers or {})
        merged.update(request_headers)
        response = await session.post(url, json=payload, headers=merged, timeout=timeout)
        response.raise_for_status()
        value = response.json()
        if not isinstance(value, dict):
            raise RuntimeError("local LLM gateway expected JSON object")
        return value

    if client is not None:
        session = client
        return await gateway.acomplete_with_transport(request, transport)
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as session:
        return await gateway.acomplete_with_transport(request, transport)
