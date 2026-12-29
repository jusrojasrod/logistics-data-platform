{{ config(tags=['marts']) }}

-- Reconciliación de mart_data_quality con meta.dq_results.
--
-- La vista debe tener las mismas mediciones que la tabla, en los dos sentidos. Si hay
-- alguna, exactamente una ejecución es la última y trae un solo DQ Score. En una base
-- nueva no hay ninguna: la calidad se mide después de construir, así que la vista vacía
-- es correcta y el test pasa. meta.dq_results la escribe el gobierno, no dbt: se
-- referencia con nombre cualificado literal. Sin descuadres, devuelve cero filas.

with shown as (

    select
        run_id,
        rule_id,
        dataset_name,
        component,
        value,
        rows_evaluated,
        measured_on,
        measured_at
    from {{ ref('mart_data_quality') }}

),

stored as (

    select
        run_id,
        rule_id,
        dataset_name,
        component,
        value,
        rows_evaluated,
        measured_on,
        created_at as measured_at
    from meta.dq_results

),

missing as (

    select * from stored
    except
    select * from shown

),

unexpected as (

    select * from shown
    except
    select * from stored

),

latest as (

    select
        count(distinct run_id) as measurements,
        count(*) filter (where rule_id = 'scorecard') as scores
    from {{ ref('mart_data_quality') }}
    where is_latest_measurement

)

select
    'missing_in_view' as failure_type,
    missing.run_id,
    missing.rule_id,
    missing.dataset_name
from missing

union all

select
    'not_in_results' as failure_type,
    unexpected.run_id,
    unexpected.rule_id,
    unexpected.dataset_name
from unexpected

union all

select
    'latest_measurement' as failure_type,
    null as run_id,
    null as rule_id,
    null as dataset_name
from latest
where
    (latest.measurements <> 1 or latest.scores <> 1)
    and exists (select 1 from meta.dq_results)
