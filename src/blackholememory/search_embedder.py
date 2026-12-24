"""Request-scoped transport options for query embeddings."""

from __future__ import annotations

from copy import copy
from math import isfinite
from typing import Any


def search_embedder(embedding_model: Any, remaining_seconds: float) -> Any:
    """Bound a Mem0 OpenAI search without changing the shared writer's client."""
    if not isfinite(remaining_seconds) or remaining_seconds <= 0:
        raise TimeoutError("embedding budget exhausted")
    client = getattr(embedding_model, "client", None)
    if not callable(getattr(client, "with_options", None)):
        return embedding_model

    from mem0.embeddings.openai import OpenAIEmbedding

    if not isinstance(embedding_model, OpenAIEmbedding):
        return embedding_model
    isolated = copy(embedding_model)
    # with_options shares the connection pool. Only the original client owns it.
    isolated.client = client.with_options(timeout=remaining_seconds, max_retries=0)
    return isolated
