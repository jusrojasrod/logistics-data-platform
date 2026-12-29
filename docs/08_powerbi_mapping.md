# Anexo: mapeo a Power BI

Este documento es un anexo técnico y solo documental: **no se ejecuta Power BI** en este proyecto. No hay archivos `.pbip` ni `.pbit`, no se publica en Power BI Service y no se incluyen capturas. Describe cómo se trasladaría a Power BI el modelo que ya existe en dbt y en Apache Superset, con las mismas fuentes, granos y fórmulas canónicas de [`02_kpi_catalog.md`](02_kpi_catalog.md). Las medidas DAX son ejemplos de equivalencia: no se han validado en un motor de Power BI y no producen ningún resultado. Todo valor, tiempo de refresco o volumen queda «por medir».

La empresa es ficticia y los datos son sintéticos.

## 1. Equivalencias de conceptos

| Concepto de Power BI | Equivalente en el proyecto |
|---|---|
| Power Query | Ingesta en Python y modelos de staging de dbt |
| Modelo en estrella | Hechos y dimensiones de `core` y agregados de `marts` (dbt) |
| Medidas DAX | Métricas SQL de los datasets de Superset, con la fórmula canónica del catálogo de KPIs |
| RLS | Reglas RLS de Superset (`dashboards/superset/rls/`) |
| Actualización incremental | Reconstrucción de dbt orquestada por Airflow; hoy no hay modelos incrementales |
| Pipelines de despliegue | Git y GitHub Actions |
| Drill-through | Dashboard de detalle «Mi operación» y filtros de dashboard |

## 2. Modelo propuesto

Modelo en estrella con filtros de una sola dirección, de la dimensión al hecho. Las tablas se leen tal como las publica dbt; no se recalculan en Power Query.

| Tabla de Power BI | Origen | Tipo | Grano |
|---|---|---|---|
| `fact_shipments` | `core.fact_shipments` | Hecho | Una fila por `shipment_id` |
| `fact_trips` | `core.fact_trips` | Hecho | Una fila por `trip_id` |
| `mart_operations` | `marts.mart_operations` | Agregado | `pickup_date` × `customer_key` × `route_key` |
| `mart_commercial` | `marts.mart_commercial` | Agregado | `month` × `customer_key` × `route_key` × `currency_code` |
| `mart_governance` | `marts.mart_governance` | Agregado | `dataset_name` × `day` |
| `mart_data_quality` | `marts.mart_data_quality` | Mediciones de calidad | `run_id` × `rule_id` × `dataset_name` |
| `dim_date` | `core.dim_date` | Dimensión (tabla de fechas) | Una fila por `date_key` |
| `dim_customer` | `core.dim_customer` | Dimensión | Una fila por `customer_key` |
| `dim_route` | `core.dim_route` | Dimensión | Una fila por `route_key` |
| `dim_carrier` | `core.dim_carrier` | Dimensión | Una fila por `carrier_key` |
| `dim_service_type` | `core.dim_service_type` | Dimensión | Una fila por `service_type_key` |

Criterios del modelo:

- `dim_date` se marca como tabla de fechas sobre `date_key`; es requisito de las funciones de inteligencia de tiempo como `TOTALYTD`.
- `mart_commercial` guarda solo conteos y montos aditivos; los porcentajes se calculan en la medida, igual que en Superset.
- Los montos no se convierten de moneda: cada medida monetaria es válida solo con una única `currency_code` en el contexto de filtro.
- Las columnas de nombre de las dimensiones (`customer_name`, `carrier_name`) no se cargan; el modelo trabaja con claves y atributos no personales, como los datasets de Superset.

## 3. Relaciones

| Desde (lado varios) | Hacia (lado uno) | Cardinalidad | Nota |
|---|---|---|---|
| `fact_shipments[pickup_date]` | `dim_date[date_key]` | Varios a uno | Fecha de negocio del envío |
| `fact_shipments[customer_key]` | `dim_customer[customer_key]` | Varios a uno | |
| `fact_shipments[route_key]` | `dim_route[route_key]` | Varios a uno | |
| `fact_shipments[carrier_key]` | `dim_carrier[carrier_key]` | Varios a uno | Columna de la RLS de carrier |
| `fact_shipments[service_type_key]` | `dim_service_type[service_type_key]` | Varios a uno | |
| `fact_trips[trip_date]` | `dim_date[date_key]` | Varios a uno | `trip_date` es una columna calculada con la fecha de `start_ts`; el origen solo tiene marca de tiempo |
| `fact_trips[carrier_key]` | `dim_carrier[carrier_key]` | Varios a uno | |
| `mart_operations[pickup_date]` | `dim_date[date_key]` | Varios a uno | |
| `mart_operations[customer_key]` | `dim_customer[customer_key]` | Varios a uno | |
| `mart_operations[route_key]` | `dim_route[route_key]` | Varios a uno | |
| `mart_commercial[month]` | `dim_date[date_key]` | Varios a uno | `month` es el primer día del mes |
| `mart_commercial[customer_key]` | `dim_customer[customer_key]` | Varios a uno | |
| `mart_commercial[route_key]` | `dim_route[route_key]` | Varios a uno | |
| `mart_governance[day]` | `dim_date[date_key]` | Varios a uno | |
| `mart_data_quality[measured_on]` | `dim_date[date_key]` | Varios a uno | Día en UTC. `dim_date` solo cubre las fechas de recogida: un día posterior queda sin fecha asociada |

