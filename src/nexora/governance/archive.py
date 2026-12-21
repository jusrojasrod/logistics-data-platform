"""Archive of cold ``raw`` partitions to Parquet, with a verified manifest.

A partition is one calendar month (``YYYY-MM``, UTC) of ``ingested_at``, the
load timestamp that every table of ``raw`` carries. The hot window is 6 months
in PostgreSQL (``docs/05_governance_policy.md`` §5): a partition is cold when
all its rows are older than 6 months with respect to the reference date
(:func:`select_cold_partitions`).

For each partition the archive writes, under
``<archive_dir>/<YYYY-MM>/``:

* one ``<table>.parquet`` per table of ``raw`` (``jsonb`` exported as text);
* ``manifest.json`` with, per table, the row count, the SHA-256 of the Parquet
  file and the PostgreSQL columns and types, used by the restore.

The row count is checked before and after the export: rows counted in the
source, rows written and rows read back from the Parquet metadata must match,
inside one ``repeatable read`` transaction. The archive only reads ``raw``: it
never removes or changes rows (``raw`` is append-only). :func:`verify_partition` checks
the SHA-256 and the counts of an archived partition and is the first step of
``scripts/restore_from_archive.py``.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from psycopg import sql

RAW_SCHEMA: str = "raw"
PARTITION_COLUMN: str = "ingested_at"
HOT_WINDOW_MONTHS: int = 6
MANIFEST_NAME: str = "manifest.json"
PARQUET_SUFFIX: str = ".parquet"
MANIFEST_VERSION: int = 1

# Schemas that a restore can never write to, so it never overwrites live data.
PROTECTED_SCHEMAS: frozenset[str] = frozenset(
    {"raw", "stg", "core", "marts", "meta", "quarantine", "tms"}
)

PARTITION_PATTERN = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
IDENTIFIER_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

# PostgreSQL types exported to their Arrow equivalent. ``jsonb``/``json`` are
# selected as text and restored with a cast; any type outside this map is also
# exported as text and restored as text.
ARROW_TYPES: dict[str, pa.DataType] = {
    "text": pa.string(),
    "character varying": pa.string(),
    "smallint": pa.int16(),
    "integer": pa.int32(),
    "bigint": pa.int64(),
    "boolean": pa.bool_(),
    "date": pa.date32(),
    "double precision": pa.float64(),
    "real": pa.float32(),
    "timestamp with time zone": pa.timestamp("us", tz="UTC"),
    "timestamp without time zone": pa.timestamp("us"),
}
NUMERIC_TYPE: str = "numeric"
JSON_TYPES: frozenset[str] = frozenset({"jsonb", "json"})
EMPTY_NUMERIC_ARROW: pa.DataType = pa.decimal128(38, 0)

# Types that the restore recreates as they are; anything else becomes text.
RESTORABLE_TYPES: frozenset[str] = frozenset(ARROW_TYPES) | {NUMERIC_TYPE} | JSON_TYPES

RAW_TABLES_QUERY = """
select c.table_name
from information_schema.columns c
join information_schema.tables t
  on t.table_schema = c.table_schema and t.table_name = c.table_name
where c.table_schema = %s
  and c.column_name = %s
  and t.table_type = 'BASE TABLE'
