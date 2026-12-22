"""Backups of the PostgreSQL databases: run folders and retention.

Each backup run writes one folder under the backup root named after its UTC
start time, ``YYYYMMDDTHHMMSSZ``. While the run is in progress the folder carries
the ``.partial`` suffix, so a failed run never leaves a folder that looks
complete.

Retention works only on folder names, never on ``mtime``: a folder is expired
when the UTC date in its name is more than :data:`RETENTION_DAYS` days before
the UTC date of ``now`` (29 and 30 days are kept, 31 is deleted). Orphan
``.partial`` folders follow the same rule, so a recent one, which may belong to
a run still in progress, is kept. Anything whose name does not match
:data:`RUN_NAME_PATTERN`, any non-directory and any symbolic link is never
touched, and neither is the folder of the current run.
"""

from __future__ import annotations

import logging
import re
import shutil
from datetime import UTC, date, datetime
from pathlib import Path

LOGGER = logging.getLogger(__name__)

RETENTION_DAYS: int = 30
PARTIAL_SUFFIX: str = ".partial"
RUN_NAME_FORMAT: str = "%Y%m%dT%H%M%SZ"
RUN_NAME_PATTERN: re.Pattern[str] = re.compile(r"^(\d{8}T\d{6}Z)(\.partial)?$", re.ASCII)


def run_date(name: str) -> date | None:
    """Return the UTC date encoded in a run folder name.

    ``None`` when the name does not match :data:`RUN_NAME_PATTERN` or does not
    encode a valid timestamp (for example ``20261399T000000Z``).
    """
    match = RUN_NAME_PATTERN.fullmatch(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), RUN_NAME_FORMAT).date()
    except ValueError:
        return None


def _utc_today(now: datetime) -> date:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(UTC).date()


def expired_runs(root: Path, now: datetime, keep: str | None = None) -> list[Path]:
    """Return the run folders under ``root`` older than the retention window.

    A folder is expired when ``(today UTC - date in its name).days`` is greater
    than :data:`RETENTION_DAYS`. Completed and ``.partial`` folders follow the
    same rule. ``keep`` names a folder that is never returned (the current run,
    with or without its ``.partial`` suffix). A missing ``root`` yields an empty
    list. The result is sorted by name.
    """
    today = _utc_today(now)
    if not root.is_dir():
        return []
    protected: set[str] = set()
    if keep:
        base = keep.removesuffix(PARTIAL_SUFFIX)
        protected = {base, base + PARTIAL_SUFFIX}
    expired: list[Path] = []
    for entry in root.iterdir():
        if entry.name in protected or entry.is_symlink() or not entry.is_dir():
            continue
        day = run_date(entry.name)
        if day is None:
            continue
        if (today - day).days > RETENTION_DAYS:
            expired.append(entry)
    return sorted(expired, key=lambda path: path.name)


def apply_retention(root: Path, now: datetime | None = None, keep: str | None = None) -> list[str]:
    """Delete the expired run folders under ``root`` and return their names.

    ``now`` defaults to the current UTC time and is injectable for tests.
    ``keep`` is the name of the current run, which is never deleted.
    """
    current = datetime.now(UTC) if now is None else now
    removed: list[str] = []
    for path in expired_runs(root, current, keep=keep):
        shutil.rmtree(path)
        LOGGER.info("Removed expired backup run %s", path.name)
        removed.append(path.name)
    return removed
