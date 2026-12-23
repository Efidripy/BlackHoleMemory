"""Verify that a native Mem0/Qdrant projection is searchable without fallback."""

from __future__ import annotations

import argparse
import json
import os
import re
from urllib.error import URLError
from urllib.request import Request
from typing import Any

from blackholememory.config import settings
from blackholememory.local_endpoint_policy import open_local_url
from blackholememory.local_endpoint_policy import read_bounded_response
from blackholememory.mem0_adapter import get_mem0_memory
from blackholememory.mem0_adapter import get_qdrant_client
from blackholememory.mem0_adapter import global_collection_name
from blackholememory.mem0_adapter import local_collection_name
from blackholememory.projection_generation_binding import active_projection_generation_bindings
from blackholememory.resource_limits import LLM_INVENTORY_HTTP_TIMEOUT_SECONDS
from blackholememory.runtime_endpoints import endpoint_url


def _provider_is_live(base_url: str) -> bool:
    try:
        request = Request(f"{base_url.rstrip('/')}/models", method="GET")
        with open_local_url(
            request,
            timeout=LLM_INVENTORY_HTTP_TIMEOUT_SECONDS,
            endpoint=base_url,
        ) as response:
            read_bounded_response(response, limit=128)
            return int(getattr(response, "status", 0) or 0) == 200
    except (OSError, URLError, ValueError):
        return False


def _resolve_authoritative_provider_endpoint() -> None:
    """Keep the standalone acceptance probe aligned with the local launcher.

    A historical Docker-host value may remain in ``~/.bhm/.env`` while the
    authoritative Windows runtime and LM Studio are loopback services.  The
    probe is read-only, so it may redirect only this process when that exact
    stale value is present and the canonical loopback provider is live.
    """

    configured = str(settings.mem0_openai_base_url or "").strip().rstrip("/")
    loopback = endpoint_url("lm_studio").rstrip("/")
    if not re.fullmatch(r"https?://172\.18\.0\.1:\d+/v1", configured):
        return
    if not _provider_is_live(loopback):
        return
    settings.mem0_openai_base_url = loopback
    os.environ["OPENAI_BASE_URL"] = loopback
    os.environ["BHM_MEM0_OPENAI_BASE_URL"] = loopback


def _find_native_point(collection_name: str) -> Any | None:
    client = get_qdrant_client()
    points, _offset = client.scroll(
        collection_name=collection_name,
        limit=1000,
        with_payload=True,
        with_vectors=False,
    )
    for point in points or []:
        payload = dict(getattr(point, "payload", None) or {})
        if payload.get("user_id") == settings.mem0_user_id and str(payload.get("data") or "").strip():
            return point
    return None


def _collection_dimensions(collection_name: str) -> int:
    info = get_qdrant_client().get_collection(collection_name)
    return int(info.config.params.vectors.size)


def _model_for_dimensions(dimensions: int) -> str:
    if dimensions == 768:
        return "text-embedding-nomic-embed-text-v1.5"
    if dimensions == 1024:
        return "text-embedding-bge-m3"
    raise RuntimeError(f"unsupported native collection dimensions: {dimensions}")


def _local_route(project: str) -> tuple[str, str, int]:
    database = settings.runtime_dir / "live-memory" / "memories.sqlite3"
    bindings = active_projection_generation_bindings(database)
    normalized = project.replace("_", "-")
    binding = next(
        (
            item
            for item in bindings
            if item.project == project or item.project.replace("_", "-") == normalized
        ),
        None,
    )
    if binding is not None:
        return binding.target_collection, binding.embedding_model, binding.vector_dimensions
    collection = local_collection_name(project)
    dimensions = _collection_dimensions(collection)
    return collection, _model_for_dimensions(dimensions), dimensions


def _search_native(
    *,
    collection_name: str,
    model_name: str,
    dimensions: int,
    query: str,
    source_id: Any,
    point_id: Any,
) -> tuple[int, int]:
    previous_model = settings.mem0_embedding_model
    previous_dimensions = settings.mem0_embedding_dims
    try:
        settings.mem0_embedding_model = model_name
        settings.mem0_embedding_dims = dimensions
        get_mem0_memory.cache_clear()
        memory = get_mem0_memory(collection_name, ensure_collection=False)
        result = memory.search(
            query,
            top_k=20,
            filters={
                "user_id": settings.mem0_user_id,
                "AND": [{"source_id": source_id}],
            },
        )
        results = result.get("results") if isinstance(result, dict) else []
        results = results if isinstance(results, list) else []
        matched = [
            item
            for item in results
            if isinstance(item, dict)
            and (
                str((item.get("metadata") or {}).get("source_id") or "") == str(source_id or "")
                or str(item.get("id") or "") == str(point_id or "")
            )
        ]
        return len(results), len(matched)
    finally:
        settings.mem0_embedding_model = previous_model
        settings.mem0_embedding_dims = previous_dimensions
        get_mem0_memory.cache_clear()


def validate(project: str = "blackholememory") -> dict[str, Any]:
    _resolve_authoritative_provider_endpoint()
    contours = []
    routes = (
        ("LOCAL", *_local_route(project)),
        ("GLOBAL", global_collection_name(), _model_for_dimensions(_collection_dimensions(global_collection_name())), _collection_dimensions(global_collection_name())),
    )
    for origin, collection_name, model_name, dimensions in routes:
        point = _find_native_point(collection_name)
        if point is None:
            contours.append({"origin": origin, "ok": False, "reason": "no native point with user_id and data"})
            continue
        payload = dict(getattr(point, "payload", None) or {})
        content = str(payload.get("data") or "")
        query = " ".join(content.split()[:12])
        result_count, matched_count = _search_native(
            collection_name=collection_name,
            model_name=model_name,
            dimensions=dimensions,
            query=query,
            source_id=payload.get("source_id"),
            point_id=getattr(point, "id", ""),
        )
        contours.append(
            {
                "origin": origin,
                "ok": bool(matched_count),
                "collection": collection_name,
                "point_id": str(getattr(point, "id", "") or ""),
                "source_id": payload.get("source_id"),
                "query": query,
                "result_count": result_count,
                "matched_count": matched_count,
            }
        )
    return {
        "ok": all(bool(item.get("ok")) for item in contours) and len(contours) == 2,
        "mutation": False,
        "project": project,
        "contours": contours,
        "path": "native-mem0-qdrant",
        "note": "Read-only native acceptance; compatibility fallback is not called by this probe.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="blackholememory")
    args = parser.parse_args()
    result = validate(args.project)
    # The Windows console may still be cp1252; escaped JSON keeps the probe
    # machine-readable even when a memory contains Cyrillic or other Unicode.
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
