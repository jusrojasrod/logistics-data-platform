-- Agregado mensual comercial: una fila por mes × cliente × ruta × moneda.
-- El mes de cada fuente es su fecha de negocio: pickup_date (envíos),
-- invoice_date (facturación), settled_date (liquidaciones) y cost_date
-- (costos de flota propia). fact_shipments no tiene currency_code: se toma la
-- moneda observada en los hechos financieros del envío (única en los datos
-- actuales); si no hay moneda o hay más de una, se usa 'UNKNOWN'. No se
-- convierte moneda: cada medida se acumula en la moneda de su fuente.
-- Solo se guardan conteos y montos aditivos; los porcentajes (OTIF, exactitud
-- de factura, margen) se calculan al consultar, con NULL si el denominador es 0.

with shipments as (

    select * from {{ ref('fact_shipments') }}

),

invoices as (

    select * from {{ ref('fact_invoices') }}

),

settlements as (

    select * from {{ ref('fact_carrier_settlements') }}

),

shipment_costs as (

    select * from {{ ref('fact_shipment_costs') }}

),

-- Una fila por envío con la moneda única observada en sus hechos financieros.
shipment_currency as (

    select
        shipment_id,
        case
            when min(currency_code) = max(currency_code) then min(currency_code)
            else 'UNKNOWN'
        end as currency_code
    from (
        select
            shipment_id,
            currency_code
        from invoices
        union
        select
            shipment_id,
            currency_code
        from settlements
        union
        select
            shipment_id,
            currency_code
        from shipment_costs
    ) as financial_currency
    group by shipment_id

),

shipments_by_month as (

    select
        date_trunc('month', shipments.pickup_date)::date as "month",
        shipments.customer_key,
        shipments.route_key,
        coalesce(shipment_currency.currency_code, 'UNKNOWN') as currency_code,
        count(*) as shipment_count,
        count(*) filter (where shipments.closed_flag) as closed_shipments,
        count(*) filter (where shipments.otif_flag) as otif_shipments,
        count(*) filter (where shipments.on_time_flag) as on_time_shipments,
        count(*) filter (where shipments.in_full_flag) as in_full_shipments
    from shipments
    left join shipment_currency
        on shipments.shipment_id = shipment_currency.shipment_id
    group by
        date_trunc('month', shipments.pickup_date)::date,
        shipments.customer_key,
        shipments.route_key,
        coalesce(shipment_currency.currency_code, 'UNKNOWN')

),

invoices_by_month as (

    select
        date_trunc('month', invoice_date)::date as "month",
        customer_key,
        route_key,
        currency_code,
        count(*) as invoice_line_count,
        sum(billed_revenue_amount) as billed_revenue_amount,
        sum(tariff_amount) as invoice_tariff_amount,
        sum(tax_amount) as invoice_tax_amount,
        sum(tariff_amount) filter (where tariff_amount > 0) as invoice_tariff_positive_amount,
        sum(abs(variance_amount)) filter (where tariff_amount > 0) as invoice_variance_abs_amount
    from invoices
    where invoice_status in ('issued', 'paid')
    group by
        date_trunc('month', invoice_date)::date,
        customer_key,
        route_key,
        currency_code

),

settlements_by_month as (

    select
        date_trunc('month', settled_date)::date as "month",
        customer_key,
        route_key,
        currency_code,
        count(*) as settlement_line_count,
        sum(payable_amount) as settlement_payable_amount,
        sum(deduction_amount) as settlement_deduction_amount,
        sum(fuel_surcharge_amount) as settlement_fuel_surcharge_amount,
        sum(payable_amount - deduction_amount) as carrier_cost_amount
    from settlements
    group by
        date_trunc('month', settled_date)::date,
        customer_key,
        route_key,
        currency_code

),