`mart_operations` y `mart_commercial` no tienen `carrier_key`: no se pueden filtrar por carrier sin volver al hecho. Las claves nulas de los agregados se conservan como grupo propio en dbt y en Power BI aparecen como «(en blanco)».

## 4. Medidas DAX de ejemplo

Cada medida cita su ID canónico. Las razones siguen el criterio de los datasets de Superset: suma del numerador sobre suma del denominador, y vacío (`BLANK()`) cuando el denominador no permite calcular.

### OTIF % (OP-01)

Fórmula canónica: `Σ(otif_flag) / Σ(closed_flag)`. El denominador son los envíos cerrados, no todas las filas: un envío abierto no cuenta como incumplido.

```dax
OTIF % =
DIVIDE (
    CALCULATE ( COUNTROWS ( fact_shipments ), fact_shipments[otif_flag] = TRUE () ),
    CALCULATE ( COUNTROWS ( fact_shipments ), fact_shipments[closed_flag] = TRUE () )
)
```

Equivale a la métrica `otif_pct` del dataset `mart_operations`: `SUM(otif_shipments) / NULLIF(SUM(closed_shipments), 0)`.

### OTIF YTD (OP-01)

Acumulado del año sobre la misma medida, con la tabla de fechas marcada.

```dax
OTIF YTD =
TOTALYTD ( [OTIF %], dim_date[date_key] )
```

### Margen bruto % (FI-06)

Fórmula canónica: margen bruto (FI-05) sobre ingreso facturado (FI-01), con `NULL` si el ingreso es menor o igual que cero. Se apoya en `mart_commercial`, que ya aplica el estado de factura de FI-01 (`issued`, `paid`) y el costo carrier neto de deducciones de FI-02.

```dax
Margen bruto % =
VAR Ingreso = SUM ( mart_commercial[billed_revenue_amount] )
VAR CostoLogistico =
    SUM ( mart_commercial[carrier_cost_amount] )
        + SUM ( mart_commercial[own_fleet_cost_amount] )
RETURN
    IF (
        NOT HASONEVALUE ( mart_commercial[currency_code] ) || Ingreso <= 0,
        BLANK (),
        DIVIDE ( Ingreso - CostoLogistico, Ingreso )
    )
```

Equivale a la métrica `gross_margin_pct` del dataset `mart_commercial`:

```sql
CASE WHEN SUM(billed_revenue_amount) <= 0 THEN NULL
ELSE CAST(SUM(billed_revenue_amount - carrier_cost_amount - own_fleet_cost_amount) AS NUMERIC) / SUM(billed_revenue_amount) END
```

La guarda de `HASONEVALUE` sustituye en Power BI a la agrupación por `currency_code` que hacen los charts de Superset.

### Costo por km (FI-08)

Fórmula canónica: costo logístico total (FI-04) sobre `Σ(billable_km)`. El estado es «por medir»: `core.fact_shipments` no tiene columna `billable_km` y `mart_commercial` no guarda kilómetros. La medida se deja declarada y vacía hasta que exista esa fuente; no se sustituye por la distancia de `dim_route`, que no es el kilómetro facturable.

```dax
Costo por km =
-- FI-08: costo logístico total / Σ(billable_km).
-- Denominador por medir: no existe billable_km en el modelo.
BLANK ()
```

### Deadhead % (OP-07)

Fórmula canónica: `Σ(empty_km) / Σ(total_km)`. En `core.fact_trips` el total recorrido es `distance_km` y `empty_km` es la parte de esa distancia sin carga (`03_data_dictionary.md`).

```dax
Deadhead % =
DIVIDE (
    SUM ( fact_trips[empty_km] ),
    SUM ( fact_trips[distance_km] )
)
```

### Otras equivalencias