order by c.table_name
"""

COLUMNS_QUERY = """
select column_name, data_type
from information_schema.columns
where table_schema = %s and table_name = %s
order by ordinal_position
"""


class ArchiveError(RuntimeError):
    """The export of a partition does not reconcile (counts or files)."""


class ArchiveIntegrityError(ArchiveError):
    """An archived partition fails its SHA-256 or row-count verification."""

    def __init__(self, partition: str, problems: Sequence[str]) -> None:
        self.partition = partition
        self.problems = list(problems)
        super().__init__(f"partición {partition} alterada: " + "; ".join(self.problems))


@dataclass(frozen=True)
class Column:
    """A column of a ``raw`` table: name and ``information_schema`` data type."""

    name: str
    data_type: str


# --------------------------------------------------------------------------
# Partitions
# --------------------------------------------------------------------------


def parse_partition(partition: str) -> date:
    """Return the first day of the month ``YYYY-MM``; reject any other text."""
    match = PARTITION_PATTERN.match(partition or "")
    if match is None:
        raise ValueError(f"partición no válida: {partition!r} (formato YYYY-MM)")
    return date(int(match.group(1)), int(match.group(2)), 1)


def add_months(day: date, months: int) -> date:
    """Shift ``day`` by ``months`` calendar months, clamping the day of month."""
    year, month_index = divmod(day.year * 12 + (day.month - 1) + months, 12)
    month = month_index + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def partition_bounds(partition: str) -> tuple[datetime, datetime]:
    """Half-open UTC range ``[start, end)`` of ``ingested_at`` for a partition."""
    start = parse_partition(partition)
    end = add_months(start, 1)
    return (
        datetime(start.year, start.month, 1, tzinfo=UTC),
        datetime(end.year, end.month, 1, tzinfo=UTC),
    )


def is_cold(partition: str, reference: date, hot_months: int = HOT_WINDOW_MONTHS) -> bool:
    """True when every row of the partition is older than ``hot_months``.

    The partition ends at the first day of the next month; it is cold when that
    end is not after ``reference - hot_months``.
    """
    end = add_months(parse_partition(partition), 1)
    return end <= add_months(reference, -hot_months)


def select_cold_partitions(
    available: Iterable[str],
    reference: date,
    hot_months: int = HOT_WINDOW_MONTHS,
    archived: Iterable[str] = (),
) -> list[str]:
    """Cold partitions of ``available`` not yet archived, in ascending order."""
    done = set(archived)
    return sorted(
        {p for p in available if p not in done and is_cold(p, reference, hot_months)},
        key=parse_partition,
    )


def archived_partitions(archive_dir: str | Path) -> list[str]:
    """Partitions with a ``manifest.json`` under ``archive_dir``."""
    root = Path(archive_dir)
    if not root.is_dir():
        return []
    return sorted(
        child.name
        for child in root.iterdir()
        if child.is_dir()
        and PARTITION_PATTERN.match(child.name)
        and (child / MANIFEST_NAME).is_file()
    )


# --------------------------------------------------------------------------
# Identifiers
# --------------------------------------------------------------------------


def validate_identifier(name: str, what: str = "identificador") -> str:
    """Accept only lowercase PostgreSQL identifiers without quoting."""
    if not IDENTIFIER_PATTERN.match(name or ""):
        raise ValueError(f"{what} no válido: {name!r}")
    return name


def validate_target_schema(schema: str) -> str:
    """Return ``schema`` if a restore may write to it; reject protected schemas."""
    validate_identifier(schema, "esquema de destino")
    if schema in PROTECTED_SCHEMAS:
        raise ValueError(
            f"esquema protegido como destino: {schema!r} "
            f"(protegidos: {', '.join(sorted(PROTECTED_SCHEMAS))})"
        )
    return schema


# --------------------------------------------------------------------------
# Arrow conversion
# --------------------------------------------------------------------------


def arrow_type(data_type: str) -> pa.DataType | None:
    """Arrow type of a PostgreSQL type; ``None`` for ``numeric`` (inferred)."""
    if data_type == NUMERIC_TYPE:
        return None
    return ARROW_TYPES.get(data_type, pa.string())


def exported_as_text(data_type: str) -> bool:
    """True for the types selected with ``::text`` (``jsonb`` and unknown ones)."""
    return data_type != NUMERIC_TYPE and data_type not in ARROW_TYPES


def _numeric_array(values: list[Any]) -> pa.Array:
    """Exact decimal array; text if the values exceed the decimal128 precision."""
    if all(value is None for value in values):
        return pa.array(values, type=EMPTY_NUMERIC_ARROW)
    try:
        return pa.array(values)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        return pa.array(
            [None if value is None else str(Decimal(value)) for value in values],
            type=pa.string(),
        )


def rows_to_arrow(columns: Sequence[Column], rows: Sequence[Sequence[Any]]) -> pa.Table:
    """Build an Arrow table from database rows, one array per column."""
    arrays: list[pa.Array] = []
    for index, column in enumerate(columns):
        values = [row[index] for row in rows]
        target = arrow_type(column.data_type)
        if target is None:
            arrays.append(_numeric_array(values))
        else:
            arrays.append(pa.array(values, type=target))
    return pa.Table.from_arrays(arrays, names=[column.name for column in columns])


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    """Hex SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parquet_row_count(path: str | Path) -> int:
    """Row count from the Parquet footer, without reading the data."""
    return pq.ParquetFile(path).metadata.num_rows


