#!/usr/bin/env bash
""":"; R="$(cd "$(dirname "$0")/.." && pwd)"; if [ -n "${VIRTUAL_ENV:-}" ] && [ -x "${VIRTUAL_ENV}/bin/python" ]; then P="${VIRTUAL_ENV}/bin/python"; elif [ -x "${R}/.venv/bin/python" ]; then P="${R}/.venv/bin/python"; else P=python3; fi; exec "$P" "$0" "$@" #"""

# Restores the latest `nexora` dump into a test database and checks it against
# its manifest.
#
# Usage:
#   bash scripts/restore_backup.py --target-db nexora_restore_check
#   python scripts/restore_backup.py --target-db <name>_restore_check
#       [--backup-dir <folder>]
#
# Shell/Python polyglot script: under `bash`, the second line resolves the
# interpreter as `scripts/restore_from_archive.py` does and re-executes itself
# with it; for Python that line is only a string.
#
# Steps:
# 1. Rejects `--target-db` (exit code 2) when it does not end in
#    `_restore_check`, is a protected database (nexora, airflow, superset,
#    postgres, template0, template1), does not exist or is not owned by
#    `etl_writer`.
# 2. Takes the latest run folder of `--backup-dir` and checks the SHA-256 and
#    the size of the three dumps against `manifest.sha256` and
#    `manifest.jsonl`; on any mismatch it exits with 1 before touching any
#    database.
# 3. Requires the folder to live inside the destination mounted in the Airflow
#    container (`data/backups` of the repo <-> `/opt/airflow/backups`).
# 4. Counts the tables of core, marts and meta in `nexora` (before).
# 5. Reads the TOC list with `pg_restore -l` in the Airflow container and drops
#    the `pg_stat_statements` extension (not trusted and not part of the data).
#    `pg_restore -f - -L /dev/stdin --clean --if-exists --no-owner
#    --no-privileges` turns the dump into plain SQL on stdout without
#    connecting to any database. The output is streamed into a temporary host
#    file (mode 0600, always deleted at the end) without the exact line
#    `SET transaction_timeout = 0;`, a PostgreSQL 17+ setting that the 16 server
#    rejects; every other line is kept byte for byte. If that line appears more
#    than once, or `pg_restore` exits non-zero, the script exits with 1 without
#    running `psql`. The size of the SQL is printed, and `psql` 18 of the
#    Airflow image applies it in a single transaction with `ON_ERROR_STOP=1`, so
#    any SQL error rolls everything back.
# 6. Compares the restored count of every table with `row_counts` of the
#    manifest; both sets of tables must match.
# 7. Counts `nexora` again (after) and requires it to be unchanged.
#
# Connection: NEXORA_PG_DSN and ETL_WRITER_PASSWORD (etl_writer), from the
# environment or from `.env` at the repo root. `psql` gets a connection string
# without password and with `host=postgres` (compose network); the password
# travels only in `PGPASSWORD` of the environment of `docker exec -e PGPASSWORD`,
# never in the argument list. Neither `pg_restore` call connects to a database
# or receives the password.
# Backup folder: `--backup-dir` or NEXORA_BACKUP_DIR (default `data/backups`,
# relative to the repo root).

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

import psycopg  # noqa: E402
from psycopg.conninfo import conninfo_to_dict, make_conninfo  # noqa: E402

from nexora.governance import backup  # noqa: E402

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

TARGET_SUFFIX = "_restore_check"
PROTECTED_DATABASES: frozenset[str] = frozenset(
    {"nexora", "airflow", "superset", "postgres", "template0", "template1"}
)
TARGET_OWNER = "etl_writer"
SOURCE_DATABASE = backup.SNAPSHOT_DATABASE
DUMP_FILE = f"{SOURCE_DATABASE}{backup.DUMP_SUFFIX}"
COMPLETED_RUN_PATTERN = re.compile(r"^\d{8}T\d{6}Z$", re.ASCII)

AIRFLOW_CONTAINER = "nexora-airflow-scheduler"
PSQL_BINARY = "/usr/python/bin/psql"
COMPOSE_DB_HOST = "postgres"
COMPOSE_DB_PORT = "5432"

# Bind mount of docker-compose.yml (`./data/backups:/opt/airflow/backups:rw`):
# the run folder `<HOST_BACKUP_DIR>/<run>` on the host is
# `<CONTAINER_BACKUP_DIR>/<run>` inside the Airflow container, where
# `pg_restore` reads the dump.
HOST_BACKUP_DIR = REPO_ROOT / "data" / "backups"
CONTAINER_BACKUP_DIR = PurePosixPath("/opt/airflow/backups")

