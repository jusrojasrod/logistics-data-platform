"""Construcción diaria de ``core`` y ``marts`` con un único ``dbt build``.

``prepare_inputs`` instala los paquetes de dbt si faltan, crea las tablas derivadas de
``meta`` si no existen, porque ``marts.mart_data_quality`` las lee, y hace la primera carga
de ``raw.api_items`` si algún recurso no tiene filas. ``dbt_build`` construye y prueba el
proyecto completo con Cosmos, conectado como ``etl_writer`` (``dbt/profiles.yml``), en
un proceso aparte: al terminar libera su memoria y, si vence el tiempo límite, Airflow
lo detiene. Cosmos trabaja en una carpeta temporal, así que ``publish_artifacts`` copia
el manifiesto y los resultados a ``dbt/target/``, también cuando dbt falla.

Si un modelo falla, su tabla conserva la versión anterior. El gobierno de las 04:00 no
depende de este DAG: mide lo que haya publicado. Los callbacks registran cada ejecución
en ``meta.pipeline_runs``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from airflow.sdk import dag, task
from cosmos.config import ProfileConfig
from cosmos.constants import InvocationMode
from cosmos.operators.local import DbtBuildLocalOperator

from nexora.governance.pipeline_runs import record_dag_failure, record_dag_success
from nexora.transformation.dbt_project import publish_artifacts

DBT_DIR = "/opt/airflow/dbt"
RETRY_DELAY = timedelta(minutes=5)


@dag(
    dag_id="dag_build_marts",
    description=(
        "Hace la primera carga de la API si falta y construye y prueba con dbt "
        "las capas stg, quarantine, core y marts"
    ),
    start_date=datetime(2026, 1, 1, tzinfo=ZoneInfo("America/Bogota")),
    schedule="30 3 * * *",
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    tags=["transform", "dbt"],
    default_args={"retries": 1, "retry_delay": RETRY_DELAY},
    on_success_callback=record_dag_success,
    on_failure_callback=record_dag_failure,
)
def dag_build_marts() -> None:
    @task(execution_timeout=timedelta(minutes=5))
    def prepare_inputs() -> dict[str, object]:
        """Instala los paquetes y crea las tablas que falten; expone la API sin filas."""
        import psycopg

        from nexora.common.config import settings
        from nexora.governance.schema import ensure_tables
        from nexora.ingestion.api.initial_load import run_initial_load
        from nexora.transformation.dbt_project import ensure_packages

        installed = ensure_packages(DBT_DIR)
        with psycopg.connect(settings.etl_conninfo()) as conn:
            ensure_tables(conn)
        loaded = run_initial_load()
        return {
            "packages_installed": installed,
            "loaded": {dataset: result.inserted for dataset, result in loaded.items()},
        }

    dbt_build = DbtBuildLocalOperator(
        task_id="dbt_build",
        project_dir=DBT_DIR,
        profile_config=ProfileConfig(
            profile_name="nexora",
            target_name="dev",
            profiles_yml_filepath=f"{DBT_DIR}/profiles.yml",
        ),
        invocation_mode=InvocationMode.SUBPROCESS,
        install_deps=False,
        emit_datasets=False,
        should_store_compiled_sql=False,
        partial_parse=False,
        callback=publish_artifacts,
        callback_args={"project_dir": DBT_DIR},
        execution_timeout=timedelta(minutes=10),
    )

    prepare_inputs() >> dbt_build


dag_build_marts()
