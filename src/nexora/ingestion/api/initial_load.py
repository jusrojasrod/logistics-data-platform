"""Primera carga de ``raw.api_items``: expone los recursos que aún no tienen filas.

Para cada recurso del contrato sin filas busca su última ejecución ``ok`` en
``meta.api_runs`` y la expone con :func:`nexora.ingestion.api.expose.expose_run`.
Un recurso que ya tiene filas no se toca, así que repetir la carga no cambia nada.

En una base vacía no existe ninguna de las dos tablas. Sin ``raw.api_items`` faltan
todos los recursos; sin ``meta.api_runs``, que crea la primera ingesta de APIs,
ninguno tiene ejecución ``ok``. Si falta la ejecución de algún recurso, falla antes
de insertar nada. Todo ocurre en una sola transacción.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import psycopg
from psycopg import sql

from nexora.common.api_contracts import DATASET_CONTRACTS
from nexora.common.config import Settings, settings
from nexora.ingestion.api.expose import (
    DocumentSource,
    ExposeError,
    ExposeResult,
    PostgresItemStore,
    ResourceNames,
    expose_run,
    items_identifier,
    mongo_sources,
)
from nexora.ingestion.api.registry import META_SCHEMA, STATUS_OK, runs_identifier

DATASETS: tuple[str, ...] = tuple(DATASET_CONTRACTS)


class InitialLoadError(ExposeError):
    """La primera carga no puede completarse con lo ingerido hasta ahora."""


def _table_exists(connection: Any, table: sql.Identifier) -> bool:
    row = connection.execute("select to_regclass(%s)", (table.as_string(None),)).fetchone()
    return row[0] is not None


def missing_datasets(connection: Any, names: ResourceNames) -> tuple[str, ...]:
    """Recursos del contrato sin filas en la tabla de exposición."""
    table = items_identifier(names)
    if not _table_exists(connection, table):
        return DATASETS
    statement = sql.SQL("select exists (select 1 from {table} where dataset_name = %s)").format(
        table=table
    )
    return tuple(
        dataset
        for dataset in DATASETS
        if not connection.execute(statement, (dataset,)).fetchone()[0]
    )


def latest_ok_runs(
    connection: Any, datasets: Sequence[str], meta_schema: str = META_SCHEMA
) -> dict[str, str]:
    """``run_id`` de la última ejecución ``ok`` de cada recurso que tenga alguna."""
    table = runs_identifier(meta_schema)
    if not _table_exists(connection, table):
        return {}
    statement = sql.SQL(
        "select run_id from {table} where dataset_name = %s and status = %s "
        "order by finished_at desc, run_id desc limit 1"
    ).format(table=table)
    runs: dict[str, str] = {}
    for dataset in datasets:
        row = connection.execute(statement, (dataset, STATUS_OK)).fetchone()
        if row is not None:
            runs[dataset] = row[0]
    return runs


def load_missing(
    connection: Any,
    payloads: DocumentSource,
    drift_rows: DocumentSource,
    *,
    names: ResourceNames | None = None,
    meta_schema: str = META_SCHEMA,
) -> dict[str, ExposeResult]:
    """Expone la última ejecución ``ok`` de cada recurso que falte y devuelve sus conteos."""
    selected = names or ResourceNames()
    missing = missing_datasets(connection, selected)
    runs = latest_ok_runs(connection, missing, meta_schema)
    without_run = sorted(set(missing) - set(runs))
    if without_run:
        raise InitialLoadError(f"sin ejecución ok: {', '.join(without_run)}")
    target = PostgresItemStore(connection, selected)
    results: dict[str, ExposeResult] = {}
    for dataset, run_id in runs.items():
        result = expose_run(payloads, drift_rows, target, run_id)
        if result.elements == 0:
            raise InitialLoadError(f"{dataset}: la ejecución {run_id} no tiene elementos")
        results[dataset] = result
    return results


def run_initial_load(config: Settings | None = None) -> dict[str, ExposeResult]:
    """Abre las conexiones del entorno y expone lo que falte en una transacción."""
    conf = config if config is not None else settings
    names = ResourceNames.from_env()
    with (
        psycopg.connect(conf.etl_conninfo()) as connection,
        mongo_sources(names, conf) as (payloads, drift_rows),
    ):
        return load_missing(connection, payloads, drift_rows, names=names)