EXCLUDED_TOC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\sEXTENSION - pg_stat_statements(\s|$)"),
    re.compile(r"\sCOMMENT - EXTENSION pg_stat_statements(\s|$)"),
)


# `pg_restore` 18 always writes this session setting; PostgreSQL 16 does not
# know it. Only a line exactly equal to it is dropped, and at most once.
UNSUPPORTED_SET_LINE = b"SET transaction_timeout = 0;"
TEMP_SQL_PREFIX = "nexora_restore_"


class RestoreError(RuntimeError):
    """The restore cannot proceed or its result does not reconcile."""


@dataclass(frozen=True)
class CountRow:
    """Rows of one table in the manifest and in the restored database."""

    table: str
    expected: int | None
    restored: int | None

    @property
    def matches(self) -> bool:
        return self.expected is not None and self.expected == self.restored


def validate_target_name(target: str) -> str:
    """Reject protected names and names without the ``_restore_check`` suffix."""
    if target in PROTECTED_DATABASES:
        raise ValueError(f"la base {target!r} está protegida y no puede ser destino")
    if not target.endswith(TARGET_SUFFIX) or target == TARGET_SUFFIX:
        raise ValueError(f"la base de destino debe terminar en {TARGET_SUFFIX!r}: {target!r}")
    return target


def latest_run(root: Path) -> Path:
    """Return the most recent completed run folder (never a ``.partial`` one)."""
    if not root.is_dir():
        raise RestoreError(f"la carpeta de respaldos {root} no existe")
    runs = sorted(
        entry
        for entry in root.iterdir()
        if entry.is_dir() and not entry.is_symlink() and COMPLETED_RUN_PATTERN.fullmatch(entry.name)
    )
    if not runs:
        raise RestoreError(f"no hay ejecuciones de respaldo completas en {root}")
    return runs[-1]


def container_path(host_path: Path) -> PurePosixPath:
    """Translate a path under :data:`HOST_BACKUP_DIR` to the Airflow container."""
    resolved = host_path.resolve()
    mount = HOST_BACKUP_DIR.resolve()
    if not resolved.is_relative_to(mount):
        raise RestoreError(
            f"el volcado debe estar en el destino montado ({mount} ↔ {CONTAINER_BACKUP_DIR}): "
            f"{resolved}"
        )
    return CONTAINER_BACKUP_DIR.joinpath(*resolved.relative_to(mount).parts)


def etl_password(settings: Any) -> str:
    """Return the ``etl_writer`` password from the settings or fail clearly."""
    password = conninfo_to_dict(settings.etl_conninfo()).get("password")
    if not password:
        raise RestoreError(
            "falta la contraseña de etl_writer: defina ETL_WRITER_PASSWORD en .env "
            "o inclúyala en NEXORA_PG_DSN"
        )
    return str(password)


def restore_conninfo(settings: Any, target: str) -> str:
    """Connection string of ``target`` for ``psql`` inside compose, without password."""
    params = conninfo_to_dict(settings.pg_dsn)
    params.pop("password", None)
    params.update(host=COMPOSE_DB_HOST, port=COMPOSE_DB_PORT, dbname=target)
    return make_conninfo("", **params)


def filter_toc(toc: str) -> str:
    """Drop the ``pg_stat_statements`` extension entries from a ``pg_restore -l`` list."""
    kept = [
        line
        for line in toc.splitlines()
        if line.startswith(";") or not any(p.search(line) for p in EXCLUDED_TOC_PATTERNS)
    ]
    return "".join(f"{line}\n" for line in kept)


def list_argv(dump: PurePosixPath) -> list[str]:
    return ["docker", "exec", AIRFLOW_CONTAINER, "pg_restore", "-l", str(dump)]


def sql_argv(dump: PurePosixPath) -> list[str]:
    """``pg_restore`` that writes plain SQL to stdout, reading the TOC list from stdin."""
    return [
        "docker",
        "exec",
        "-i",
        AIRFLOW_CONTAINER,
        "pg_restore",
        "-f",
        "-",
        "-L",
        "/dev/stdin",
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-privileges",
        str(dump),
    ]


def psql_argv(conninfo: str) -> list[str]:
    """``psql`` 18 of the Airflow image that applies SQL from stdin in one transaction."""
    return [
        "docker",
        "exec",
        "-i",
        "-e",
        "PGPASSWORD",
        AIRFLOW_CONTAINER,
        PSQL_BINARY,
        "--no-psqlrc",
        "--quiet",
        "-v",
        "ON_ERROR_STOP=1",
        "--single-transaction",
        "--no-password",
        f"--dbname={conninfo}",
    ]


