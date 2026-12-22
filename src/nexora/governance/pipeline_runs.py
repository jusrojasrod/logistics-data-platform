"""Record of DAG runs in ``meta.pipeline_runs``: one row per DAG run.

The DAG-level callbacks :func:`record_dag_success` and :func:`record_dag_failure`
create the table if it does not exist and insert or update the row of the run by
``(dag_id, run_id)`` in a single transaction, with the ``etl_writer`` connection.
They never raise: any error is logged and swallowed, so recording a run can never
change the outcome of the DAG.

At module level only the standard library is imported. ``nexora.governance.schema``,
``nexora.common.config`` and ``psycopg`` are imported inside the functions, so
importing the callbacks while a DAG file is parsed does not load ``psycopg``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nexora.governance.schema import MetaTable

LOGGER = logging.getLogger(__name__)

LOG_TAG: str = "PIPELINE_RUN_CALLBACK"
CONNECT_TIMEOUT_SECONDS: int = 5
STATES: frozenset[str] = frozenset({"success", "failed"})

PIPELINE_RUNS_DDL: str = (
    "create table if not exists {table} (\n"
    "    dag_id text not null,\n"
    "    run_id text not null,\n"
    "    run_type text,\n"
    "    state text not null check (state in ('success', 'failed')),\n"
    "    start_ts timestamptz,\n"
    "    end_ts timestamptz,\n"
    "    recorded_ts timestamptz not null default now(),\n"
    "    primary key (dag_id, run_id)\n"
    ")"
)

ROW_COLUMNS: tuple[str, ...] = (
    "dag_id",
    "run_id",
    "run_type",
    "state",
    "start_ts",
    "end_ts",
    "recorded_ts",
)


@cache
def pipeline_runs_table() -> MetaTable:
    """Return the definition of ``meta.pipeline_runs`` (built once, on first use)."""
    from nexora.governance.schema import MetaTable

    return MetaTable(
        name="pipeline_runs",
        columns=ROW_COLUMNS,
        primary_key=("dag_id", "run_id"),
        ddl=PIPELINE_RUNS_DDL,
    )


def ensure_table(conn: Any) -> None:
    """Create ``meta.pipeline_runs`` if it does not exist, in one transaction."""
    from nexora.governance.schema import create_statement

    with conn.transaction(), conn.cursor() as cur:
        cur.execute(create_statement(pipeline_runs_table()))


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(getattr(value, "value", value))


def build_row(
    context: Mapping[str, Any], state: str, now: datetime | None = None
) -> dict[str, Any]:
    """Build the row of the run described by an Airflow callback ``context``.

    ``dag_id``, ``run_id``, ``run_type``, ``start_date`` and ``end_date`` come from
    ``context["dag_run"]``; without ``dag_run`` the identifiers fall back to
    ``context["dag"]`` and ``context["run_id"]``. A missing ``end_date`` becomes
    ``now`` (UTC), which is also the ``recorded_ts``.
    """
    if state not in STATES:
        raise ValueError(f"estado no válido: {state!r}")
    moment = now if now is not None else datetime.now(UTC)
    dag_run = context.get("dag_run")
    dag = context.get("dag")
    dag_id = getattr(dag_run, "dag_id", None) or getattr(dag, "dag_id", None)
    run_id = getattr(dag_run, "run_id", None) or context.get("run_id")
    if not dag_id or not run_id:
        raise ValueError("el contexto no trae dag_id ni run_id")
    end_ts = getattr(dag_run, "end_date", None)
    return {
        "dag_id": str(dag_id),
        "run_id": str(run_id),
        "run_type": _text(getattr(dag_run, "run_type", None)),
        "state": state,
        "start_ts": getattr(dag_run, "start_date", None),
        "end_ts": end_ts if end_ts is not None else moment,
        "recorded_ts": moment,
    }


def write_row(conn: Any, row: Mapping[str, Any]) -> None:
    """Create the table if needed and upsert ``row`` by ``(dag_id, run_id)``, atomically."""
    from nexora.governance.schema import create_statement, upsert_statement

    table = pipeline_runs_table()
    columns = tuple(column for column in table.columns if column in row)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(create_statement(table))
        cur.execute(upsert_statement(table, columns), tuple(row[c] for c in columns))


def _connect(conninfo: str | None) -> Any:
    import psycopg

    if conninfo is None:
        from nexora.common.config import settings

        conninfo = settings.etl_conninfo()
    return psycopg.connect(conninfo, connect_timeout=CONNECT_TIMEOUT_SECONDS)


def record_dag_run(
    context: Mapping[str, Any],
    state: str,
    conninfo: str | None = None,
    connect: Callable[[str | None], Any] | None = None,
) -> bool:
    """Record the run of ``context`` with ``state``; return whether it was written.

    Every exception is logged with the ``PIPELINE_RUN_CALLBACK`` tag and swallowed.
    """
    dag_id: Any = "?"
    run_id: Any = "?"
    try:
        row = build_row(context, state)
        dag_id, run_id = row["dag_id"], row["run_id"]
        with (connect or _connect)(conninfo) as conn:
            write_row(conn, row)
    except Exception:
        LOGGER.exception("%s %s %s %s: no se pudo registrar", LOG_TAG, dag_id, run_id, state)
        return False
    LOGGER.info("%s %s %s %s", LOG_TAG, dag_id, run_id, state)
    return True


def record_dag_success(context: Mapping[str, Any]) -> None:
    """DAG ``on_success_callback``: record the run as ``success``; never raises."""
    record_dag_run(context, "success")


def record_dag_failure(context: Mapping[str, Any]) -> None:
    """DAG ``on_failure_callback``: record the run as ``failed``; never raises."""
    record_dag_run(context, "failed")
