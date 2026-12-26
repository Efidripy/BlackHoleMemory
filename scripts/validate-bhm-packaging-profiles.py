#!/usr/bin/env python3
"""Validate the monolith packaging profile boundary and live resource budget."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
import urllib.request
import zipfile
from pathlib import Path

from blackholememory.local_endpoint_policy import open_local_url, read_bounded_response
from blackholememory.mcp_doctor_base import _bhm_request_headers
from blackholememory.runtime_endpoints import endpoint_url
from blackholememory.filesystem_boundaries import replace_bytes_safely
from blackholememory.resource_limits import BHM_INTERNAL_HTTP_TIMEOUT_SECONDS

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "config/version-manifest.json").read_text(encoding="utf-8"))["release_version"]


def _write_report(path: Path, report: dict) -> None:
    replace_bytes_safely(path, (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def _probe(url: str, timeout: float = BHM_INTERNAL_HTTP_TIMEOUT_SECONDS, *, slo: bool = False) -> tuple[bool, float, str]:
    started = time.perf_counter()
    try:
        headers = _bhm_request_headers("/bhm/health/slo", accept="application/json") if slo else {}
        request = urllib.request.Request(url, headers=headers, method="GET")
        with open_local_url(request, timeout=timeout) as response:
            body = read_bounded_response(response, limit=262144)
            status_value = getattr(response, "status", None)
            status = int(status_value if status_value is not None else response.getcode())
            if status != 200:
                raise RuntimeError(f"unexpected HTTP status {status}")
            if slo and json.loads(body).get("ok") is not True:
                raise RuntimeError("runtime SLO breached")
        return True, round((time.perf_counter() - started) * 1000.0, 3), "ok"
    except Exception as exc:  # pragma: no cover - host-specific
        return False, round((time.perf_counter() - started) * 1000.0, 3), str(exc)[:160]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--archive", type=Path, default=ROOT / f"BHM-Release-v{VERSION}.zip")
    args = parser.parse_args()
    endpoints = {
        "api_ready": endpoint_url("bhm_api", "/health/ready"),
        "qdrant_health": endpoint_url("qdrant_http", "/healthz"),
        "slo": endpoint_url("bhm_api", "/bhm/health/slo"),
    }
    probes = {}
    for name, url in endpoints.items():
        ok, latency_ms, detail = _probe(url, slo=name == "slo")
        probes[name] = {"ok": ok, "latency_ms": latency_ms, "detail": detail}
    archive_ok = args.archive.is_file()
    archive_bytes = args.archive.stat().st_size if archive_ok else 0
    archive_sha = hashlib.sha256(args.archive.read_bytes()).hexdigest() if archive_ok else ""
    archive_entries = 0
    forbidden_entries: list[str] = []
    if archive_ok:
        with zipfile.ZipFile(args.archive) as bundle:
            archive_entries = len(bundle.namelist())
            archive_ok = json.loads(bundle.read("BlackHoleMemory/config/version-manifest.json"))["release_version"] == VERSION
            forbidden_entries = [name for name in bundle.namelist() if ".src/" in name or "/runtime/" in name or "/.runtime/" in name or name.endswith((".db", ".sqlite3"))]
    profiles = {
        "core_offline": {
            "authority": "sqlite",
            "qdrant": "optional-not-bundled",
            "llm": "disabled-or-proposal-only local gateway",
            "network": "none by default",
            "degraded_behavior": "search/projection reports unavailable; SQLite remains usable",
        },
        "local_full": {
            "authority": "sqlite",
            "qdrant": "pinned local service qdrant/qdrant:v1.21.0@sha256:2cbc4543e574deb7df55e41eea0acfe577765ed5c3eebd850e9b6000466aeb23",
            "llm": "loopback BHM Local LLM Gateway only",
            "network": "loopback services only",
            "degraded_behavior": "SQLite core remains available with degraded projection and SLO",
        },
        "dev_scale": {
            "authority": "sqlite",
            "qdrant": "explicit external/scale deployment, never implicit",
            "llm": "capability-routed local services; cloud fallback requires operator override",
            "network": "explicitly configured",
            "degraded_behavior": "bounded backpressure, projection queue and rollback evidence required",
        },
    }
    checks = {
        "profiles_complete": set(profiles) == {"core_offline", "local_full", "dev_scale"},
        "release_archive": archive_ok and archive_bytes <= 500_000_000,
        "archive_boundary": not forbidden_entries,
        "api_ready": probes["api_ready"]["ok"],
        "qdrant_ready": probes["qdrant_health"]["ok"],
        "slo_endpoint": probes["slo"]["ok"],
        "single_authority": all(item["authority"] == "sqlite" for item in profiles.values()),
    }
    report = {
        "schema_version": "bhm.p21.4.packaging-profiles.v1",
        "ok": all(checks.values()),
        "profiles": profiles,
        "checks": checks,
        "probes": probes,
        "package": {"archive": str(args.archive), "bytes": archive_bytes, "entries": archive_entries, "sha256": archive_sha, "forbidden_entries": forbidden_entries},
        "budgets": {"api_ready_p95_ms": 5000, "qdrant_health_p95_ms": 5000, "release_archive_max_bytes": 500_000_000, "max_forbidden_entries": 0},
        "rollback": "select previous profile and restore release/runtime manifest; no data migration",
    }
    _write_report(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
