"""Exercise the actual PowerShell gates with disposable archives and a loopback fixture."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not SHELL, reason="PowerShell is required")


def _archive(root, version):
    archive = root / f"BHM-Release-v{version}.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("BlackHoleMemory/config/version-manifest.json", json.dumps({"release_version": version}))
        bundle.writestr("BlackHoleMemory/src/blackholememory/app.py", f"VERSION = {version!r}")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    Path(f"{archive}.sha256").write_text(f"{digest}  {archive.name}", encoding="ascii")
    return archive


def _run(script, tmp_path, *args):
    env = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}
    return subprocess.run(
        [SHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(ROOT / "scripts" / script), *map(str, args), "-AsJson"],
        capture_output=True, text=True, timeout=60, cwd=tmp_path,
        env={**env, "BHM_CALLER_TOKEN": "z" * 40, "TEMP": str(tmp_path), "TMP": str(tmp_path)},
    )


def test_upgrade_rollback_restores_existing_source_and_state(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Authorization") != "Bearer " + "z" * 40:
                self.send_error(401)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"collections":[]}')

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = _run(
                "validate-bhm-upgrade-rollback.ps1", tmp_path,
                "-FromArchive", _archive(tmp_path, "2.1.0"), "-ToArchive", _archive(tmp_path, "2.1.1"),
                "-PythonPath", sys.executable, "-QdrantCatalogUrl", f"http://127.0.0.1:{server.server_port}/catalog",
                "-ExpectedFromVersion", "v2.1.0", "-ExpectedToVersion", "2.1.1",
            )
        finally:
            server.shutdown()
            thread.join(timeout=3)
    assert result.returncode == 0, (result.stderr, result.stdout)
    assert len(result.stdout.splitlines()) == 1
    receipt = json.loads(result.stdout)
    assert receipt["rollback"]["frozen_shape_restored"]
    assert receipt["sqlite_runtime"]["preserved_rollback"]
    assert receipt["upgrade"]["version"] == "2.1.1"


def test_upgrade_rejects_reversed_versions_before_catalog(tmp_path):
    result = _run(
        "validate-bhm-upgrade-rollback.ps1", tmp_path,
        "-FromArchive", _archive(tmp_path, "2.1.1"), "-ToArchive", _archive(tmp_path, "2.1.0"),
        "-PythonPath", sys.executable,
    )
    assert result.returncode != 0
    assert "newer semantic version" in result.stderr


@pytest.mark.parametrize(("script", "args"), [
    ("validate-bhm-release-postinstall.ps1", ["-RequireTrust"]),
    ("prepare-bhm-promotion-bundle.ps1", ["-ReleaseArchive", "fixture.zip", "-OutputRoot", "out"]),
    ("verify-bhm-promotion-bundle.ps1", ["-BundleRoot", "out"]),
])
def test_trust_requires_independent_revision_before_reading_archive(tmp_path, script, args):
    result = _run(script, tmp_path, *args)
    assert result.returncode != 0
    assert "ExpectedSourceRevision" in result.stderr
