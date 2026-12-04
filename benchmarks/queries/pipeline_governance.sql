-- Gobierno de datos por día desde marts.mart_governance, sobre todo el histórico.
-- Fórmula canónica DG-03: frescura (min) = now() - max(ingested_at) por dataset.
-- El mart no expone ingested_at: se usa dataset_updated_at (meta.datasets.updated_at)
-- como marca de frescura observable, convertida a minutos con epoch / 60.
-- Fórmula canónica DG-04: cumplimiento de frescura % =
-- datasets dentro de SLO / datasets con SLO; los datasets sin SLO quedan fuera.
-- Fórmula canónica DG-05: tasa de éxito del pipeline % = runs exitosos / runs totales.
-- Si el denominador es 0 el resultado es NULL, nunca 0. Sin umbrales ni resultados.

with per_dataset as (

    select
        "day",
        dataset_name,
        freshness_slo_minutes,
        runs_ok,
        runs_total,
        extract(epoch from (now() - dataset_updated_at)) / 60 as freshness_minutes
    from marts.mart_governance

),

by_day as (

    select
        "day",
        count(*) as datasets_evaluated,
        min(freshness_minutes) as freshness_min_minutes,
        max(freshness_minutes) as freshness_max_minutes,
        count(*) filter (where freshness_slo_minutes is not null) as datasets_with_slo,
        count(*) filter (
            where freshness_slo_minutes is not null
            and freshness_minutes <= freshness_slo_minutes
        ) as datasets_within_slo,
        sum(runs_ok) as runs_ok_total,
        sum(runs_total) as runs_total_all
    from per_dataset
    group by "day"

)

select
    "day",
    datasets_evaluated,
    freshness_min_minutes,
    freshness_max_minutes,
    datasets_with_slo,
    datasets_within_slo::numeric / nullif(datasets_with_slo, 0) as freshness_compliance_pct,
    runs_ok_total::numeric / nullif(runs_total_all, 0) as pipeline_success_pct
from by_day
order by "day";
