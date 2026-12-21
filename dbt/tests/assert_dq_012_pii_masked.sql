-- DQ-012: la PII no llega sin enmascarar a las capas publicadas.
--
-- Falla si core.dim_driver tiene una fila en la que driver_name,
-- driver_document, driver_phone o driver_email no contiene '***', o si el
-- esquema marts expone una columna PII: nombre que encaja con el patrón acotado
-- (^|_)(phone|email|document|contact)(_|$) o nombre explícito (driver_name,
-- customer_name, customer_contact_name). El patrón con límites de palabra no
-- confunde dataset_name ni documents_total. El catálogo se consulta sin
-- filtrar por tipo de tabla, así que las vistas también cuentan. Devuelve
-- además una fila si dim_driver está vacía o si marts no tiene columnas, para
-- que el test no pase en vacío; si no, cero filas.

{% set driver_relation = ref('dim_driver') %}

with unmasked_drivers as (

    select 'unmasked_driver:' || drivers.driver_key as failure
    from {{ driver_relation }} as drivers
    where
        coalesce(drivers.driver_name, '') not like '%***%'
        or coalesce(drivers.driver_document, '') not like '%***%'
        or coalesce(drivers.driver_phone, '') not like '%***%'
        or coalesce(drivers.driver_email, '') not like '%***%'

),

empty_drivers as (

    select 'dim_driver_empty' as failure
    where not exists (select 1 from {{ driver_relation }})

),

marts_columns as (

    select
        columns_catalog.table_name,
        columns_catalog.column_name
    from information_schema.columns as columns_catalog
    where columns_catalog.table_schema = 'marts'

),

pii_columns as (

    select
        'pii_column:' || marts_columns.table_name || '.'
        || marts_columns.column_name as failure
    from marts_columns
    where
        marts_columns.column_name ~* '(^|_)(phone|email|document|contact)(_|$)'
        or marts_columns.column_name in (
            'driver_name', 'customer_name', 'customer_contact_name'
        )

),

empty_marts as (

    select 'marts_columns_not_found' as failure
    where not exists (select 1 from marts_columns)

)

select unmasked_drivers.failure
from unmasked_drivers
union all
select empty_drivers.failure
from empty_drivers
union all
select pii_columns.failure
from pii_columns
union all
select empty_marts.failure
from empty_marts
