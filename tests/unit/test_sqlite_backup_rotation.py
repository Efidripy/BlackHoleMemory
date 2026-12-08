from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from blackholememory.sqlite_backup_rotation import rotate_sqlite_backups


NOW = datetime(2026, 12, 8, tzinfo=UTC)


def _make(path: Path, days_old: float, *, directory: bool = False) -> Path:
    if directory:
        path.mkdir()
        (path / "observations.sqlite3").write_bytes(b"x")
    else:
        path.write_bytes(b"x")
    stamp = (NOW - timedelta(days=days_old)).timestamp()
    os.utime(path, (stamp, stamp))
    return path


def test_keeps_newest_and_recent_copies_and_removes_old_ones(tmp_path: Path) -> None:
    live = tmp_path / ".runtime" / "live-memory"
    (live / "backups").mkdir(parents=True)
    shared = tmp_path / ".runtime" / "backups"
    shared.mkdir()
    database = live / "memories.sqlite3"
    database.write_bytes(b"live")

    for name, days in (("pre-a", 1), ("pre-b", 2), ("pre-old", 40)):
        _make(live / "backups" / name, days, directory=True)
    for name, days in (("newest", 1), ("newer", 2), ("young", 5), ("old", 30)):
        _make(shared / f"memories-{name}.sqlite3", days)
    (shared / "memories-old.sqlite3-wal").write_bytes(b"x")
    report = _make(shared / "retention.json", 90)

    removed = rotate_sqlite_backups(database, now=NOW)

    assert sorted(Path(item).name for item in removed) == ["memories-old.sqlite3", "pre-old"]
    assert not (shared / "memories-old.sqlite3-wal").exists()
    assert (shared / "memories-young.sqlite3").exists()  # third newest, but under the age gate
    assert report.exists() and database.exists()


def test_outside_runtime_layout_touches_only_own_backups_dir(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    database = data / "memories.sqlite3"
    database.write_bytes(b"live")
    foreign = tmp_path / "backups"
    foreign.mkdir()
    for index in range(4):
        _make(foreign / f"user-{index}.sqlite3", 60)

    assert rotate_sqlite_backups(database, now=NOW) == []
    assert len(list(foreign.iterdir())) == 4
