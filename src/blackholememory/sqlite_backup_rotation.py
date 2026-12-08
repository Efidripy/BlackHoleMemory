"""Rotation of pre-repair SQLite copies kept next to the live BHM database.

Every repair or migration leaves a full ~1 GB copy of the database in a
``backups`` directory and nothing ever removed them.  Rotation keeps the newest
copies per directory and deletes older ones once they pass an age gate.
"""

from __future__ import annotations

import logging
import shutil
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path


_LOGGER = logging.getLogger(__name__)

KEEP_NEWEST = 2
MIN_AGE_DAYS = 14


def backup_directories(database: str | Path) -> list[Path]:
    """BHM-owned backup roots for this database; never a folder outside the runtime."""

    data_dir = Path(database).resolve().parent
    roots = [data_dir / "backups"]
    # Repo layout keeps manual copies in .runtime/backups beside .runtime/live-memory.
    if data_dir.parent.name == ".runtime":
        roots.append(data_dir.parent / "backups")
    return roots


def _is_link(path: Path) -> bool:
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    return path.is_symlink() or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _is_backup(path: Path) -> bool:
    if _is_link(path):
        return False
    if path.is_file():
        return path.suffix == ".sqlite3"
    return path.is_dir() and any(path.rglob("*.sqlite3"))


def rotate_sqlite_backups(
    database: str | Path,
    *,
    keep_newest: int = KEEP_NEWEST,
    min_age_days: float = MIN_AGE_DAYS,
    now: datetime | None = None,
) -> list[str]:
    """Delete stale backup copies and return the removed paths."""

    cutoff = (now or datetime.now(UTC)) - timedelta(days=min_age_days)
    removed: list[str] = []
    for root in backup_directories(database):
        if not root.is_dir() or _is_link(root):
            continue
        items = sorted(
            (item for item in root.iterdir() if _is_backup(item)),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for item in items[keep_newest:]:
            if datetime.fromtimestamp(item.stat().st_mtime, UTC) > cutoff:
                continue
            try:
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    for sidecar in (item.with_name(item.name + "-wal"), item.with_name(item.name + "-shm")):
                        sidecar.unlink(missing_ok=True)
                    item.unlink()
            except OSError:  # a locked or foreign-owned copy must not stop the rest
                _LOGGER.warning("cannot rotate SQLite backup %s", item, exc_info=True)
                continue
            removed.append(str(item))
    if removed:
        _LOGGER.info("rotated stale SQLite backups: %s", removed)
    return removed
