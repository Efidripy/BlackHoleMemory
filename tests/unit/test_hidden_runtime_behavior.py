"""Behavior of detached startup and generated plugin paths on Windows."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PS = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(not PS, reason="Windows PowerShell required")


def run(script, *args, timeout=30):
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    return subprocess.run(
        [PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), *map(str, args)],
        capture_output=True, timeout=timeout, text=True, errors="replace", env=env,
    )


def test_workspace_has_independent_pipes_and_propagates_exit(tmp_path):
    scripts = tmp_path / "space in path" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("start-bhm-workspace.ps1", "bhm-detached.ps1"):
        shutil.copy(ROOT / "scripts" / name, scripts)
    (scripts / "runtime-endpoints.ps1").write_text(
        "function Get-BhmOperatorProbeTimeout { 1 }\n"
        "function Get-BhmRuntimeEndpoint { 'http://127.0.0.1' }\n"
        "function Invoke-RestMethod { throw 'not started' }\n"
    )
    marker = scripts / "done"
    (scripts / "start-bhm-authoritative.ps1").write_text(
        "param([switch]$NoWait, [int]$ShutdownTimeoutSec)\n"
        "if ($ShutdownTimeoutSec -ne 9) { exit 3 }\n"
        "if (-not $NoWait) { exit 17 }\n"
        "Write-Output 'started'\n[Console]::Error.WriteLine('warning')\n"
        "Start-Sleep -Seconds 5\nSet-Content (Join-Path $PSScriptRoot 'done') 'complete'\n"
    )
    wrapper = scripts / "start-bhm-workspace.ps1"
    assert run(wrapper, "-ShutdownTimeoutSec", 9).returncode == 17
    result = run(wrapper, "-NoWait", "-ShutdownTimeoutSec", 9, timeout=12)
    assert result.returncode == 0, result.stderr
    assert not marker.exists(), "Launcher waited for the lifetime of its child"
    deadline = time.monotonic() + 15
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker.exists()
    logs = scripts.parent / ".runtime/bootstrap"
    assert "started" in (logs / "bhm-stdout.log").read_text()
    assert "warning" in (logs / "bhm-stderr.log").read_text()


@pytest.mark.parametrize(("exit_code", "stream"), [(0, "stdout"), (1, "stderr")])
def test_qdrant_recovery_logs_and_reaches_sidecar(tmp_path, exit_code, stream):
    source = (ROOT / "scripts/start-bhm-authoritative.ps1").read_text(encoding="utf-8")
    recovery = source[source.index("# Qdrant is a rebuildable projection."):]
    (tmp_path / "probe.ps1").write_text(
        "param([int]$TimeoutSec)\nWrite-Output 'probe-started'\n"
        + ("[Console]::Error.WriteLine('offline')\n" if exit_code else "")
        + f"exit {exit_code}\n"
    )
    harness = tmp_path / "exercise.ps1"
    harness.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        "$runtimeRoot = $PSScriptRoot\n$qdrantScript = Join-Path $runtimeRoot 'probe.ps1'\n"
        "$SkipProjectionRecovery = $false\n$QdrantTimeoutSec = 10\n"
        "$result = @{ snapshot = @{ cutover = @{ mem0 = @{ status = 'projection-only' } } } }\n"
        "function Start-ProjectionSidecar { if ($ErrorActionPreference -ne 'Stop') { exit 9 }; 'sidecar-started' }\n"
        + recovery,
        encoding="utf-8-sig",
    )
    result = run(harness)
    assert result.returncode == 0, (result.stderr, result.stdout)
    assert "sidecar-started" in result.stdout
    log = (tmp_path / f"authoritative-qdrant-{stream}.log").read_text(encoding="utf-8-sig")
    assert "probe-started" in log
    if exit_code:
        assert "offline" in log
        assert "recovery is pending" in result.stdout


def test_plugin_generation_and_drift_use_same_custom_targets(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    for name in ("bhm-plugin-targets.ps1", "build-bhm-plugin-bundle.ps1", "validate-bhm-plugin-drift.ps1"):
        shutil.copy(ROOT / "scripts" / name, scripts)
    (repo / "config").mkdir()
    for name in ("plugin-source.json", "version-manifest.json", "bhm-marketplace.json"):
        shutil.copy(ROOT / "config" / name, repo / "config")
    shutil.copytree(ROOT / "plugins/bhm-codex-connector", repo / "plugins/bhm-codex-connector")
    config = repo / "config/plugin-source.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    targets = {entry["id"]: entry for entry in data["generated_targets"]}
    targets["codex-cache"]["root"] = "<user-profile>/other/cache/<version>"
    targets["codex-local"]["plugin_path"] = "custom/local-plugin"
    config.write_text(json.dumps(data))
    args = ("-WorkspaceRoot", tmp_path / "workspace", "-UserProfileRoot", tmp_path / "user", "-AsJson")
    build = scripts / "build-bhm-plugin-bundle.ps1"
    result = run(build, "-Target", "all", *args)
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 1
    bundle = json.loads(result.stdout)
    cache = tmp_path / "user/other/cache" / bundle["version"]
    assert (cache / ".codex-plugin/plugin.json").is_file()
    assert (tmp_path / "user/.codex/plugins/local/custom/local-plugin/README.md").is_file()
    drift = scripts / "validate-bhm-plugin-drift.ps1"
    checked = run(drift, "-RequireCache", *args)
    assert checked.returncode == 0, (checked.stderr, checked.stdout)
    assert all(t["status"] == "pass" for t in json.loads(checked.stdout)["targets"])
    (cache / "README.md").write_text("different")
    assert run(drift, "-RequireCache", *args).returncode == 1
    targets["codex-local"]["plugin_path"] = "../outside"
    config.write_text(json.dumps(data))
    assert run(build, "-Target", "codex-local", "-DryRun", *args).returncode != 0
