"""Archivo mensual de particiones frías de raw a Parquet con manifiesto verificado.

Delega en ``nexora.governance.archive`` con la conexión de ``etl_writer``
(``NEXORA_PG_DSN``), la misma de los DAGs de ingesta. La partición es el mes
UTC de ``ingested_at`` (``YYYY-MM``). Sin parámetro se exportan las
particiones frías (fuera de la ventana caliente de 6 meses respecto a la fecha
lógica) que aún no tienen ``manifest.json``; con
``--conf '{"partition":"YYYY-MM"}'`` se exporta esa partición. Cada partición
queda en ``NEXORA_ARCHIVE_DIR/<YYYY-MM>/`` con un Parquet por tabla y su
manifiesto (conteos, SHA-256 y columnas). Solo lee ``raw``: no borra filas.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from airflow.sdk import dag, get_current_context, task

from nexora.governance.pipeline_runs import record_dag_failure, record_dag_success


@dag(
    dag_id="dag_archive_raw",
    description=(
        "Exporta a Parquet con manifiesto las particiones frías de raw "
        "o la partición indicada en partition; no borra filas"
    ),
    start_date=datetime(2026, 1, 1, tzinfo=ZoneInfo("America/Bogota")),
    schedule="0 3 1 * *",
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    tags=["governance", "archive"],
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "retry_exponential_backoff": True,
    },
    on_success_callback=record_dag_success,
    on_failure_callback=record_dag_failure,
)
def dag_archive_raw() -> None:
    @task
    def archive_raw() -> dict[str, object]:
        """Archiva la partición de ``--conf`` o, sin ella, las particiones frías."""
        from datetime import UTC

        import psycopg

        from nexora.common.config import settings
        from nexora.governance.archive import (
            archive_cold_partitions,
            archive_partition,
            parse_partition,
        )

        context = get_current_context()
        dag_run = context.get("dag_run")
        conf = (getattr(dag_run, "conf", None) or {}) if dag_run is not None else {}
        partition = conf.get("partition")
        logical_date = context.get("logical_date") or datetime.now(UTC)
        reference = logical_date.astimezone(UTC).date()

        # autocommit: cada partición abre su propia transacción repeatable read.
        with psycopg.connect(settings.etl_conninfo(), autocommit=True) as conn:
            if partition:
                parse_partition(partition)
                manifests = [archive_partition(conn, partition, settings.archive_dir)]
            else:
                manifests = archive_cold_partitions(conn, settings.archive_dir, reference)
        return {
            "archive_dir": settings.archive_dir,
            "reference": reference.isoformat(),
            "partitions": [m["partition"] for m in manifests],
            "rows": {m["partition"]: m["row_count"] for m in manifests},
        }

    archive_raw()


dag_archive_raw()
