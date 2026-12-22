"""Weekly backup of the PostgreSQL databases with verified manifests.

Delegates to ``nexora.governance.backup``. ``dump_databases`` dumps
``airflow``, ``nexora`` and ``superset`` with ``pg_dump --format=custom`` as
``backup_reader`` (``NEXORA_BACKUP_PG_DSN``, password only through
``PGPASSWORD``) into a new ``NEXORA_BACKUP_DIR/<YYYYMMDDTHHMMSSZ>/`` folder with
``manifest.sha256`` and ``manifest.jsonl``. ``apply_retention`` then deletes the
run folders older than 30 days, never the one just written. The DAG callbacks
record every run in ``meta.pipeline_runs``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from airflow.sdk import dag, task

from nexora.governance.pipeline_runs import record_dag_failure, record_dag_success


@dag(
    dag_id="dag_backup_postgres",
    description=(
        "Vuelca airflow, nexora y superset con pg_dump y manifiestos verificados "
        "y aplica la retención de 30 días"
    ),
    start_date=datetime(2026, 1, 1, tzinfo=ZoneInfo("America/Bogota")),
    schedule="0 1 * * 0",
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    tags=["operations", "backup"],
    default_args={
        "retries": 1,
        "retry_delay": timedelta(minutes=5),
    },
    on_success_callback=record_dag_success,
    on_failure_callback=record_dag_failure,
)
def dag_backup_postgres() -> None:
    @task
    def dump_databases() -> str:
        """Write a new run folder with the three dumps and return its name."""
        from pathlib import Path

        from nexora.common.config import settings
        from nexora.governance.backup import run_backup

        return run_backup(Path(settings.backup_dir), settings=settings).name

    @task
    def apply_retention(run: str) -> list[str]:
        """Delete the expired run folders, keeping the one just written."""
        from pathlib import Path

        from nexora.common.config import settings
        from nexora.governance import backup

        return backup.apply_retention(Path(settings.backup_dir), keep=run)

    apply_retention(dump_databases())


dag_backup_postgres()
