-- Agregado diario de operación: una fila por combinación observada de
-- pickup_date × customer_key × route_key en fact_shipments, tenga o no envíos
-- cerrados; no se genera rejilla completa. Sus medidas son conteos aditivos;
-- los códigos describen las claves. El porcentaje se calcula al consultar,
-- Σ(otif_shipments) / Σ(closed_shipments), con NULL si el denominador es 0.
-- Las claves de dimensión nulas se conservan como su propio grupo para que las
-- sumas cuadren con el hecho.
--
-- Los códigos se añaden después de agregar, con la clave única de cada
-- dimensión: no cambian el número de filas y son nulos cuando lo es su clave.

with shipments as (

    select * from {{ ref('fact_shipments') }}

),

customers as (

    select * from {{ ref('dim_customer') }}

),

routes as (

    select * from {{ ref('dim_route') }}

),

aggregated as (

    select
        pickup_date,
        customer_key,
        route_key,
        -- Las banderas nulas de envíos abiertos no suman.
        count(*) filter (where closed_flag) as closed_shipments,
        count(*) filter (where otif_flag) as otif_shipments,
        count(*) filter (where on_time_flag) as on_time_shipments,
        count(*) filter (where in_full_flag) as in_full_shipments
    from shipments
    group by
        pickup_date,
        customer_key,
        route_key

)

select
    aggregated.pickup_date,
    aggregated.customer_key,
    aggregated.route_key,
    customers.customer_id,
    routes.route_id,
    aggregated.closed_shipments,
    aggregated.otif_shipments,
    aggregated.on_time_shipments,
    aggregated.in_full_shipments,
    routes.origin_city || ' – ' || routes.destination_city as route_label
from aggregated
left join customers
    on aggregated.customer_key = customers.customer_key
left join routes
    on aggregated.route_key = routes.route_key
