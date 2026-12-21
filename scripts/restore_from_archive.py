#!/usr/bin/env bash
""":"; R="$(cd "$(dirname "$0")/.." && pwd)"; if [ -n "${VIRTUAL_ENV:-}" ] && [ -x "${VIRTUAL_ENV}/bin/python" ]; then P="${VIRTUAL_ENV}/bin/python"; elif [ -x "${R}/.venv/bin/python" ]; then P="${R}/.venv/bin/python"; else P=python3; fi; exec "$P" "$0" "$@" #"""

# Restaura una partición archivada de `raw` en un esquema de prueba.
#
# Uso:
#   bash scripts/restore_from_archive.py --partition YYYY-MM --target-schema <esquema>
#   python scripts/restore_from_archive.py --partition YYYY-MM --target-schema <esquema>
#       [--archive-dir <carpeta>] [--replace]
#
# Script políglota shell/Python: con `bash`, la segunda línea resuelve el
# intérprete igual que `scripts/seed_db.sh` (el `VIRTUAL_ENV/bin/python` del
# entorno virtual activo; si no hay, `.venv/bin/python` del repo; si tampoco
# existe, `python3` del PATH) y se reejecuta con él; para Python esa línea es
# solo una cadena.
#
# Pasos:
# 1. Rechaza como destino los esquemas protegidos (raw, stg, core, marts, meta,
#    quarantine, tms) antes de leer nada.
# 2. Verifica el SHA-256 y el conteo de cada Parquet contra `manifest.json`;
#    una partición alterada sale con código 1 sin conectar a la base.
# 3. Crea el esquema de destino si no existe y una tabla por tabla archivada con
#    los tipos del manifiesto; carga las filas con COPY y restaura `jsonb` con
#    cast desde texto. Todo en una transacción.
# 4. Compara el conteo del manifiesto (antes) con el de la tabla restaurada
#    (después); cualquier diferencia deshace la transacción y sale con 1.
#
# Conexión: NEXORA_PG_DSN y ETL_WRITER_PASSWORD (etl_writer), del entorno o de
# `.env` en la raíz del repo, las mismas credenciales que `scripts/seed_db.sh`.
# Carpeta del archivo: `--archive-dir` o NEXORA_ARCHIVE_DIR (por defecto
# `data/archive`, relativa a la raíz del repo). No borra ni modifica `raw`.

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

import psycopg  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402
from psycopg import sql  # noqa: E402

from nexora.governance import archive  # noqa: E402

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


class RestoreError(RuntimeError):
    """The restored partition does not reconcile with its manifest."""


@dataclass(frozen=True)
class TableResult:
    """Counts of one restored table: manifest, Parquet and restored rows."""

    table: str
    manifest_rows: int
    parquet_rows: int
    restored_rows: int

    @property
    def matches(self) -> bool:
        return self.manifest_rows == self.parquet_rows == self.restored_rows


def column_type(data_type: str) -> str:
    """Type used to create a restored column (``jsonb`` loads as text first)."""
    if data_type in archive.JSON_TYPES or data_type not in archive.RESTORABLE_TYPES:
        return "text"
    return data_type


def create_table_query(schema: str, table: str, columns: Sequence[dict[str, str]]) -> sql.Composed:
    """``create table`` of a restored table with the manifest columns."""
    definitions = [
        sql.SQL("{name} {type}").format(
            name=sql.Identifier(column["name"]),
            type=sql.SQL(column_type(column["data_type"])),
        )
        for column in columns
    ]
    return sql.SQL("create table {table} ({definitions})").format(
        table=sql.Identifier(schema, table), definitions=sql.SQL(", ").join(definitions)
    )


def copy_query(schema: str, table: str, columns: Sequence[dict[str, str]]) -> sql.Composed:
    """``copy ... from stdin`` with the manifest column order."""
    return sql.SQL("copy {table} ({names}) from stdin").format(
        table=sql.Identifier(schema, table),
        names=sql.SQL(", ").join(sql.Identifier(column["name"]) for column in columns),
    )


def json_cast_queries(
    schema: str, table: str, columns: Sequence[dict[str, str]]
) -> list[sql.Composed]:
    """``alter column ... type jsonb using col::jsonb`` for each JSON column."""
    return [
        sql.SQL("alter table {table} alter column {col} type {type} using {col}::{type}").format(
            table=sql.Identifier(schema, table),
            col=sql.Identifier(column["name"]),
            type=sql.SQL(column["data_type"]),
        )
        for column in columns
        if column["data_type"] in archive.JSON_TYPES
    ]


def ensure_schema(conn: Any, schema: str) -> None:
    """Create the target schema if it does not exist."""
    with conn.cursor() as cur:
        cur.execute("select 1 from pg_namespace where nspname = %s", (schema,))
        if cur.fetchone() is None:
            cur.execute(sql.SQL("create schema {}").format(sql.Identifier(schema)))


def table_exists(conn: Any, schema: str, table: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "select 1 from information_schema.tables where table_schema = %s and table_name = %s",
            (schema, table),
        )
        return cur.fetchone() is not None


