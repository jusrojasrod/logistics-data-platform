{{ config(tags=['marts']) }}

-- Reconciliación de mart_commercial con core.fact_invoices.
--
-- Las medidas de facturación del mart se agrupan por mes, cliente, ruta y
-- moneda y se comparan con los mismos agregados calculados desde el hecho.
-- La fecha de negocio es invoice_date, truncada a mes como en el modelo, y
-- solo entran las facturas emitidas o pagadas. Las claves nulas se emparejan
-- con IS NOT DISTINCT FROM: el grupo de cliente nulo es legítimo.
-- Si el mart o el hecho están vacíos se emite una fila de fallo, para que el
-- test no pase en vacío. Sin descuadres, devuelve cero filas.

with mart_by_grain as (

    select
        mart.month,
        mart.customer_key,
        mart.route_key,
        mart.currency_code,
        coalesce(sum(mart.invoice_line_count), 0) as mart_invoice_line_count,
        coalesce(sum(mart.billed_revenue_amount), 0) as mart_billed_revenue_amount,
        coalesce(sum(mart.invoice_tariff_amount), 0) as mart_invoice_tariff_amount,
        coalesce(sum(mart.invoice_tax_amount), 0) as mart_invoice_tax_amount,
        coalesce(sum(mart.invoice_tariff_positive_amount), 0) as mart_tariff_positive_amount,
        coalesce(sum(mart.invoice_variance_abs_amount), 0) as mart_variance_abs_amount
    from {{ ref('mart_commercial') }} as mart
    group by
        mart.month,
        mart.customer_key,
        mart.route_key,
        mart.currency_code

),

fact_by_grain as (

    select
        date_trunc('month', invoices.invoice_date)::date as "month",
        invoices.customer_key,
        invoices.route_key,
        invoices.currency_code,
        count(*) as fact_invoice_line_count,
        coalesce(sum(invoices.billed_revenue_amount), 0) as fact_billed_revenue_amount,
        coalesce(sum(invoices.tariff_amount), 0) as fact_invoice_tariff_amount,
        coalesce(sum(invoices.tax_amount), 0) as fact_invoice_tax_amount,
        coalesce(sum(invoices.tariff_amount) filter (where invoices.tariff_amount > 0), 0)
        as fact_tariff_positive_amount,
        coalesce(sum(abs(invoices.variance_amount)) filter (where invoices.tariff_amount > 0), 0)
        as fact_variance_abs_amount
    from {{ ref('fact_invoices') }} as invoices
    where invoices.invoice_status in ('issued', 'paid')
    group by
        date_trunc('month', invoices.invoice_date)::date,
        invoices.customer_key,
        invoices.route_key,
        invoices.currency_code

),

joined as (

    select
        mart_by_grain.mart_invoice_line_count,
        fact_by_grain.fact_invoice_line_count,
        mart_by_grain.mart_billed_revenue_amount,
        fact_by_grain.fact_billed_revenue_amount,
        mart_by_grain.mart_invoice_tariff_amount,
        fact_by_grain.fact_invoice_tariff_amount,
        mart_by_grain.mart_invoice_tax_amount,
        fact_by_grain.fact_invoice_tax_amount,
        mart_by_grain.mart_tariff_positive_amount,
        fact_by_grain.fact_tariff_positive_amount,
        mart_by_grain.mart_variance_abs_amount,
        fact_by_grain.fact_variance_abs_amount,
        coalesce(mart_by_grain.month, fact_by_grain.month) as "month",
        coalesce(mart_by_grain.customer_key, fact_by_grain.customer_key) as customer_key,
        coalesce(mart_by_grain.route_key, fact_by_grain.route_key) as route_key,
        coalesce(mart_by_grain.currency_code, fact_by_grain.currency_code) as currency_code
    from mart_by_grain
    full outer join fact_by_grain
        on
            mart_by_grain.month = fact_by_grain.month
            and mart_by_grain.customer_key is not distinct from fact_by_grain.customer_key
            and mart_by_grain.route_key is not distinct from fact_by_grain.route_key
            and mart_by_grain.currency_code = fact_by_grain.currency_code

),

