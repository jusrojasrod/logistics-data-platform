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

A run dumps the databases of :data:`DATABASES`, in that order, with
``pg_dump --format=custom`` as ``backup_reader``. The connection string passed
to ``pg_dump`` never carries a password: it reaches the subprocess only through
``PGPASSWORD`` in its environment. The ``nexora`` dump uses a snapshot exported
by a ``repeatable read, read only`` transaction that stays open until the dump
ends; the row counts of every table of :data:`COUNTED_SCHEMAS` are taken in that
same transaction, so they describe exactly the content of the dump.

Every run folder holds one ``<database>.dump`` per database and two manifests:
``manifest.sha256`` (``sha256sum`` format, verifiable with ``sha256sum -c``) and
``manifest.jsonl`` (one JSON line per dump with its metadata).

Backups hold every row of the platform, so a run folder is readable only by its
owner: the ``.partial`` folder gets mode :data:`RUN_DIR_MODE` (0700) and every
dump and manifest gets :data:`RUN_FILE_MODE` (0600) before the manifests are
verified. The modes are set with an explicit ``chmod``, independent of the
process umask, and survive the final rename. If a ``chmod`` fails the run fails
and its ``.partial`` folder is deleted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nexora.common.config import Settings

LOGGER = logging.getLogger(__name__)

RETENTION_DAYS: int = 30
PARTIAL_SUFFIX: str = ".partial"
RUN_NAME_FORMAT: str = "%Y%m%dT%H%M%SZ"
RUN_NAME_PATTERN: re.Pattern[str] = re.compile(r"^(\d{8}T\d{6}Z)(\.partial)?$", re.ASCII)

DATABASES: tuple[str, ...] = ("airflow", "nexora", "superset")
SNAPSHOT_DATABASE: str = "nexora"
COUNTED_SCHEMAS: tuple[str, ...] = ("core", "marts", "meta")
DUMP_FORMAT: str = "custom"
DUMP_SUFFIX: str = ".dump"
MANIFEST_SHA256: str = "manifest.sha256"
MANIFEST_JSONL: str = "manifest.jsonl"
PG_DUMP: str = "pg_dump"
CONNECT_TIMEOUT_SECONDS: int = 10
RUN_DIR_MODE: int = 0o700
RUN_FILE_MODE: int = 0o600

COUNTED_TABLES_SQL: str = (
    "select n.nspname, c.relname from pg_class c "
    "join pg_namespace n on n.oid = c.relnamespace "
    "where c.relkind in ('r', 'p') and n.nspname = any(%s) "
    "order by n.nspname, c.relname"
)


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
        LOGGER.info("Respaldo vencido %s borrado", path.name)
        removed.append(path.name)
    return removed


@dataclass(frozen=True)
class Snapshot:
    """Exported snapshot of ``nexora`` and the row counts taken inside it."""

    snapshot_id: str
    snapshot_ts: str
    row_counts: dict[str, int] = field(default_factory=dict)


