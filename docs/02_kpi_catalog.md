# Catálogo de KPIs

Cada indicador se define una vez y se calcula igual en todos los consumos.

**Estado:** un indicador está **por medir** hasta que exista una ejecución completa que lo respalde. La columna «Estado» solo cambia a `medido` cuando hay fecha, valor y artefacto; los valores medidos se registran en §4.2.

Cada indicador declara diez campos:

| Campo | Contenido |
|---|---|
| ID | Identificador estable; no se renumera |
| Indicador | Nombre corto |
| Definición | Qué mide, en lenguaje de negocio |
| Fórmula | Fórmula canónica; `Σ` suma sobre el grano indicado |
| Grano | Nivel al que se evalúa la fórmula |
| Fuente | Tabla de `core`, `meta` o `quarantine` que aporta los datos |
| Dimensión | Ejes de análisis admitidos (ver §5) |
| Dueño | Rol de gobierno responsable de la definición (ver `05_governance_policy.md`) |
| Estado | `por medir` o `medido`; `medido` exige fecha, valor y artefacto |
| Enlace dbt | Modelo dbt que contiene la fuente o el agregado; no implica que el indicador ya esté calculado |

**Regla de nulos:** si el denominador es 0, el KPI es `NULL`, nunca 0. En el dashboard se muestra «sin datos».

## 1. Operación

| ID | Indicador | Definición | Fórmula | Grano | Fuente | Dimensión | Dueño | Estado | Enlace dbt |
|---|---|---|---|---|---|---|---|---|---|
| OP-01 | OTIF % | Envíos cerrados entregados a tiempo y completos sobre envíos cerrados | `Σ(otif_flag) / Σ(closed_flag)` | Envío | `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio | Data Owner de Operaciones | medido | [`mart_operations`](../dbt/models/marts/operations/mart_operations.sql), [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql) |
| OP-02 | OTD % | Envíos cerrados entregados a tiempo sobre envíos cerrados | `Σ(on_time_flag) / Σ(closed_flag)` | Envío | `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio | Data Owner de Operaciones | por medir | [`mart_operations`](../dbt/models/marts/operations/mart_operations.sql), [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql) |
| OP-03 | In Full % | Envíos cerrados entregados completos sobre envíos cerrados | `Σ(in_full_flag) / Σ(closed_flag)` | Envío | `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio | Data Owner de Operaciones | por medir | [`mart_operations`](../dbt/models/marts/operations/mart_operations.sql), [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql) |
| OP-04 | Tiempo de tránsito (h) | Horas promedio entre la recogida y la entrega | `avg(epoch(delivered_at - picked_up_at) / 3600)` con ambas fechas no nulas | Envío | `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio | Data Owner de Operaciones | por medir | [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql) |
| OP-05 | Minutos de retraso | Minutos promedio, con signo, entre la entrega real y la prometida | `avg(epoch(actual_delivery_ts - promised_delivery_ts) / 60)` con signo; reportar también p90 | Envío | `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio | Data Owner de Operaciones | por medir | [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql) |
| OP-06 | Recogida a tiempo % | Envíos recogidos dentro de la ventana comprometida sobre el total | `Σ(pickup_on_time_flag) / count(*)` | Envío | `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio | Data Owner de Operaciones | por medir | [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql) |
| OP-07 | Deadhead de flota % | Kilómetros en vacío sobre kilómetros totales de la flota | `Σ(empty_km) / Σ(total_km)` | Viaje | `fact_trips` | Fecha, vehículo, carrier y modelo de ejecución | Data Owner de Operaciones | por medir | [`fact_trips`](../dbt/models/core/facts/fact_trips.sql) |
| OP-08 | Deadhead imputado % | Kilómetros en vacío imputados a cada envío sobre sus kilómetros cargados más los imputados | `Σ(empty_km_allocated) / (Σ(loaded_km) + Σ(empty_km_allocated))` | Envío × tramo | `bridge_shipment_trip` | Fecha, cliente, ruta, vehículo | Data Owner de Operaciones | por medir | [`bridge_shipment_trip`](../dbt/models/core/bridge/bridge_shipment_trip.sql) |
| OP-09 | Rendimiento de combustible (km/gal) | Kilómetros recorridos por galón consumido | `Σ(distance_km) / Σ(gallons)` | Viaje / transacción | `fact_trips`, `fact_fuel_transactions` | Fecha, vehículo | Data Owner de Operaciones | por medir | [`fact_trips`](../dbt/models/core/facts/fact_trips.sql), [`fact_fuel_transactions`](../dbt/models/core/facts/fact_fuel_transactions.sql) |
| OP-10 | Utilización de flota % | Peso transportado sobre capacidad disponible de los viajes | `Σ(weight_kg) / Σ(capacity_kg_available)` | Viaje | `fact_trips` | Fecha, vehículo, ruta | Data Owner de Operaciones | por medir | [`fact_trips`](../dbt/models/core/facts/fact_trips.sql) |