all_measures as (

    select
        joined.month,
        joined.customer_key,
        joined.route_key,
        joined.currency_code,
        'invoice_line_count' as measure_name,
        coalesce(joined.mart_invoice_line_count, 0) as mart_total,
        coalesce(joined.fact_invoice_line_count, 0) as fact_total
    from joined

    union all

    select
        joined.month,
        joined.customer_key,
        joined.route_key,
        joined.currency_code,
        'billed_revenue_amount' as measure_name,
        coalesce(joined.mart_billed_revenue_amount, 0) as mart_total,
        coalesce(joined.fact_billed_revenue_amount, 0) as fact_total
    from joined

    union all

    select
        joined.month,
        joined.customer_key,
        joined.route_key,
        joined.currency_code,
        'invoice_tariff_amount' as measure_name,
        coalesce(joined.mart_invoice_tariff_amount, 0) as mart_total,
        coalesce(joined.fact_invoice_tariff_amount, 0) as fact_total
    from joined

    union all

    select
        joined.month,
        joined.customer_key,
        joined.route_key,
        joined.currency_code,
        'invoice_tax_amount' as measure_name,
        coalesce(joined.mart_invoice_tax_amount, 0) as mart_total,
        coalesce(joined.fact_invoice_tax_amount, 0) as fact_total
    from joined

    union all

    select
        joined.month,
        joined.customer_key,
        joined.route_key,
        joined.currency_code,
        'invoice_tariff_positive_amount' as measure_name,
        coalesce(joined.mart_tariff_positive_amount, 0) as mart_total,
        coalesce(joined.fact_tariff_positive_amount, 0) as fact_total
    from joined

    union all

    select
        joined.month,
        joined.customer_key,
        joined.route_key,
        joined.currency_code,
        'invoice_variance_abs_amount' as measure_name,
        coalesce(joined.mart_variance_abs_amount, 0) as mart_total,
        coalesce(joined.fact_variance_abs_amount, 0) as fact_total
    from joined

),

mismatches as (

    select
        'amount_mismatch' as failure_type,
        all_measures.month,
        all_measures.customer_key,
        all_measures.route_key,
        all_measures.currency_code,
        all_measures.measure_name,
        all_measures.mart_total,
        all_measures.fact_total,
        all_measures.mart_total - all_measures.fact_total as difference
    from all_measures
    where all_measures.mart_total <> all_measures.fact_total

),

empty_failures as (

    select
        'empty_mart' as failure_type,
        null::date as "month",
        null::text as customer_key,
        null::text as route_key,
        null::text as currency_code,
        null::text as measure_name,
        0::numeric as mart_total,
        0::numeric as fact_total,
        0::numeric as difference
    where not exists (select 1 from {{ ref('mart_commercial') }})

    union all

    select
        'empty_fact' as failure_type,
        null::date as "month",
        null::text as customer_key,
        null::text as route_key,
        null::text as currency_code,
        'no_issued_or_paid_invoices' as measure_name,
        0::numeric as mart_total,
        0::numeric as fact_total,
        0::numeric as difference
    where not exists (
        select 1
        from {{ ref('fact_invoices') }} as invoices
        where invoices.invoice_status in ('issued', 'paid')
    )

)

select
    mismatches.failure_type,
    mismatches.month,
    mismatches.customer_key,
    mismatches.route_key,
    mismatches.currency_code,
    mismatches.measure_name,
    mismatches.mart_total,
    mismatches.fact_total,
    mismatches.difference
from mismatches

union all

select
    empty_failures.failure_type,
    empty_failures.month,
    empty_failures.customer_key,
    empty_failures.route_key,
    empty_failures.currency_code,
    empty_failures.measure_name,
    empty_failures.mart_total,
    empty_failures.fact_total,
    empty_failures.difference
from empty_failures
