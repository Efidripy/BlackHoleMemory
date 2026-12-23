from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def test_wl300_validator_is_fixture_only_and_green() -> None:
    script = Path(__file__).parents[2] / "scripts" / "validate-bhm-memory-class.py"
    completed = subprocess.run(
        [sys.executable, str(script)],
        check=True,
        capture_output=True,
        text=True,
    )
    report = json.loads(completed.stdout)
    assert report["schema_version"] == "bhm.wl300.1.memory-class-validation.v1"
    assert report["writes_live_state"] is False
    assert report["sqlite_fixture_only"] is True
    assert report["checks"]["plan_read_only"] is True
    assert report["checks"]["apply_ok"] is True
    assert report["checks"]["post_commit_confirmation"]["ok"] is True


def test_validator_detects_a_write_during_planning(monkeypatch):
    import runpy
    import sqlite3
    from contextlib import closing

    script = Path(__file__).parents[2] / "scripts" / "validate-bhm-memory-class.py"
    check = runpy.run_path(str(script))["_check"]
    original = check.__globals__["build_migration_plan"]

    def mutating_plan(database, backup):
        plan = original(database, backup)
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("PRAGMA user_version = 42")
        return plan

    monkeypatch.setitem(check.__globals__, "build_migration_plan", mutating_plan)
    monkeypatch.setitem(check.__globals__, "apply_migration", lambda *a, **kw: {})
    assert check()["plan_read_only"] is False