## 2. Finanzas

| ID | Indicador | Definición | Fórmula | Grano | Fuente | Dimensión | Dueño | Estado | Enlace dbt |
|---|---|---|---|---|---|---|---|---|---|
| FI-01 | Ingreso facturado | Ingreso de las facturas emitidas o pagadas, neto de notas crédito | `Σ(billed_revenue_amount)` con `invoice_status in ('issued','paid')`; las notas crédito restan | Línea de factura | `fact_invoices` | Fecha, cliente, ruta, tipo de servicio, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), [`fact_invoices`](../dbt/models/core/facts/fact_invoices.sql) |
| FI-02 | Costo carrier | Monto pagadero a carriers terceros, neto de deducciones | `Σ(payable_amount - deduction_amount)` | Línea de liquidación | `fact_carrier_settlements` | Fecha, cliente, ruta, carrier, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), [`fact_carrier_settlements`](../dbt/models/core/facts/fact_carrier_settlements.sql) |
| FI-03 | Costo de flota propia | Costos imputados a envíos ejecutados con flota propia | `Σ(cost_amount)`, desglosable por `cost_component_key` | Envío × componente | `fact_shipment_costs` | Fecha, cliente, ruta, componente de costo, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), [`fact_shipment_costs`](../dbt/models/core/facts/fact_shipment_costs.sql) |
| FI-04 | Costo logístico total | Costo de ejecutar los envíos, sea con carrier o con flota propia | `costo carrier + costo flota propia` (FI-02 + FI-03) | Envío / mes | FI-02, FI-03 | Fecha, cliente, ruta, carrier y modelo de ejecución, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql) |
| FI-05 | Margen bruto | Ingreso facturado menos costo logístico total | `ingreso facturado - costo logístico total` (FI-01 - FI-04) | Cliente / ruta / mes | FI-01, FI-04 | Fecha, cliente y segmento, ruta y región, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql) |
| FI-06 | Margen bruto % | Margen bruto como proporción del ingreso facturado | `margen bruto / ingreso facturado`; `NULL` si ingreso ≤ 0 | Cliente / ruta / mes | FI-05 | Fecha, cliente y segmento, ruta y región, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql) |
| FI-07 | Costo por envío | Costo logístico total promedio por envío distinto | `costo logístico total / count(distinct shipment_id)` | Envío | FI-04 | Fecha, cliente, ruta, carrier, tipo de servicio, moneda | Data Owner de Finanzas | medido | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql) |
| FI-08 | Costo por km | Costo logístico total por kilómetro facturable | `costo logístico total / Σ(billable_km)` | Envío | FI-04, `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql) |
| FI-09 | Costo por kg | Costo logístico total por kilogramo transportado | `costo logístico total / Σ(weight_kg)` | Envío | FI-04, `fact_shipments` | Fecha, cliente, ruta, carrier, tipo de servicio, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql) |
| FI-10 | Exactitud de factura % | Cercanía entre lo facturado y la tarifa pactada | `100 × (1 - abs(billed_revenue_amount - tariff_amount) / tariff_amount)`, promedio ponderado, solo `tariff_amount > 0` | Línea de factura | `fact_invoices` | Fecha, cliente, ruta, tipo de servicio, moneda | Data Owner de Finanzas | por medir | [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), [`fact_invoices`](../dbt/models/core/facts/fact_invoices.sql) |
| FI-11 | DSO (días) | Días promedio entre la emisión y el pago de las facturas pagadas | `avg(paid_date - invoice_date)` solo facturas pagadas | Cliente / mes | `fact_invoices` | Fecha, cliente y segmento | Data Owner de Finanzas | por medir | [`fact_invoices`](../dbt/models/core/facts/fact_invoices.sql) |

**Regla de no duplicación:** un envío se ejecuta con flota propia o con carrier tercero. Nunca se suman ambos costos para el mismo envío.

**Moneda:** los montos se agregan en la moneda de su fuente (`currency_code`); no se suman monedas distintas sin conversión.

## 3. Carriers

```text
Score = 0.35 * OTIF + 0.20 * Índice de costo + 0.15 * Recogida a tiempo
      + 0.10 * Aceptación + 0.10 * Tasa de daños + 0.10 * Exactitud de factura