| ID | KPI | Medida DAX propuesta | Estado |
|---|---|---|---|
| OP-02 | OTD % | `DIVIDE ( SUM ( mart_operations[on_time_shipments] ), SUM ( mart_operations[closed_shipments] ) )` | Equivale a `otd_pct` |
| OP-03 | In Full % | `DIVIDE ( SUM ( mart_operations[in_full_shipments] ), SUM ( mart_operations[closed_shipments] ) )` | Equivale a `in_full_pct` |
| FI-01 | Ingreso facturado | `SUM ( mart_commercial[billed_revenue_amount] )` con una sola moneda | Equivale a `billed_revenue` |
| FI-04 | Costo logístico total | `SUM ( mart_commercial[carrier_cost_amount] ) + SUM ( mart_commercial[own_fleet_cost_amount] )` | Equivale a `logistics_cost` |
| FI-05 | Margen bruto | `[Ingreso facturado] - [Costo logístico total]`, sin vaciar valores negativos | Equivale a `gross_margin` |
| DG-01 | DQ Score | `CALCULATE ( MAX ( mart_data_quality[value] ), mart_data_quality[is_latest_measurement] = TRUE (), mart_data_quality[rule_id] = "scorecard" )` | Equivale al gráfico «DQ Score de la última medición», que lee la fila sin agregar. Se muestra con `measured_on` y `rows_evaluated` |
| DG-03 | Frescura (min) | Sin medida | Por medir: `mart_governance` no expone `ingested_at` |
| DG-06 | Cobertura del catálogo % | Sin medida | Por medir: `mart_governance` no distingue tablas gold |

## 5. RLS propuesto

Tres roles, equivalentes a la separación que Superset aplica con roles y RLS:

| Rol de Power BI | Filtro DAX | Fuente del mapeo | Equivalente en Superset |
|---|---|---|---|
| `Carrier` | `fact_shipments[carrier_key] = LOOKUPVALUE ( user_carrier[carrier_key], user_carrier[username], USERPRINCIPALNAME () )`; en `mart_operations`, `mart_commercial`, `mart_governance`, `mart_data_quality` y `fact_trips`, `FALSE ()` | Tabla `user_carrier` (por medir: no existe en el warehouse) | Rol `Carrier_Externo` con la regla de `dashboards/superset/rls/carrier_external.yaml` |
| `Regional` | `dim_customer[region] = LOOKUPVALUE ( user_region[region], user_region[username], USERPRINCIPALNAME () )` | Tabla `user_region` (por medir: no existe en el warehouse) | Sin equivalente: Superset no filtra por región |
| `Admin` | Sin filtro | No aplica | `Admin` |

- Un usuario sin fila en la tabla de mapeo obtiene un valor vacío y no ve filas, el mismo criterio que la regla de Superset con un usuario desconocido.
- `Carrier` bloquea los marts porque no tienen `carrier_key`; su vista equivale al dashboard «Mi operación».
- En Superset el mapeo usuario→carrier es estático y está versionado en YAML; en Power BI tendría que vivir en una tabla del modelo o del warehouse.

## 6. Refresh incremental propuesto

Hoy no hay modelos incrementales en dbt: `core` y `marts` se materializan como tablas completas en cada `dbt build`, salvo `marts.mart_governance` y `marts.mart_data_quality`, que son vistas. La política de Power BI se plantea como equivalente futuro y sus ventanas quedan por medir hasta conocer volúmenes reales.

| Tabla | Columna de partición (`RangeStart`/`RangeEnd`) | Detección de cambios | Nota |
|---|---|---|---|
| `fact_shipments` | `pickup_date` | Por medir: el hecho no tiene columna de actualización | Un envío abierto puede cerrarse después de su `pickup_date`; la ventana de refresco tiene que cubrir ese cierre |
| `fact_trips` | `trip_date` | `ingested_at` | Única tabla propuesta con marca de ingesta |
| `mart_operations` | `pickup_date` | Por medir | Hereda los cierres tardíos de `fact_shipments` |
| `mart_commercial` | `month` | Por medir | Facturas, liquidaciones y costos llegan con su propia fecha de negocio; un mes ya cargado puede cambiar |
| `mart_governance` | `day` | Por medir | |
| `mart_data_quality` | Sin partición | Refresco completo | Al llegar una medición cambia `is_latest_measurement` en las filas anteriores |
| Dimensiones | Sin partición | Refresco completo | |

- Ventana de historial almacenado: por medir.
- Ventana de refresco de los periodos recientes: por medir.
- La equivalencia en el proyecto es la reconstrucción de dbt que dispara Airflow; si dbt adopta modelos incrementales, la ventana de Power BI se alinea con su predicado de `is_incremental()`.

## 7. Limitaciones

- No se ejecuta Power BI: no hay modelo `.pbip` ni `.pbit`, publicación, capturas ni pruebas en un motor DAX. Las medidas son ejemplos de equivalencia.
- No se publica ninguna cifra: todo resultado de las medidas queda por medir.
- Costo por km (FI-08) no tiene denominador en el modelo actual.
- DG-03 y DG-06 no tienen fuente en `marts`; las métricas de frescura y cobertura del catálogo que muestra Superset son propias del mart y no sustituyen a esos KPIs.
- No hay conversión de moneda; las medidas monetarias exigen una sola `currency_code` en contexto.
- El usuario de solo lectura del BI (`bi_reader`) lee hoy los marts y, de `core`, solo `fact_shipments`. Cargar `fact_trips` y las dimensiones exigiría un permiso de lectura adicional que este anexo no concede.
- Las tablas de mapeo de la RLS (`user_carrier`, `user_region`) no existen en el warehouse.
