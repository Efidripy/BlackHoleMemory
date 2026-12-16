"""Narrow transport policy for the explicitly enabled paid ECPA tier."""

from __future__ import annotations

import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit


class PaidECPAEndpointError(ValueError):
    """The paid ECPA endpoint is absent, mismatched, or unsafe."""


@lru_cache(maxsize=1)
def load_paid_ecpa_config() -> tuple[str, str, str]:
    """Read the central endpoint and DPAPI key through the supported reader."""

    candidates = [
        Path(__file__).resolve().parents[4] / "workspace" / "control" / "scripts" / "shared" / "Read-ECPAConfig.ps1",
        Path(os.environ.get("GITHUB_WORKSPACE", "E:\\GitHub")) / "workspace" / "control" / "scripts" / "shared" / "Read-ECPAConfig.ps1",
    ]
    reader = next((candidate for candidate in candidates if candidate.is_file()), None)
    if reader is None:
        raise PaidECPAEndpointError("central ECPA reader is unavailable")
    try:
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(reader), "-AsJson", "-IncludeApiKey"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        payload = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise PaidECPAEndpointError("central ECPA credential could not be loaded") from exc
    base = str(payload.get("base_url", "")).strip().rstrip("/")
    model = str(payload.get("model", ""))
    key = str(payload.get("api_key", ""))
    if model != "gpt-6-luna" or not key or "\r" in key or "\n" in key:
        raise PaidECPAEndpointError("central ECPA configuration is incomplete")
    validate_paid_ecpa_endpoint(base)
    return base, model, key


def _central_base_url() -> str:
    path = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "ECPA-Endpoint-Migration" / "settings.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise PaidECPAEndpointError("central ECPA configuration is unavailable") from exc
    base = str(value.get("base_url", "")).strip().rstrip("/")
    if str(value.get("model", "")) != "gpt-6-luna":
        raise PaidECPAEndpointError("central ECPA model is not gpt-6-luna")
    return base


def validate_paid_ecpa_endpoint(value: str) -> str:
    """Accept only the exact HTTPS endpoint in the local central ECPA config."""

    raw = str(value or "").strip().rstrip("/")
    expected = _central_base_url()
    parsed = urlsplit(raw)
    if raw != expected or parsed.scheme.casefold() != "https" or parsed.hostname != "shrinkface.dev":
        raise PaidECPAEndpointError("paid ECPA URL does not match the trusted central endpoint")
    if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.path.startswith("/") or not parsed.path.endswith("/v1"):
        raise PaidECPAEndpointError("paid ECPA URL has invalid credentials, path, query, or fragment")
    if parsed.port not in (None, 443):
        raise PaidECPAEndpointError("paid ECPA URL has an unexpected port")
    return raw


def validate_paid_ecpa_request_url(value: str) -> str:
    """Validate the exact chat route derived from the trusted ECPA base."""

    raw = str(value or "").strip().rstrip("/")
    suffix = "/chat/completions"
    if not raw.endswith(suffix):
        raise PaidECPAEndpointError("paid ECPA request route is not chat completions")
    base = raw[: -len(suffix)]
    validate_paid_ecpa_endpoint(base)
    return raw


__all__ = [
    "PaidECPAEndpointError",
    "load_paid_ecpa_config",
    "validate_paid_ecpa_endpoint",
    "validate_paid_ecpa_request_url",
]