def load_rows(conn: Any, schema: str, entry: dict[str, Any], path: Path) -> int:
    """COPY the rows of one Parquet file into the restored table."""
    columns = entry["columns"]
    names = [column["name"] for column in columns]
    parquet = pq.ParquetFile(path)
    loaded = 0
    with conn.cursor() as cur, cur.copy(copy_query(schema, entry["table"], columns)) as copy:
        for batch in parquet.iter_batches(columns=names):
            values = [batch.column(name).to_pylist() for name in names]
            for row in zip(*values, strict=True):
                copy.write_row(row)
                loaded += 1
    return loaded


def restore_table(
    conn: Any, schema: str, entry: dict[str, Any], directory: Path, replace: bool
) -> TableResult:
    """Recreate and load one table, then count its rows."""
    table = archive.validate_identifier(entry["table"], "tabla")
    columns = entry["columns"]
    for column in columns:
        archive.validate_identifier(column["name"], "columna")
    path = directory / entry["file"]
    if table_exists(conn, schema, table):
        if not replace:
            raise RestoreError(f"{schema}.{table} ya existe; use --replace para recrearla")
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("drop table {}").format(sql.Identifier(schema, table)),
            )
    with conn.cursor() as cur:
        cur.execute(create_table_query(schema, table, columns))
    load_rows(conn, schema, entry, path)
    with conn.cursor() as cur:
        for query in json_cast_queries(schema, table, columns):
            cur.execute(query)
        cur.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(schema, table)))
        restored = int(cur.fetchone()[0])
    return TableResult(
        table=table,
        manifest_rows=int(entry["row_count"]),
        parquet_rows=archive.parquet_row_count(path),
        restored_rows=restored,
    )


def restore_partition(
    conn: Any,
    manifest: dict[str, Any],
    directory: Path,
    target_schema: str,
    replace: bool = False,
) -> list[TableResult]:
    """Restore every table of a verified manifest into ``target_schema``.

    Runs in one transaction; raises :class:`RestoreError` (and rolls back) if a
    restored count differs from the manifest.
    """
    schema = archive.validate_target_schema(target_schema)
    results: list[TableResult] = []
    with conn.transaction():
        ensure_schema(conn, schema)
        for entry in manifest["tables"]:
            results.append(restore_table(conn, schema, entry, directory, replace))
        mismatched = [result for result in results if not result.matches]
        if mismatched:
            raise RestoreError(
                "conteos distintos: "
                + "; ".join(
                    f"{r.table} manifiesto={r.manifest_rows} parquet={r.parquet_rows} "
                    f"restauradas={r.restored_rows}"
                    for r in mismatched
                )
            )
    return results


def resolve_archive_dir(value: str | None, settings: Any) -> Path:
    """``--archive-dir`` or the configured one, relative to the repo root."""
    path = Path(value) if value else Path(settings.archive_dir)
    return path if path.is_absolute() else REPO_ROOT / path


def load_settings() -> Any:
    """Settings with ``.env`` of the repo root, as ``scripts/seed_db.sh``."""
    from nexora.common.config import Settings

    return Settings(_env_file=REPO_ROOT / ".env")


def connect(settings: Any) -> Any:
    return psycopg.connect(settings.etl_conninfo())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/restore_from_archive.py",
        description=(
            "Restaura una partición archivada de raw en un esquema de prueba tras "
            "verificar SHA-256 y conteos contra manifest.json."
        ),
    )
    parser.add_argument(
        "--partition", required=True, help="Partición a restaurar, formato YYYY-MM."
    )
    parser.add_argument(
        "--target-schema",
        required=True,
        help="Esquema de destino; se rechazan raw, stg, core, marts, meta, quarantine y tms.",
    )
    parser.add_argument(
        "--archive-dir",
        default=None,
        help="Carpeta del archivo (por defecto NEXORA_ARCHIVE_DIR o data/archive).",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Recrea las tablas que ya existan en el esquema de destino.",
    )
    return parser


def main(argv: Sequence[str] | None = None, conn_factory: Any = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        archive.parse_partition(args.partition)
        schema = archive.validate_target_schema(args.target_schema)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    settings = load_settings()
    archive_dir = resolve_archive_dir(args.archive_dir, settings)
    directory = archive.partition_dir(archive_dir, args.partition)
    try:
        manifest = archive.verify_partition(archive_dir, args.partition)
    except archive.ArchiveIntegrityError as exc:
        print(f"error: partición {exc.partition} alterada en {directory}", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return EXIT_FAILED
    except archive.ArchiveError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(
        f"verificada: {args.partition} en {directory} "
        f"({manifest['table_count']} tablas, {manifest['row_count']} filas, sha256 correcto)"
    )

    factory = conn_factory or connect
    try:
        with factory(settings) as conn:
            results = restore_partition(conn, manifest, directory, schema, args.replace)
    except RestoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except psycopg.Error as exc:
        print(f"error de PostgreSQL: {str(exc).strip()}", file=sys.stderr)
        return EXIT_FAILED

    for result in results:
        print(
            f"restaurada: {schema}.{result.table} antes={result.manifest_rows} "
            f"después={result.restored_rows}"
        )
    total_before = sum(result.manifest_rows for result in results)
    total_after = sum(result.restored_rows for result in results)
    print(
        f"conteos iguales: {len(results)} tablas, antes={total_before} después={total_after} "
        f"en {schema}"
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