def write_parquet(table: pa.Table, path: str | Path) -> None:
    """Write ``table`` to ``path`` through a temporary file and an atomic rename."""
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, target)


def partition_dir(archive_dir: str | Path, partition: str) -> Path:
    """Directory of a partition: ``<archive_dir>/<YYYY-MM>``."""
    parse_partition(partition)
    return Path(archive_dir) / partition


def build_manifest(
    partition: str, tables: Sequence[Mapping[str, Any]], created_at: datetime
) -> dict[str, Any]:
    """Manifest of a partition: range, totals and one entry per table."""
    start, end = partition_bounds(partition)
    entries = sorted((dict(entry) for entry in tables), key=lambda entry: entry["table"])
    return {
        "manifest_version": MANIFEST_VERSION,
        "partition": partition,
        "source_schema": RAW_SCHEMA,
        "partition_column": PARTITION_COLUMN,
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "created_at": created_at.astimezone(UTC).isoformat(),
        "table_count": len(entries),
        "row_count": sum(int(entry["row_count"]) for entry in entries),
        "tables": entries,
    }


def write_manifest(directory: str | Path, manifest: Mapping[str, Any]) -> Path:
    """Write ``manifest.json`` atomically and return its path."""
    path = Path(directory) / MANIFEST_NAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_manifest(directory: str | Path) -> dict[str, Any]:
    """Read the ``manifest.json`` of a partition directory."""
    path = Path(directory) / MANIFEST_NAME
    if not path.is_file():
        raise ArchiveError(f"no existe el manifiesto {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def verify_partition(archive_dir: str | Path, partition: str) -> dict[str, Any]:
    """Check SHA-256 and row counts of an archived partition.

    Returns the manifest when every file exists, its SHA-256 matches the
    manifest and its Parquet row count equals the manifest count. Otherwise
    raises :class:`ArchiveIntegrityError` with every problem found.
    """
    directory = partition_dir(archive_dir, partition)
    manifest = load_manifest(directory)
    problems: list[str] = []
    if manifest.get("partition") != partition:
        problems.append(
            f"el manifiesto es de la partición {manifest.get('partition')!r}, no de {partition!r}"
        )
    tables = manifest.get("tables") or []
    if not tables:
        problems.append("el manifiesto no lista tablas")
    for entry in tables:
        table = entry.get("table", "?")
        path = directory / str(entry.get("file", ""))
        if not path.is_file():
            problems.append(f"{table}: falta el archivo {path.name}")
            continue
        digest = sha256_file(path)
        if digest != entry.get("sha256"):
            problems.append(
                f"{table}: sha256 {digest} distinto del manifiesto {entry.get('sha256')}"
            )
            continue
        rows = parquet_row_count(path)
        if rows != entry.get("row_count"):
            problems.append(
                f"{table}: {rows} filas en Parquet y {entry.get('row_count')} en el manifiesto"
            )
    if problems:
        raise ArchiveIntegrityError(partition, problems)
    return manifest


# --------------------------------------------------------------------------
# Database reads (raw is only read)
# --------------------------------------------------------------------------


def fetch_raw_tables(conn: Any, schema: str = RAW_SCHEMA) -> list[str]:
    """Base tables of ``raw`` that carry the partition column."""
    with conn.cursor() as cur:
        cur.execute(RAW_TABLES_QUERY, (schema, PARTITION_COLUMN))
        return [row[0] for row in cur.fetchall()]


def fetch_table_columns(conn: Any, table: str, schema: str = RAW_SCHEMA) -> list[Column]:
    """Columns of a ``raw`` table in ordinal order."""
    with conn.cursor() as cur:
        cur.execute(COLUMNS_QUERY, (schema, table))
        return [Column(row[0], row[1]) for row in cur.fetchall()]


def partitions_query(tables: Sequence[str], schema: str = RAW_SCHEMA) -> sql.Composed:
    """Distinct ``YYYY-MM`` (UTC) of ``ingested_at`` across ``tables``."""
    parts = [
        sql.SQL("select distinct to_char({col} at time zone 'UTC', 'YYYY-MM') from {table}").format(
            col=sql.Identifier(PARTITION_COLUMN), table=sql.Identifier(schema, table)
        )
        for table in tables
    ]
    return sql.SQL(" union ").join(parts)


def fetch_partitions(conn: Any, tables: Sequence[str], schema: str = RAW_SCHEMA) -> list[str]:
    """Partitions present in ``raw``, in ascending order."""
    if not tables:
        return []
    with conn.cursor() as cur:
        cur.execute(partitions_query(tables, schema))
        found = {row[0] for row in cur.fetchall() if row[0]}
    return sorted(found, key=parse_partition)


def count_query(table: str, schema: str = RAW_SCHEMA) -> sql.Composed:
    """Row count of one table within a partition range."""
    return sql.SQL("select count(*) from {table} where {col} >= %s and {col} < %s").format(
        table=sql.Identifier(schema, table), col=sql.Identifier(PARTITION_COLUMN)
    )


def select_query(columns: Sequence[Column], table: str, schema: str = RAW_SCHEMA) -> sql.Composed:
    """Rows of one table within a partition range; ``jsonb`` selected as text."""
    items = []
    for column in columns:
        ident = sql.Identifier(column.name)
        if exported_as_text(column.data_type):
            items.append(sql.SQL("{col}::text as {col}").format(col=ident))
        else:
            items.append(ident)
    return sql.SQL("select {items} from {table} where {col} >= %s and {col} < %s").format(
        items=sql.SQL(", ").join(items),
        table=sql.Identifier(schema, table),
        col=sql.Identifier(PARTITION_COLUMN),
    )


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------


def export_table(
    conn: Any,
    table: str,
    partition: str,
    directory: str | Path,
    schema: str = RAW_SCHEMA,
) -> dict[str, Any]:
    """Export one table of a partition to Parquet and return its manifest entry.

    Raises :class:`ArchiveError` if the rows counted in the source, the rows
    fetched and the rows of the written Parquet file differ.
    """
    validate_identifier(table, "tabla")
    start, end = partition_bounds(partition)
    columns = fetch_table_columns(conn, table, schema)
    if not columns:
        raise ArchiveError(f"{schema}.{table}: sin columnas en information_schema")
    with conn.cursor() as cur:
        cur.execute(count_query(table, schema), (start, end))
        source_rows = int(cur.fetchone()[0])
        cur.execute(select_query(columns, table, schema), (start, end))
        rows = cur.fetchall()
    path = Path(directory) / f"{table}{PARQUET_SUFFIX}"
    write_parquet(rows_to_arrow(columns, rows), path)
    written_rows = parquet_row_count(path)
    if not source_rows == len(rows) == written_rows:
        raise ArchiveError(
            f"{schema}.{table} {partition}: {source_rows} filas en origen, "
            f"{len(rows)} leídas y {written_rows} en Parquet"
        )
    return {
        "table": table,
        "file": path.name,
        "row_count": written_rows,
        "source_row_count": source_rows,
        "sha256": sha256_file(path),
        "columns": [{"name": c.name, "data_type": c.data_type} for c in columns],
    }


def archive_partition(
    conn: Any,
    partition: str,
    archive_dir: str | Path,
    tables: Sequence[str] | None = None,
    schema: str = RAW_SCHEMA,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Export every table of ``raw`` for one partition and write its manifest.

    All reads run in one ``repeatable read`` transaction so that counts and
    rows come from the same snapshot; ``conn`` must not have an open
    transaction (a fresh connection, as in the archive DAG). The manifest is written last and then
    verified with :func:`verify_partition`. Returns the manifest.
    """
    directory = partition_dir(archive_dir, partition)
    directory.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("set transaction isolation level repeatable read, read only")
        names = list(tables) if tables is not None else fetch_raw_tables(conn, schema)
        if not names:
            raise ArchiveError(f"no hay tablas en {schema} con {PARTITION_COLUMN}")
        for table in names:
            entries.append(export_table(conn, table, partition, directory, schema))
    manifest = build_manifest(partition, entries, now or datetime.now(UTC))
    write_manifest(directory, manifest)
    verify_partition(archive_dir, partition)
    return manifest


def archive_cold_partitions(
    conn: Any,
    archive_dir: str | Path,
    reference: date,
    hot_months: int = HOT_WINDOW_MONTHS,
    schema: str = RAW_SCHEMA,
) -> list[dict[str, Any]]:
    """Archive the cold partitions of ``raw`` that have no manifest yet."""
    tables = fetch_raw_tables(conn, schema)
    pending = select_cold_partitions(
        fetch_partitions(conn, tables, schema),
        reference,
        hot_months,
        archived_partitions(archive_dir),
    )
    return [archive_partition(conn, p, archive_dir, tables, schema) for p in pending]
