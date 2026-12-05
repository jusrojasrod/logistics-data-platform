{{ config(tags=['marts']) }}

-- Reconciliación de mart_governance con meta.api_runs.
--
-- runs_total del mart debe coincidir con el recuento de ejecuciones por
-- dataset y día, donde el día es finished_at::date. Los datasets sin
-- ejecución conservan su día de actualización y deben dar 0; por eso se usa
-- coalesce(..., 0) en ambos lados de la comparación. meta.api_runs es tabla
-- del conector, no modelo dbt: se referencia con nombre cualificado literal.
-- Si el mart o la fuente están vacíos se emite una fila de fallo, para que el
-- test no pase en vacío. Sin descuadres, devuelve cero filas.

with mart_by_grain as (

    select
        mart.dataset_name,
        mart.day,
        coalesce(sum(mart.runs_total), 0) as mart_runs_total
    from {{ ref('mart_governance') }} as mart
    group by mart.dataset_name, mart.day

),

source_by_grain as (

    select
        runs.dataset_name,
        runs.finished_at::date as "day",
        count(*) as source_runs_total
    from meta.api_runs as runs
    group by runs.dataset_name, runs.finished_at::date

),

joined as (

    select
        coalesce(mart_by_grain.dataset_name, source_by_grain.dataset_name) as dataset_name,
        coalesce(mart_by_grain.day, source_by_grain.day) as "day",
        coalesce(mart_by_grain.mart_runs_total, 0) as mart_runs_total,
        coalesce(source_by_grain.source_runs_total, 0) as source_runs_total
    from mart_by_grain
    full outer join source_by_grain
        on
            mart_by_grain.dataset_name = source_by_grain.dataset_name
            and mart_by_grain.day = source_by_grain.day

),

mismatches as (

    select
        'runs_total_mismatch' as failure_type,
        joined.dataset_name,
        joined.day,
        joined.mart_runs_total,
        joined.source_runs_total,
        joined.mart_runs_total - joined.source_runs_total as difference
    from joined
    where joined.mart_runs_total <> joined.source_runs_total

),

empty_failures as (

    select
        'empty_mart' as failure_type,
        null::text as dataset_name,
        null::date as "day",
        0::bigint as mart_runs_total,
        0::bigint as source_runs_total,
        0::bigint as difference
    where not exists (select 1 from {{ ref('mart_governance') }})

    union all

    select
        'empty_source' as failure_type,
        null::text as dataset_name,
        null::date as "day",
        0::bigint as mart_runs_total,
        0::bigint as source_runs_total,
        0::bigint as difference
    where not exists (select 1 from meta.api_runs)

)

select
    mismatches.failure_type,
    mismatches.dataset_name,
    mismatches.day,
    mismatches.mart_runs_total,
    mismatches.source_runs_total,
    mismatches.difference
from mismatches

union all

select
    empty_failures.failure_type,
    empty_failures.dataset_name,
    empty_failures.day,
    empty_failures.mart_runs_total,
    empty_failures.source_runs_total,
    empty_failures.difference
from empty_failures
