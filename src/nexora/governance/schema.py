"""Idempotent DDL of the six derived governance tables of ``meta``.

The tables ``catalog_tables``, ``catalog_columns``, ``lineage``,
``business_lineage``, ``dq_results`` and ``dq_alerts`` are derived: the
governance DAG creates them with ``create table if not exists`` and rewrites
their content. ``dq_rules`` and ``access_matrix`` are dbt seeds and are not
created here.

Besides the DDL, this module builds the ``delete``, ``insert`` and upsert
statements of those tables and offers two helpers that run them in a single
transaction: :func:`replace_rows` (full replacement, used by the catalog and the
lineage) and :func:`upsert_rows` (insert or update by primary key, used by the
results and the alerts). Identifiers come only from the table definitions of
this module, never from user input.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import sql

META_SCHEMA: str = "meta"


@dataclass(frozen=True)
class MetaTable:
    """A derived table of ``meta``: its columns, primary key and DDL template.

    ``ddl`` contains the placeholder ``{table}``, replaced by the qualified
    identifier of the table.
    """

    name: str
    columns: tuple[str, ...]
    primary_key: tuple[str, ...]
    ddl: str


CATALOG_TABLES = MetaTable(
    name="catalog_tables",
    columns=(
        "table_schema",
        "table_name",
        "layer",
        "domain",
        "grain",
        "description",
        "owner_role",
        "steward_role",
        "classification",
        "retention",
        "freshness_slo_minutes",
    ),
    primary_key=("table_schema", "table_name"),
    ddl=(
        "create table if not exists {table} (\n"
        "    table_schema text not null,\n"
        "    table_name text not null,\n"
        "    layer text not null,\n"
        "    domain text not null,\n"
        "    grain text not null,\n"
        "    description text,\n"
        "    owner_role text not null,\n"
        "    steward_role text not null,\n"
        "    classification text not null,\n"
        "    retention text not null,\n"
        "    freshness_slo_minutes integer,\n"
        "    primary key (table_schema, table_name)\n"
        ")"
    ),
)

CATALOG_COLUMNS = MetaTable(
    name="catalog_columns",
    columns=(
        "table_schema",
        "table_name",
        "column_name",
        "ordinal_position",
        "data_type",
        "layer",
        "domain",
        "is_gold",
        "description",
        "classification",
        "is_pii",
        "owner_role",
        "steward_role",
        "retention",
        "freshness_slo_minutes",
    ),
    primary_key=("table_schema", "table_name", "column_name"),
    ddl=(
        "create table if not exists {table} (\n"
        "    table_schema text not null,\n"
        "    table_name text not null,\n"
        "    column_name text not null,\n"
        "    ordinal_position integer not null,\n"
        "    data_type text not null,\n"
        "    layer text not null,\n"
        "    domain text not null,\n"
        "    is_gold boolean not null,\n"
        "    description text,\n"
        "    classification text not null,\n"
        "    is_pii boolean not null,\n"
        "    owner_role text not null,\n"
        "    steward_role text not null,\n"
        "    retention text not null,\n"
        "    freshness_slo_minutes integer,\n"
        "    primary key (table_schema, table_name, column_name)\n"
        ")"
    ),
)

LINEAGE = MetaTable(
    name="lineage",
    columns=(
        "lineage_id",
        "edge_type",
        "model_name",
        "source_schema",
        "source_table",
        "source_column",
        "destination_schema",
        "destination_table",
        "destination_column",
        "kpi_id",
    ),
    primary_key=("lineage_id",),
    ddl=(
        "create table if not exists {table} (\n"
        "    lineage_id text not null,\n"
        "    edge_type text not null check (edge_type in ('model', 'column')),\n"
        "    model_name text,\n"
        "    source_schema text,\n"
        "    source_table text,\n"
        "    source_column text,\n"
        "    destination_schema text,\n"
        "    destination_table text,\n"
        "    destination_column text,\n"
        "    kpi_id text,\n"
        "    primary key (lineage_id)\n"
        ")"
    ),
)

BUSINESS_LINEAGE = MetaTable(
    name="business_lineage",
    columns=(
        "kpi_id",
        "kpi_name",
        "kpi_owner",
        "model_name",
        "destination_schema",
        "destination_table",
        "source_tables",
    ),
    primary_key=("kpi_id",),
    ddl=(
        "create table if not exists {table} (\n"
        "    kpi_id text not null,\n"
        "    kpi_name text not null,\n"
        "    kpi_owner text,\n"
        "    model_name text,\n"
        "    destination_schema text,\n"
        "    destination_table text,\n"
        "    source_tables text[] not null,\n"
        "    primary key (kpi_id)\n"
        ")"
    ),
)

DQ_RESULTS = MetaTable(
    name="dq_results",
    columns=(
        "run_id",
        "rule_id",
        "dataset_name",
        "component",
        "value",
        "rows_evaluated",
        "measured_on",
        "artifact",
        "created_at",
    ),
    primary_key=("run_id", "rule_id", "dataset_name"),
    ddl=(
        "create table if not exists {table} (\n"
        "    run_id text not null,\n"
        "    rule_id text not null,\n"
        "    dataset_name text not null,\n"
        "    component text,\n"
        "    value numeric,\n"
        "    rows_evaluated bigint not null,\n"
        "    measured_on date not null,\n"
        "    artifact text not null,\n"
        "    created_at timestamptz not null default now(),\n"
        "    primary key (run_id, rule_id, dataset_name)\n"
        ")"
    ),
)

DQ_ALERTS = MetaTable(
    name="dq_alerts",
    columns=(
        "alert_id",
        "run_id",
        "rule_id",
        "dataset_name",
        "observed_value",
        "threshold",
        "severity",
        "action",
        "message",
        "created_at",
        "notified_at",
    ),
    primary_key=("alert_id",),
    ddl=(
        "create table if not exists {table} (\n"
        "    alert_id text not null,\n"
        "    run_id text not null,\n"
        "    rule_id text not null,\n"
        "    dataset_name text not null,\n"
        "    observed_value numeric,\n"
        "    threshold text,\n"
        "    severity text,\n"
        "    action text,\n"
        "    message text,\n"
        "    created_at timestamptz not null default now(),\n"
        "    notified_at timestamptz,\n"
        "    primary key (alert_id)\n"
        ")"
    ),
)

DERIVED_TABLES: tuple[MetaTable, ...] = (
    CATALOG_TABLES,
    CATALOG_COLUMNS,
    LINEAGE,
    BUSINESS_LINEAGE,
    DQ_RESULTS,
    DQ_ALERTS,
)

TABLES: dict[str, MetaTable] = {table.name: table for table in DERIVED_TABLES}


def table_identifier(table: MetaTable, schema: str = META_SCHEMA) -> sql.Identifier:
    """Return the qualified identifier ``schema.table``."""
    return sql.Identifier(schema, table.name)


def create_statement(table: MetaTable, schema: str = META_SCHEMA) -> sql.Composed:
    """Return the idempotent ``create table if not exists`` of ``table``."""
    return sql.SQL(table.ddl).format(table=table_identifier(table, schema))


def create_statements(schema: str = META_SCHEMA) -> list[sql.Composed]:
    """Return the DDL of the six derived tables, in creation order."""
    return [create_statement(table, schema) for table in DERIVED_TABLES]


def _check_columns(table: MetaTable, columns: Sequence[str]) -> tuple[str, ...]:
    if not columns:
        raise ValueError(f"{table.name}: no hay columnas que escribir")
    unknown = [column for column in columns if column not in table.columns]
    if unknown:
        raise ValueError(f"{table.name}: columnas desconocidas {unknown}")
    if len(set(columns)) != len(columns):
        raise ValueError(f"{table.name}: columnas repetidas {list(columns)}")
    return tuple(columns)


def delete_statement(table: MetaTable, schema: str = META_SCHEMA) -> sql.Composed:
    """Return the ``delete`` of every row of ``table`` (full replacement)."""
    return sql.SQL("delete from {table}").format(table=table_identifier(table, schema))


def insert_statement(
    table: MetaTable, columns: Sequence[str], schema: str = META_SCHEMA
) -> sql.Composed:
    """Return the ``insert`` of one row with ``columns`` (positional parameters)."""
    names = _check_columns(table, columns)
    return sql.SQL("insert into {table} ({columns}) values ({values})").format(
        table=table_identifier(table, schema),
        columns=sql.SQL(", ").join(sql.Identifier(name) for name in names),
        values=sql.SQL(", ").join(sql.Placeholder() for _ in names),
    )


def upsert_statement(
    table: MetaTable, columns: Sequence[str], schema: str = META_SCHEMA
) -> sql.Composed:
    """Return the insert-or-update by primary key of one row with ``columns``.

    The primary key columns must be among ``columns``; the remaining ones are
    updated with ``excluded``. Without remaining columns the conflict does
    nothing.
    """
    names = _check_columns(table, columns)
    missing = [column for column in table.primary_key if column not in names]
    if missing:
        raise ValueError(f"{table.name}: faltan columnas de la clave {missing}")
    updates = [name for name in names if name not in table.primary_key]
    if updates:
        action = sql.SQL("do update set {assignments}").format(
            assignments=sql.SQL(", ").join(
                sql.SQL("{column} = excluded.{column}").format(column=sql.Identifier(name))
                for name in updates
            )
        )
    else:
        action = sql.SQL("do nothing")
    return sql.SQL("{insert} on conflict ({key}) {action}").format(
        insert=insert_statement(table, names, schema),
        key=sql.SQL(", ").join(sql.Identifier(name) for name in table.primary_key),
        action=action,
    )


def row_columns(table: MetaTable, rows: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Return the columns of ``rows`` in table order; every row must have the same keys."""
    if not rows:
        raise ValueError(f"{table.name}: no hay filas")
    keys = set(rows[0])
    for row in rows[1:]:
        if set(row) != keys:
            raise ValueError(f"{table.name}: las filas no tienen las mismas columnas")
    unknown = sorted(keys - set(table.columns))
    if unknown:
        raise ValueError(f"{table.name}: columnas desconocidas {unknown}")
    return tuple(column for column in table.columns if column in keys)