```

Los seis pesos viven versionados en `meta.kpi_targets` (columnas `component`, `weight`, `version`), materializada desde el seed [`kpi_targets.csv`](../dbt/seeds/kpi_targets.csv). La versión vigente es la 1. Los pesos nunca se escriben en el código de los dashboards; se leen de esa tabla. No hay objetivos numéricos ni umbrales definidos para el scorecard.

| Componente | Clave en `meta.kpi_targets` | Fuente | Normalización |
|---|---|---|---|
| OTIF | `otif` | `fact_shipments` | porcentaje directo |
| Índice de costo | `cost_index` | `fact_carrier_settlements` | `100 * benchmark / costo`, acotado a 0–100 |
| Recogida a tiempo | `pickup_on_time` | `fact_shipments` | porcentaje directo |
| Aceptación | `acceptance` | `fact_carrier_tenders` | `aceptados / ofertados * 100` |
| Tasa de daños | `damage_rate` | `fact_carrier_incidents` | `100 - min(100, 1000 * incidencias_con_daño / envíos)` |
| Exactitud de factura | `invoice_accuracy` | `fact_invoices`, `fact_carrier_settlements` | `100 * (1 - abs(facturado - tarifa) / tarifa)` |

Dueño del scorecard: Data Owner de Operaciones. Estado: por medir.

## 4. Datos y gobierno

| ID | Indicador | Definición | Fórmula | Grano | Fuente | Dimensión | Dueño | Estado | Enlace dbt |
|---|---|---|---|---|---|---|---|---|---|
| DG-01 | DQ Score | Puntaje ponderado de calidad sobre lo publicado en `core` y `marts` | `0.25×conformidad + 0.20×completitud + 0.20×unicidad + 0.15×validez + 0.10×integridad + 0.10×frescura` | Dataset publicado en `core`/`marts` | `meta.dq_results`, fila de scorecard | Fecha, dataset, capa | Data Steward de Datos y gobierno | medido | [`mart_data_quality`](../dbt/models/marts/governance/mart_data_quality.sql): lo publica; lo calcula y persiste el DAG `dag_governance_quality` (§4.1) |
| DG-02 | Tasa de rechazo | Proporción de filas ingeridas enviadas a cuarentena | `filas en cuarentena / filas ingeridas` | Dataset | `quarantine` | Fecha, dataset, sistema origen | Data Steward de Datos y gobierno | por medir | [`quarantine`](../dbt/models/quarantine/) |
| DG-03 | Frescura (min) | Minutos transcurridos desde la última ingesta de cada dataset | `now() - max(ingested_at)` por dataset | Dataset | `meta.datasets` | Fecha, dataset, sistema origen | Data Steward de Datos y gobierno | por medir | [`mart_governance`](../dbt/models/marts/governance/mart_governance.sql) |
| DG-04 | Cumplimiento de frescura % | Datasets dentro de su objetivo de frescura sobre los que tienen objetivo | `datasets dentro de SLO / datasets con SLO` | Dataset con SLO | `meta.datasets` | Fecha, dataset, sistema origen | Data Steward de Datos y gobierno | por medir | [`mart_governance`](../dbt/models/marts/governance/mart_governance.sql) |
| DG-05 | Tasa de éxito del pipeline % | Ejecuciones de DAG exitosas sobre ejecuciones de DAG totales | `runs exitosos / runs totales` | Ejecución de DAG | `meta.pipeline_runs` | Fecha, DAG | Data Steward de Datos y gobierno | por medir | Sin modelo dbt: lo registran los callbacks de DAG en `meta.pipeline_runs` |
| DG-06 | Cobertura del catálogo % | Tablas gold documentadas sobre tablas gold | `tablas gold con descripción no vacía / tablas gold`; tablas gold = tablas de `core` y `marts` | Tabla gold | `meta.catalog_tables` | Fecha, capa | Data Steward de Datos y gobierno | medido | Sin modelo dbt: el catálogo lo materializa el DAG `dag_governance_quality` (§4.1) |

### 4.1 Estado y evidencia

De los indicadores de gobierno, `DG-01` y `DG-06` tienen una medición con fecha, valor y artefacto; `DG-02` a `DG-05` siguen **por medir**. También están medidos `OP-01` y `FI-07`. Los cuatro valores están en §4.2. La tabla indica de dónde sale la evidencia que permite pasar cada indicador de gobierno a `medido`.

| ID | Estado | Evidencia que exige `medido` | Artefacto |
|---|---|---|---|
| `DG-01` | medido | Fila `rule_id = 'scorecard'` de `meta.dq_results` con `value` (escala 0–100), `measured_on` y `rows_evaluated`; las reglas y sus pesos viven en `meta.dq_rules` y el detalle en [`06_quality_rules.md`](06_quality_rules.md) §5 | DAG `dag_governance_quality` (diario) |
| `DG-02` | por medir | Filas en `quarantine` sobre filas ingeridas por dataset y fecha; se reporta junto al DQ Score y fuera de él ([`06_quality_rules.md`](06_quality_rules.md) §5.3) | Sin cálculo persistido |
| `DG-03` | por medir | Minutos desde la última ingesta por dataset en `marts.mart_governance` | `dbt build` de `mart_governance` |
| `DG-04` | por medir | Datasets dentro de `freshness_slo_minutes` sobre datasets con SLO en `marts.mart_governance` | `dbt build` de `mart_governance` |
| `DG-05` | por medir | Ejecuciones con estado `success` sobre el total de `meta.pipeline_runs` (una fila por ejecución de DAG): `select to_char(100.0 * count(*) filter (where state = 'success') / nullif(count(*), 0), 'FM990.0'), count(*) from meta.pipeline_runs`. Las ejecuciones registradas hasta ahora son pruebas manuales, con un fallo forzado, y no representan la operación programada | Callbacks de DAG de `nexora.governance.pipeline_runs` |
| `DG-06` | medido | Proporción de filas de `meta.catalog_tables` con `description` no vacía; el denominador son las tablas de `core` y `marts` que el catálogo registra (`table_schema in ('core','marts')`) | DAG `dag_governance_quality` (diario) |

El catálogo técnico vive en `meta.catalog_tables` y `meta.catalog_columns`, y el linaje en `meta.lineage` y `meta.business_lineage`; los cuatro se reemplazan en cada ejecución de `dag_governance_quality`. El valor de un indicador `DG` se copia a este catálogo solo desde las tablas de `meta`, con su fecha de medición y su artefacto. `OP-01` y `FI-07` salen de consultas a `core` y `marts` en un ensayo de GitHub Actions, y su artefacto es [`data_story.md`](../benchmarks/results/data_story.md).

### 4.2 Valores medidos

`DG-01` y `DG-06` se copiaron de la ejecución manual `manual__2026-12-21T20:17:08.371046+00:00` de `dag_governance_quality`, con los umbrales vigentes de `meta.dq_rules`. `OP-01` y `FI-07`, del ensayo del 2026-12-29 en GitHub Actions ([ejecución 52562644799](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52562644799)), con datos sintéticos. Un valor nuevo reemplaza a estos solo con su propia fecha, filas evaluadas y artefacto.

| ID | Valor | Fecha de medición | Filas evaluadas | Artefacto | Consulta de origen |
|---|---|---|---|---|---|
| `DG-01` | 70.0000 (escala 0–100) | 2026-12-21 | 815916 (suma de las reglas que puntúan) | DAG `dag_governance_quality`, fila `scorecard` de `meta.dq_results` | `select to_char(value, 'FM990.0000'), rows_evaluated, measured_on from meta.dq_results where rule_id = 'scorecard' and measured_on = date '2026-12-21' order by created_at desc limit 1` |
| `DG-06` | 100.0 % (24 de 24 tablas con descripción) | 2026-12-21 | 24 (tablas de `core` y `marts` en `meta.catalog_tables`) | DAG `dag_governance_quality`, `meta.catalog_tables` | `select to_char(100.0 * count(*) filter (where description is not null and trim(description) <> '') / count(*), 'FM990.0'), count(*) from meta.catalog_tables` |
| `OP-01` | 71.01 % (35104 de 49432 envíos cerrados) | 2026-12-29 | 49432 (envíos cerrados, recogidos del 2024-12-01 al 2026-11-09) | [`data_story.md`](../benchmarks/results/data_story.md), ejecución 52562644799 | `select count(*) filter (where otif_flag), count(*) filter (where closed_flag) from core.fact_shipments` |
| `FI-07` | 2114614.04 COP por envío | 2026-12-29 | 42214 (envíos con costo o facturación en COP, de 2025-01 a 2026-09) | [`data_story.md`](../benchmarks/results/data_story.md), ejecución 52562644799 | `select sum(carrier_cost_amount + own_fleet_cost_amount), sum(shipment_count) from marts.mart_commercial where currency_code = 'COP' and month between '2025-01-01' and '2026-09-01'` |

En `FI-07`, el costo es el registrado en esos meses y los envíos, los recogidos en ellos: no son exactamente los mismos.

El DQ Score de 70.0000 incluye el componente de frescura en 0.0000: en la fecha de medición la última ingesta cargada en `core` era del 2026-12-13, fuera de los SLO de 1560 min (batch) y 120 min (API). El desglose por componente está en [`06_quality_rules.md`](06_quality_rules.md) §5.4.

## 5. Dimensiones de análisis

Fecha · cliente y segmento · carrier y modelo de ejecución · ruta y región · tipo de servicio · vehículo · componente de costo · estado del envío y tipo de novedad.

## 6. Reglas de publicación

1. Un indicador sin fuente declarada no se publica.
2. Un indicador sin grano declarado no se publica.
3. Un valor sin fecha de medición y artefacto se rotula **por medir**.
4. Cambiar una fórmula exige actualizar este catálogo y el modelo que la calcula en el mismo cambio.
