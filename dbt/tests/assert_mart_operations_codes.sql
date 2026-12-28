-- Códigos legibles de mart_operations frente a sus claves.
--
-- Falla si el código de cliente o de ruta es nulo y su clave no, o al revés; si
-- md5(código) no es la clave; si route_label es nula con ruta o existe sin ella;
-- o si una misma route_label corresponde a más de un route_id, porque un gráfico
-- por etiqueta sumaría rutas distintas. Devuelve una fila por incumplimiento; si
-- no hay ninguno, cero filas.

with mart as (

    select * from {{ ref('mart_operations') }}

),

customer_mismatch as (

    select
        'customer_code_does_not_match_key' as failure,
        coalesce(mart.customer_id, mart.customer_key) as failed_value
    from mart
    where md5(mart.customer_id) is distinct from mart.customer_key

),

route_mismatch as (

    select
        'route_code_does_not_match_key' as failure,
        coalesce(mart.route_id, mart.route_key) as failed_value
    from mart
    where md5(mart.route_id) is distinct from mart.route_key

),

label_mismatch as (

    select
        'route_label_does_not_match_key' as failure,
        coalesce(mart.route_label, mart.route_key) as failed_value
    from mart
    where (mart.route_label is null) <> (mart.route_key is null)

),

repeated_label as (

    select
        'route_label_with_several_routes' as failure,
        mart.route_label as failed_value
    from mart
    where mart.route_label is not null
    group by mart.route_label
    having count(distinct mart.route_id) > 1

)

select
    customer_mismatch.failure,
    customer_mismatch.failed_value
from customer_mismatch
union all
select
    route_mismatch.failure,
    route_mismatch.failed_value
from route_mismatch
union all
select
    label_mismatch.failure,
    label_mismatch.failed_value
from label_mismatch
union all
select
    repeated_label.failure,
    repeated_label.failed_value
from repeated_label
