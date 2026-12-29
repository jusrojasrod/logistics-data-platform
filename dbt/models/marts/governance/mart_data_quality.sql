{{ config(materialized='view') }}

-- Mediciones de calidad con el nombre, el umbral y el resultado de cada regla.
-- Grano: run_id × rule_id × dataset_name. El DQ Score es la fila rule_id = 'scorecard'.
--
-- Es una vista: la calidad se mide después de construir y una tabla mostraría siempre
-- la medición anterior. Nace vacía en una base nueva y se llena al medir.
--
-- meta.dq_results y meta.dq_alerts las escribe el gobierno, no dbt: se referencian con
-- nombre cualificado literal. Cada medición se guarda en una sola transacción, así que
-- la última es la de la fila de DQ Score más reciente y siempre está completa.
--
-- El resultado sale de las alertas; no se vuelve a comparar el valor. Una medición repetida
-- con el mismo run_id cambia su hora: las alertas de la hora anterior ya no cuentan.

with last_measurement as (

    select results.run_id
    from meta.dq_results as results
    where results.rule_id = 'scorecard'
    order by results.created_at desc, results.run_id desc
    limit 1

)

select
    results.run_id,
    results.rule_id,
    results.dataset_name,
    results.measured_on,
    results.created_at as measured_at,
    results.component,
    results.value,
    rules.threshold,
    results.rows_evaluated,
    case
        when results.rule_id = 'scorecard' then 'DQ Score'
        else coalesce(rules.rule_name, results.rule_id)
    end as rule_name,
    case
        when results.rule_id = 'scorecard' then null
        when exists (
            select 1
            from meta.dq_alerts as alerts
            where
                alerts.run_id = results.run_id
                and alerts.rule_id = results.rule_id
                and alerts.dataset_name = results.dataset_name
                and alerts.created_at = results.created_at
        ) then 'No cumple'
        when results.value is null then 'Sin dato'
        else 'Cumple'
    end as result,
    coalesce(results.run_id = last_measurement.run_id, false) as is_latest_measurement
from meta.dq_results as results
left join last_measurement
    on results.run_id = last_measurement.run_id
left join {{ ref('dq_rules') }} as rules
    on results.rule_id = rules.rule_id
