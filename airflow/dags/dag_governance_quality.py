"""Gobierno diario: catálogo, linaje y calidad de las capas publicadas en meta.

Cada tarea delega en ``nexora.governance`` con la conexión de ``etl_writer``
(``NEXORA_PG_DSN``), la misma de los DAGs de ingesta. Catálogo y linaje se
reemplazan en cada ejecución desde el manifiesto de dbt (``NEXORA_DBT_MANIFEST``),
``information_schema`` y el catálogo de KPIs (``NEXORA_DOCS_DIR``). La calidad
evalúa las 17 reglas de ``meta.dq_rules``, persiste resultados, scorecard y
alertas con el ``run_id`` de la ejecución y falla solo con reglas
``blocks_pipeline``; en ese caso el callback de fallo marca ``notified_at`` en
las alertas de la ejecución y registra ``DQ_ALERT_CALLBACK <run_id>``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from airflow.sdk import dag, task

from nexora.governance.pipeline_runs import record_dag_failure, record_dag_success

LOGGER = logging.getLogger(__name__)

MARK_NOTIFIED_QUERY: str = (
    "update meta.dq_alerts set notified_at = now() where run_id = %s and notified_at is null"
)


def notify_dq_alerts(context: dict[str, Any]) -> None:
    """Callback de fallo: registra la ejecución y marca sus alertas como notificadas."""
    import psycopg

    from nexora.common.config import settings

    run_id = context["run_id"]
    LOGGER.error("DQ_ALERT_CALLBACK %s", run_id)
    try:
        with psycopg.connect(settings.etl_conninfo()) as conn, conn.cursor() as cur:
            cur.execute(MARK_NOTIFIED_QUERY, (run_id,))
            notified = cur.rowcount
    except psycopg.Error as error:
        LOGGER.error("DQ_ALERT_CALLBACK %s: no se marcaron alertas (%s)", run_id, error)
        return
    LOGGER.error("DQ_ALERT_CALLBACK %s: %s alertas marcadas con notified_at", run_id, notified)


@dag(
    dag_id="dag_governance_quality",
    description=(
        "Materializa catálogo y linaje en meta, evalúa las reglas DQ con su scorecard "
        "y registra alertas; falla solo con reglas que bloquean el pipeline"
    ),
    start_date=datetime(2026, 1, 1, tzinfo=ZoneInfo("America/Bogota")),
    schedule="0 4 * * *",
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    tags=["governance", "quality"],
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "retry_exponential_backoff": True,
        "on_failure_callback": notify_dq_alerts,
    },
    on_success_callback=record_dag_success,
    on_failure_callback=record_dag_failure,
)
def dag_governance_quality() -> None:
    @task
    def ensure_meta_tables() -> None:
        """Crea las seis tablas derivadas de meta si no existen (DDL idempotente)."""
        import psycopg

        from nexora.common.config import settings
        from nexora.governance.schema import ensure_tables

        with psycopg.connect(settings.etl_conninfo()) as conn:
            ensure_tables(conn)

    @task
    def build_catalog() -> dict[str, int]:
        """Reemplaza el catálogo de tablas y columnas de core y marts."""
        import psycopg

        from nexora.common.config import settings
        from nexora.governance.catalog import materialize_catalog

        with psycopg.connect(settings.etl_conninfo()) as conn:
            tables, columns = materialize_catalog(conn, settings.dbt_manifest)
        return {"catalog_tables": tables, "catalog_columns": columns}

    @task
    def build_lineage() -> dict[str, int]:
        """Reemplaza el linaje técnico (manifiesto de dbt) y el de negocio (KPIs)."""
        import psycopg

        from nexora.common.config import settings
        from nexora.governance.lineage import materialize_lineage

        with psycopg.connect(settings.etl_conninfo()) as conn:
            technical, business = materialize_lineage(
                conn, settings.dbt_manifest, settings.docs_dir
            )
        return {"lineage": technical, "business_lineage": business}

    # Una regla bloqueante incumplida es determinista: reintentar no cambia el resultado.
    @task(retries=0)
    def evaluate_quality(**context: Any) -> dict[str, object]:
        """Evalúa las reglas DQ con el run_id de la ejecución y devuelve el scorecard."""
        import psycopg

        from nexora.common.config import settings
        from nexora.governance.quality import run_quality

        with psycopg.connect(settings.etl_conninfo()) as conn:
            report = run_quality(conn, context["run_id"])
        return {
            "run_id": report.run_id,
            "measured_on": report.measured_on.isoformat(),
            "dq_score": None if report.score is None else str(report.score),
            "rows_evaluated": report.rows_evaluated,
            "alerts": len(report.alerts),
        }

    tables = ensure_meta_tables()
    tables >> [build_catalog(), build_lineage()] >> evaluate_quality()


dag_governance_quality()