costs_by_month as (

    select
        date_trunc('month', cost_date)::date as "month",
        customer_key,
        route_key,
        currency_code,
        count(*) as shipment_cost_line_count,
        sum(cost_amount) as own_fleet_cost_amount
    from shipment_costs
    group by
        date_trunc('month', cost_date)::date,
        customer_key,
        route_key,
        currency_code

),

-- La unión de claves conserva los grupos con clave nula y evita duplicar el
-- grano al combinar fuentes con fechas de negocio distintas.
grain as (

    select
        month,
        customer_key,
        route_key,
        currency_code
    from shipments_by_month
    union
    select
        month,
        customer_key,
        route_key,
        currency_code
    from invoices_by_month
    union
    select
        month,
        customer_key,
        route_key,
        currency_code
    from settlements_by_month
    union
    select
        month,
        customer_key,
        route_key,
        currency_code
    from costs_by_month

),

joined as (

    select
        grain.month,
        grain.customer_key,
        grain.route_key,
        grain.currency_code,
        coalesce(s.shipment_count, 0) as shipment_count,
        coalesce(s.closed_shipments, 0) as closed_shipments,
        coalesce(s.otif_shipments, 0) as otif_shipments,
        coalesce(s.on_time_shipments, 0) as on_time_shipments,
        coalesce(s.in_full_shipments, 0) as in_full_shipments,
        coalesce(i.invoice_line_count, 0) as invoice_line_count,
        coalesce(i.billed_revenue_amount, 0) as billed_revenue_amount,
        coalesce(i.invoice_tariff_amount, 0) as invoice_tariff_amount,
        coalesce(i.invoice_tax_amount, 0) as invoice_tax_amount,
        coalesce(i.invoice_tariff_positive_amount, 0) as invoice_tariff_positive_amount,
        coalesce(i.invoice_variance_abs_amount, 0) as invoice_variance_abs_amount,
        coalesce(sett.settlement_line_count, 0) as settlement_line_count,
        coalesce(sett.settlement_payable_amount, 0) as settlement_payable_amount,
        coalesce(sett.settlement_deduction_amount, 0) as settlement_deduction_amount,
        coalesce(sett.settlement_fuel_surcharge_amount, 0) as settlement_fuel_surcharge_amount,
        coalesce(sett.carrier_cost_amount, 0) as carrier_cost_amount,
        coalesce(c.shipment_cost_line_count, 0) as shipment_cost_line_count,
        coalesce(c.own_fleet_cost_amount, 0) as own_fleet_cost_amount
    from grain
    left join shipments_by_month as s
        on
            grain.month = s.month
            and grain.customer_key is not distinct from s.customer_key
            and grain.route_key is not distinct from s.route_key
            and grain.currency_code is not distinct from s.currency_code
    left join invoices_by_month as i
        on
            grain.month = i.month
            and grain.customer_key is not distinct from i.customer_key
            and grain.route_key is not distinct from i.route_key
            and grain.currency_code is not distinct from i.currency_code
    left join settlements_by_month as sett
        on
            grain.month = sett.month
            and grain.customer_key is not distinct from sett.customer_key
            and grain.route_key is not distinct from sett.route_key
            and grain.currency_code is not distinct from sett.currency_code
    left join costs_by_month as c
        on
            grain.month = c.month
            and grain.customer_key is not distinct from c.customer_key
            and grain.route_key is not distinct from c.route_key
            and grain.currency_code is not distinct from c.currency_code

)

select
    month,
    customer_key,
    route_key,
    currency_code,
    shipment_count,
    closed_shipments,
    otif_shipments,
    on_time_shipments,
    in_full_shipments,
    invoice_line_count,
    billed_revenue_amount,
    invoice_tariff_amount,
    invoice_tax_amount,
    invoice_tariff_positive_amount,
    invoice_variance_abs_amount,
    settlement_line_count,
    settlement_payable_amount,
    settlement_deduction_amount,
    settlement_fuel_surcharge_amount,
    carrier_cost_amount,
    shipment_cost_line_count,
    own_fleet_cost_amount
from joined