def run_name(now: datetime) -> str:
    """Return the run folder name for ``now``: its UTC time as ``YYYYMMDDTHHMMSSZ``."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(UTC).strftime(RUN_NAME_FORMAT)


def _utc_iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def count_tables(cursor: Any, schemas: Sequence[str] = COUNTED_SCHEMAS) -> dict[str, int]:
    """Return ``{"schema.table": rows}`` for every table of ``schemas``.

    Tables are those of ``relkind in ('r', 'p')`` in ``pg_class``. The counts use
    the snapshot of the transaction that owns ``cursor``.
    """
    from psycopg import sql

    cursor.execute(COUNTED_TABLES_SQL, (list(schemas),))
    tables = [(str(schema), str(table)) for schema, table in cursor.fetchall()]
    counts: dict[str, int] = {}
    for schema, table in tables:
        cursor.execute(
            sql.SQL("select count(*) from {}.{}").format(
                sql.Identifier(schema), sql.Identifier(table)
            )
        )
        row = cursor.fetchone()
        counts[f"{schema}.{table}"] = int(row[0])
    return counts


@contextmanager
def exported_snapshot(settings: Settings, dbname: str = SNAPSHOT_DATABASE) -> Iterator[Snapshot]:
    """Export a snapshot of ``dbname`` and count its tables inside the same transaction.

    The transaction is ``repeatable read, read only`` and stays open while the
    context is active, so ``pg_dump --snapshot`` can attach to it.
    """
    import psycopg
    from psycopg import IsolationLevel

    with psycopg.connect(
        settings.backup_conninfo(dbname),
        password=settings.backup_pgpassword(),
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
    ) as conn:
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        with conn.cursor() as cursor:
            cursor.execute("select pg_export_snapshot(), now()")
            snapshot_id, started = cursor.fetchone()
            counts = count_tables(cursor)
            LOGGER.info(
                "Instantánea %s exportada de %s con %d tablas contadas",
                snapshot_id,
                dbname,
                len(counts),
            )
            yield Snapshot(str(snapshot_id), _utc_iso(started), counts)
        conn.rollback()


def pg_dump_version() -> str:
    """Return the version reported by ``pg_dump --version`` (for example ``18.6``)."""
    result = subprocess.run([PG_DUMP, "--version"], check=True, capture_output=True, text=True)
    output = result.stdout.strip()
    match = re.search(r"\(PostgreSQL\)\s+(\S+)", output)
    return match.group(1) if match else output


def dump_database(
    settings: Settings, dbname: str, target: Path, snapshot: str | None = None
) -> None:
    """Dump ``dbname`` to ``target`` with ``pg_dump --format=custom``.

    ``--dbname`` gets the ``backup_reader`` connection string without a
    password; the password is passed only as ``PGPASSWORD`` in the environment
    of the subprocess, so it never appears in the argument list.
    """
    argv = [
        PG_DUMP,
        f"--format={DUMP_FORMAT}",
        "--no-password",
        f"--file={target}",
        f"--dbname={settings.backup_conninfo(dbname)}",
    ]
    if snapshot is not None:
        argv.append(f"--snapshot={snapshot}")
    env = {**os.environ, "PGPASSWORD": settings.backup_pgpassword()}
    try:
        subprocess.run(argv, env=env, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as error:
        LOGGER.error(
            "pg_dump de %s falló con código %s: %s",
            dbname,
            error.returncode,
            (error.stderr or "").strip(),
        )
        raise
    LOGGER.info("Volcado de %s escrito en %s", dbname, target.name)


def manifest_entry(
    path: Path,
    database: str,
    name: str,
    version: str,
    snapshot: Snapshot | None = None,
) -> dict[str, Any]:
    """Return the ``manifest.jsonl`` line of the dump at ``path``."""
    entry: dict[str, Any] = {
        "file": path.name,
        "database": database,
        "size_bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "created_ts": _utc_iso(datetime.now(UTC)),
        "format": DUMP_FORMAT,
        "pg_dump_version": version,
        "run_name": name,
    }
    if snapshot is not None:
        entry["row_counts"] = dict(snapshot.row_counts)
        entry["snapshot_ts"] = snapshot.snapshot_ts
    return entry


def restrict_mode(path: Path, mode: int) -> None:
    """Set ``mode`` on ``path`` with an explicit ``chmod``, ignoring the umask."""
    os.chmod(path, mode)


def write_manifests(folder: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    """Write ``manifest.sha256`` (sorted by file name) and ``manifest.jsonl``."""
    ordered = sorted(entries, key=lambda entry: str(entry["file"]))
    lines = [f"{entry['sha256']}  {entry['file']}" for entry in ordered]
    (folder / MANIFEST_SHA256).write_text("".join(f"{line}\n" for line in lines), "utf-8")
    jsonl = "".join(json.dumps(dict(entry), ensure_ascii=False) + "\n" for entry in entries)
    (folder / MANIFEST_JSONL).write_text(jsonl, "utf-8")


def read_manifest(folder: Path) -> list[dict[str, Any]]:
    """Return the entries of ``manifest.jsonl`` in ``folder``."""
    text = (folder / MANIFEST_JSONL).read_text("utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def verify_manifest(folder: Path, databases: Sequence[str] = DATABASES) -> list[str]:
    """Check the dumps of ``folder`` against both manifests.

    Returns the list of problems found (empty when everything matches): a
    missing or unreadable manifest, a missing database, a dump that does not
    exist, a size different from ``size_bytes`` or a ``sha256`` different from
    either manifest.
    """
    problems: list[str] = []
    try:
        entries = read_manifest(folder)
        sums_text = (folder / MANIFEST_SHA256).read_text("utf-8")
    except (OSError, ValueError) as error:
        return [f"manifiesto ilegible en {folder.name}: {error}"]
    sums: dict[str, str] = {}
    for line in sums_text.splitlines():
        digest, sep, file_name = line.partition("  ")
        if not sep:
            problems.append(f"línea inválida en {MANIFEST_SHA256}: {line!r}")
            continue
        sums[file_name] = digest
    expected_run = folder.name.removesuffix(PARTIAL_SUFFIX)
    seen: set[str] = set()
    for entry in entries:
        file_name = str(entry.get("file", ""))
        seen.add(str(entry.get("database", "")))
        path = folder / file_name
        if entry.get("run_name") != expected_run:
            problems.append(f"{file_name}: run_name {entry.get('run_name')!r} no es {expected_run}")
        if not file_name or not path.is_file():
            problems.append(f"{file_name or '(sin nombre)'}: el volcado no existe")
            continue
        size = path.stat().st_size
        if size != entry.get("size_bytes"):
            problems.append(f"{file_name}: tamaño {size} distinto de {entry.get('size_bytes')}")
        digest = _sha256(path)
        if digest != entry.get("sha256"):
            problems.append(f"{file_name}: sha256 no coincide con {MANIFEST_JSONL}")
        if digest != sums.get(file_name):
            problems.append(f"{file_name}: sha256 no coincide con {MANIFEST_SHA256}")
    if set(sums) != {str(entry.get("file", "")) for entry in entries}:
        problems.append(f"{MANIFEST_SHA256} y {MANIFEST_JSONL} no listan los mismos volcados")
    missing = [db for db in databases if db not in seen]
    if missing:
        problems.append(f"faltan volcados de: {', '.join(missing)}")
    return problems


def run_backup(root: Path, now: datetime | None = None, settings: Settings | None = None) -> Path:
    """Dump every database of :data:`DATABASES` into a new run folder under ``root``.

    The folder is written as ``<name>.partial`` and renamed to ``<name>`` only
    after the manifests are written and verified. The folder is left in
    :data:`RUN_DIR_MODE` and every dump and manifest in :data:`RUN_FILE_MODE`
    before the verification; on any error the ``.partial``
    folder is deleted and the error is raised again. ``root`` must exist.
    Returns the path of the completed run folder.
    """
    if settings is None:
        from nexora.common.config import get_settings

        settings = get_settings()
    started = datetime.now(UTC) if now is None else now
    name = run_name(started)
    final = root / name
    partial = root / (name + PARTIAL_SUFFIX)
    if final.exists():
        raise FileExistsError(f"la carpeta de respaldo {final} ya existe")
    partial.mkdir()
    try:
        restrict_mode(partial, RUN_DIR_MODE)
        version = pg_dump_version()
        entries: list[dict[str, Any]] = []
        for database in DATABASES:
            target = partial / f"{database}{DUMP_SUFFIX}"
            if database == SNAPSHOT_DATABASE:
                with exported_snapshot(settings, database) as snapshot:
                    dump_database(settings, database, target, snapshot=snapshot.snapshot_id)
                restrict_mode(target, RUN_FILE_MODE)
                entries.append(manifest_entry(target, database, name, version, snapshot))
            else:
                dump_database(settings, database, target)
                restrict_mode(target, RUN_FILE_MODE)
                entries.append(manifest_entry(target, database, name, version))
        write_manifests(partial, entries)
        for manifest in (MANIFEST_SHA256, MANIFEST_JSONL):
            restrict_mode(partial / manifest, RUN_FILE_MODE)
        problems = verify_manifest(partial)
        if problems:
            raise RuntimeError("manifiesto inconsistente: " + "; ".join(problems))
        partial.rename(final)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        LOGGER.error("Respaldo %s fallido: carpeta %s borrada", name, partial.name)
        raise
    LOGGER.info("Respaldo %s completo con %d volcados", name, len(entries))
    return final