def row_values(columns: Sequence[str], rows: Sequence[Mapping[str, Any]]) -> list[tuple[Any, ...]]:
    """Return the parameters of ``rows`` ordered as ``columns``."""
    return [tuple(row[column] for column in columns) for row in rows]


def ensure_tables(conn: Any, schema: str = META_SCHEMA) -> None:
    """Create the six derived tables if they do not exist, in one transaction."""
    with conn.transaction(), conn.cursor() as cur:
        for statement in create_statements(schema):
            cur.execute(statement)


def replace_rows(
    conn: Any,
    table: MetaTable,
    rows: Sequence[Mapping[str, Any]],
    schema: str = META_SCHEMA,
) -> int:
    """Replace the whole content of ``table`` with ``rows`` in one transaction.

    Inside an outer transaction it becomes a savepoint, so several tables can be
    replaced atomically. Returns the number of rows written.
    """
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(delete_statement(table, schema))
        if rows:
            columns = row_columns(table, rows)
            cur.executemany(insert_statement(table, columns, schema), row_values(columns, rows))
    return len(rows)


def upsert_rows(
    conn: Any,
    table: MetaTable,
    rows: Sequence[Mapping[str, Any]],
    schema: str = META_SCHEMA,
) -> int:
    """Insert or update ``rows`` by primary key in one transaction; returns their number."""
    if not rows:
        return 0
    columns = row_columns(table, rows)
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(upsert_statement(table, columns, schema), row_values(columns, rows))
    return len(rows)
