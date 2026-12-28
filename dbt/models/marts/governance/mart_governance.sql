{{ config(materialized='view') }}

-- Gobierno de datos: una fila por dataset_name × día, sin rejilla completa.
-- El día es la fecha de finalización de la ejecución (meta.api_runs) o, si el
-- dataset no tiene ejecución ese día, la fecha de actualización del catálogo
-- (meta.datasets). Las tablas de los conectores se referencian con nombre
-- cualificado literal porque no son modelos dbt.
-- Frescura observable: updated_at del catálogo y última finalización de la
-- ejecución, junto al objetivo en minutos. Cobertura observable: descripción,
-- su presencia y los atributos del dataset. No se calcula ni se persiste
-- ningún puntaje de calidad: sus resultados quedan por medir.
-- Es una vista: la frescura se compara con la hora de la consulta y una tabla la
-- dejaría fija en la última construcción.

with datasets as (

    select
        dataset_name,
        source_system,
        tier,
        description,
        freshness_slo_minutes,
        updated_at,
        description is not null and trim(description) <> '' as description_present
    from meta.datasets

),

runs as (

    select
        dataset_name,
        started_at,
        finished_at,
        status,
        pages,
        documents,
        drift_count,
        error_class
    from meta.api_runs

),

runs_by_day as (

    select
        dataset_name,
        finished_at::date as "day",
        count(*) as runs_total,
        count(*) filter (where status = 'ok') as runs_ok,
        count(*) filter (where status = 'failed') as runs_failed,
        count(*) filter (where status = 'blocked') as runs_blocked,
        count(*) filter (where error_class is not null and error_class <> '') as runs_with_error,
        sum(pages) as pages_total,
        sum(documents) as documents_total,
        sum(drift_count) as drift_count_total,
        min(started_at) as first_run_started_at,
        max(finished_at) as last_run_finished_at
    from runs
    group by
        dataset_name,
        finished_at::date

),

grain as (

    select
        dataset_name,
        day
    from runs_by_day
    union
    select
        dataset_name,
        updated_at::date as "day"
    from datasets

)

select
    grain.dataset_name,
    grain.day,
    datasets.source_system,
    datasets.tier,
    datasets.description,
    datasets.description_present,
    datasets.freshness_slo_minutes,
    datasets.updated_at as dataset_updated_at,
    runs_by_day.first_run_started_at,
    runs_by_day.last_run_finished_at,
    coalesce(runs_by_day.runs_total, 0) as runs_total,
    coalesce(runs_by_day.runs_ok, 0) as runs_ok,
    coalesce(runs_by_day.runs_failed, 0) as runs_failed,
    coalesce(runs_by_day.runs_blocked, 0) as runs_blocked,
    coalesce(runs_by_day.runs_with_error, 0) as runs_with_error,
    coalesce(runs_by_day.pages_total, 0) as pages_total,
    coalesce(runs_by_day.documents_total, 0) as documents_total,
    coalesce(runs_by_day.drift_count_total, 0) as drift_count_total
from grain
left join datasets
    on grain.dataset_name = datasets.dataset_name
left join runs_by_day
    on
        grain.dataset_name = runs_by_day.dataset_name
        and grain.day = runs_by_day.day
