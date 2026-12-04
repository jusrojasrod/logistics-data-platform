-- Costo y margen por cliente, ruta, mes y moneda desde marts.mart_commercial.
-- Fórmula canónica FI-05: margen bruto = ingreso facturado - costo logístico total;
-- ingreso facturado = Σ(billed_revenue_amount) de facturas emitidas o pagadas y
-- costo logístico total = Σ(payable_amount - deduction_amount) + Σ(cost_amount).
-- Fórmula canónica FI-06: margen bruto % = margen bruto / ingreso facturado;
-- NULL si el ingreso facturado es <= 0. Ningún denominador 0 se reporta como 0.
-- El grano conserva currency_code: no se suman monedas distintas sin conversión.
-- No se publica ningún resultado: los valores quedan por medir hasta su evidencia.

with by_grain as (

    select
        "month",
        customer_key,
        route_key,
        currency_code,
        sum(billed_revenue_amount) as billed_revenue_amount,
        sum(carrier_cost_amount) as carrier_cost_amount,
        sum(own_fleet_cost_amount) as own_fleet_cost_amount
    from marts.mart_commercial
    group by "month", customer_key, route_key, currency_code

)

select
    "month",
    customer_key,
    route_key,
    currency_code,
    billed_revenue_amount,
    carrier_cost_amount + own_fleet_cost_amount as logistics_cost_amount,
    billed_revenue_amount - carrier_cost_amount - own_fleet_cost_amount as gross_margin_amount,
    case
        when billed_revenue_amount > 0
            then
                (billed_revenue_amount - carrier_cost_amount - own_fleet_cost_amount)
                / billed_revenue_amount
    end as gross_margin_pct
from by_grain
order by "month", customer_key, route_key, currency_code;