def _run(argv: list[str], what: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(argv, check=True, capture_output=True, text=True, **kwargs)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip()
        raise RestoreError(f"{what} falló con código {error.returncode}: {detail}") from None
    except OSError as error:
        raise RestoreError(f"{what} no se pudo ejecutar: {error}") from None


def filter_sql(source: IO[bytes], sink: IO[bytes]) -> int:
    """Copy ``source`` to ``sink`` line by line without :data:`UNSUPPORTED_SET_LINE`.

    Only a whole line equal to it is dropped; any variant passes unchanged.
    Raises :class:`RestoreError` when it appears more than once. Returns the
    number of bytes written.
    """
    seen = 0
    written = 0
    for line in source:
        content = line[:-1] if line.endswith(b"\n") else line
        if content == UNSUPPORTED_SET_LINE:
            seen += 1
            if seen > 1:
                raise RestoreError(
                    f"la línea {UNSUPPORTED_SET_LINE.decode()!r} aparece más de una vez "
                    "en el SQL generado; no se aplica"
                )
            continue
        sink.write(line)
        written += len(line)
    return written


def generate_sql(dump: PurePosixPath, toc: str, sink: IO[bytes]) -> int:
    """Stream the SQL of ``dump`` into ``sink`` through :func:`filter_sql`."""
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(
                sql_argv(dump),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
            )
        except OSError as error:
            raise RestoreError(f"pg_restore -f - no se pudo ejecutar: {error}") from None
        try:
            assert process.stdin is not None and process.stdout is not None
            try:
                process.stdin.write(toc.encode("utf-8"))
                process.stdin.close()
            except BrokenPipeError:
                pass
            written = filter_sql(process.stdout, sink)
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            if process.stdout is not None:
                process.stdout.close()
        code = process.wait()
        if code != 0:
            errors.seek(0)
            detail = errors.read().decode("utf-8", errors="replace").strip()
            raise RestoreError(f"pg_restore -f - falló con código {code}: {detail}")
    return written


def apply_sql(sql: IO[bytes], conninfo: str, password: str) -> None:
    """Feed ``sql`` to ``psql`` in the Airflow container; stderr becomes the error."""
    env = {**os.environ, "PGPASSWORD": password}
    try:
        result = subprocess.run(
            psql_argv(conninfo),
            stdin=sql,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
    except OSError as error:
        raise RestoreError(f"psql no se pudo ejecutar: {error}") from None
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RestoreError(f"psql falló con código {result.returncode}: {detail}")


def restore_dump(settings: Any, target: str, dump: PurePosixPath) -> int:
    """Restore ``dump`` (a path inside the Airflow container) into ``target``.

    Returns the size in bytes of the SQL applied.
    """
    password = etl_password(settings)
    listing = _run(list_argv(dump), "pg_restore -l")
    toc = filter_toc(listing.stdout)
    # mkstemp creates the file with mode 0600, readable only by its owner.
    fd, name = tempfile.mkstemp(prefix=TEMP_SQL_PREFIX, suffix=".sql")
    path = Path(name)
    try:
        with os.fdopen(fd, "wb") as sink:
            size = generate_sql(dump, toc, sink)
        print(f"SQL generado: {size} bytes")
        with path.open("rb") as sql:
            apply_sql(sql, restore_conninfo(settings, target), password)
    finally:
        path.unlink(missing_ok=True)
    return size


def compare_counts(expected: Mapping[str, int], restored: Mapping[str, int]) -> list[CountRow]:
    """One row per table of either side, sorted by name."""
    tables = sorted(set(expected) | set(restored))
    return [CountRow(table, expected.get(table), restored.get(table)) for table in tables]


def database_conninfo(settings: Any, dbname: str) -> str:
    """``etl_writer`` connection string of the host for ``dbname``."""
    return make_conninfo(settings.etl_conninfo(), dbname=dbname)


def connect(conninfo: str) -> Any:
    return psycopg.connect(conninfo, connect_timeout=backup.CONNECT_TIMEOUT_SECONDS)


def database_owner(settings: Any, target: str, conn_factory: Any = connect) -> str | None:
    """Owner of ``target`` read from ``pg_database``, ``None`` when it does not exist."""
    conninfo = database_conninfo(settings, SOURCE_DATABASE)
    with conn_factory(conninfo) as conn, conn.cursor() as cursor:
        cursor.execute(
            "select pg_get_userbyid(datdba) from pg_database where datname = %s", (target,)
        )
        row = cursor.fetchone()
    return None if row is None else str(row[0])


def count_database(settings: Any, dbname: str, conn_factory: Any = connect) -> dict[str, int]:
    """Row counts of the tables of core, marts and meta in ``dbname``."""
    with conn_factory(database_conninfo(settings, dbname)) as conn, conn.cursor() as cursor:
        return backup.count_tables(cursor)


def manifest_row_counts(folder: Path) -> dict[str, int]:
    for entry in backup.read_manifest(folder):
        if entry.get("database") == SOURCE_DATABASE:
            counts = entry.get("row_counts")
            if isinstance(counts, dict):
                return {str(table): int(rows) for table, rows in counts.items()}
    raise RestoreError(f"manifest.jsonl de {folder.name} no trae row_counts de {SOURCE_DATABASE}")


def resolve_backup_dir(value: str | None, settings: Any) -> Path:
    """``--backup-dir`` or the configured one, relative to the repo root."""
    path = Path(value) if value else Path(settings.backup_dir)
    return path if path.is_absolute() else REPO_ROOT / path


def load_settings() -> Any:
    """Settings with ``.env`` of the repo root, as ``scripts/restore_from_archive.py``."""
    from nexora.common.config import Settings

    return Settings(_env_file=REPO_ROOT / ".env")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/restore_backup.py",
        description=(
            "Restaura el volcado más reciente de nexora en una base de prueba tras "
            "verificar SHA-256 y tamaño contra los manifiestos, y compara los conteos."
        ),
    )
    parser.add_argument(
        "--target-db",
        required=True,
        help="Base de destino; debe terminar en _restore_check y ser de etl_writer.",
    )
    parser.add_argument(
        "--backup-dir",
        default=None,
        help="Carpeta de respaldos (por defecto NEXORA_BACKUP_DIR o data/backups).",
    )
    return parser


def _fail(message: str, code: int = EXIT_FAILED) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code


def main(argv: Sequence[str] | None = None, conn_factory: Any = connect) -> int:
    args = build_parser().parse_args(argv)
    try:
        target = validate_target_name(args.target_db)
    except ValueError as exc:
        return _fail(str(exc), EXIT_USAGE)

    settings = load_settings()
    try:
        etl_password(settings)
        owner = database_owner(settings, target, conn_factory)
    except RestoreError as exc:
        return _fail(str(exc))
    except psycopg.Error as exc:
        return _fail(f"PostgreSQL: {str(exc).strip()}")
    if owner is None:
        return _fail(f"la base {target!r} no existe", EXIT_USAGE)
    if owner != TARGET_OWNER:
        return _fail(f"la base {target!r} es de {owner!r}, no de {TARGET_OWNER!r}", EXIT_USAGE)

    try:
        folder = latest_run(resolve_backup_dir(args.backup_dir, settings))
    except RestoreError as exc:
        return _fail(str(exc))
    problems = backup.verify_manifest(folder)
    if problems:
        print(f"error: respaldo {folder.name} no verificado en {folder}", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return EXIT_FAILED
    print(f"verificado: {folder.name} en {folder} (sha256 y tamaño correctos)")

    try:
        expected = manifest_row_counts(folder)
        dump = container_path(folder / DUMP_FILE)
        before = count_database(settings, SOURCE_DATABASE, conn_factory)
        restore_dump(settings, target, dump)
        restored = count_database(settings, target, conn_factory)
        after = count_database(settings, SOURCE_DATABASE, conn_factory)
    except RestoreError as exc:
        return _fail(str(exc))
    except psycopg.Error as exc:
        return _fail(f"PostgreSQL: {str(exc).strip()}")

    rows = compare_counts(expected, restored)
    print("tabla | origen (volcado) | restaurado")
    for row in rows:
        shown_expected = "-" if row.expected is None else row.expected
        shown_restored = "-" if row.restored is None else row.restored
        print(f"{row.table} | {shown_expected} | {shown_restored}")
    status = EXIT_OK
    mismatched = [row.table for row in rows if not row.matches]
    if mismatched:
        print(f"error: conteos distintos en {len(mismatched)} tablas", file=sys.stderr)
        status = EXIT_FAILED
    if before != after:
        print(f"error: los conteos de {SOURCE_DATABASE} cambiaron", file=sys.stderr)
        status = EXIT_FAILED
    if status == EXIT_OK:
        print(
            f"conteos iguales: {len(rows)} tablas restauradas en {target}; "
            f"{SOURCE_DATABASE} sin cambios"
        )
    return status


if __name__ == "__main__":
    sys.exit(main())
