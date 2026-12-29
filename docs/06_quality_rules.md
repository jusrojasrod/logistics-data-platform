# Reglas de calidad

## 1. Dimensiones

| Dimensión | Pregunta |
|---|---|
| Completitud | ¿Faltan datos? |
| Unicidad | ¿Hay duplicados? |
| Validez | ¿Los valores cumplen formato y rango? |
| Consistencia | ¿Los datos concuerdan entre fuentes? |
| Frescura | ¿El dato está actualizado según su SLO? |
| Integridad referencial | ¿Las claves existen en las dimensiones? |
| Exactitud | ¿El dato refleja la realidad? |

## 2. Frescura por tier

| Tier | Datasets | Cadencia | SLO |
|---|---|---|---|
| T0 | Telemetría GPS | Continua | < 5 min (extensión) |
| T1 | APIs: clima, geocodificación, tasa de cambio, maestros | Horaria | < 2 h |
| T2 | TMS, ERP, CRM y hechos | Diaria | < 26 h |

Cada dataset declara `freshness_slo_minutes` en `meta.datasets`. Un dataset sin SLO no cuenta para el indicador de cumplimiento.

## 3. Reglas

| ID | Regla | Dimensión | Umbral | Acción |
|---|---|---|---|---|
| DQ-001 | `shipment_id` no nulo y único | Unicidad | 100 % | Cuarentena |
| DQ-002 | `delivered_at >= picked_up_at` | Consistencia | 100 % | Cuarentena |
| DQ-003 | `weight_kg` entre 0.1 y 40 000 | Validez | 99.5 % | Alerta |
| DQ-004 | `carrier_id` existe en `dim_carrier` | Integridad | 100 % | Inferido + alerta |
| DQ-005 | `customer_id` existe en `dim_customer` | Integridad | 100 % | Inferido + alerta |
| DQ-006a | Frescura batch < 26 h | Frescura | 100 % | Alerta |
| DQ-006b | Frescura API < 2 h | Frescura | 100 % | Alerta |
| DQ-006c | Frescura streaming < 5 min | Frescura | 100 % | Alerta |
| DQ-007 | Volumen diario dentro de ±30 % de la mediana de 7 días | Consistencia | 100 % | Alerta |
| DQ-008 | Campos esperados presentes en el JSON de API | Consistencia | 100 % | Bloqueo + alerta |
| DQ-009 | `invoice_line_id` único | Unicidad | 100 % | Deduplicar |
| DQ-010 | Moneda en el conjunto permitido | Validez | 100 % | Cuarentena |
| DQ-011 | `promised_delivery_ts` no nulo | Completitud | 99 % | Alerta |
| DQ-012 | PII no expuesta a roles no autorizados | Seguridad | 100 % | Bloqueo + alerta |
| DQ-013 | `settlement_line_id` único | Unicidad | 100 % | Deduplicar |
| DQ-014 | `tender_id` único y con respuesta o marca de expiración | Completitud | 100 % | Alerta |
| DQ-015 | Miembros inferidos con más de 7 días | Consistencia | 0 | Alerta |

### 3.1 Columnas evaluadas en envíos

- **DQ-003** se evalúa sobre `delivered_weight_kg` de `stg_tms__shipments_validated`, que es la `weight_kg` del catálogo: el peso entregado en kilogramos. Los nulos de envíos sin entrega no cuentan. La regla no cambia: sigue siendo una alerta (`dbt/tests/assert_delivered_weight_range.sql`, `severity: warn`), que avisa con cada envío fuera de rango y no entra en la partición válidos/cuarentena.
- **DQ-011** se evalúa como proporción de `promised_delivery_ts` no nulo en `stg_tms__shipments_validated` frente al umbral de 99 % (`dbt/tests/assert_promised_delivery_proportion.sql`, `severity: warn`). Los envíos con la fecha nula se conservan.

### 3.2 Evaluación automatizada

El DAG diario `dag_governance_quality` evalúa las 17 reglas de la tabla anterior con la conexión de `etl_writer`. Los umbrales, las acciones y la severidad se leen de `meta.dq_rules`, no del código. Las reglas que en dbt se comprueban sobre staging se evalúan aquí sobre su tabla equivalente de `core`, la capa publicada:

| Regla | Tabla evaluada | Observación |
|---|---|---|
| DQ-001, DQ-002, DQ-004, DQ-005, DQ-011 | `core.fact_shipments` | Porcentaje de filas que cumplen |
| DQ-003 | `core.fact_shipments` (`delivered_weight_kg`) | Porcentaje de pesos no nulos en rango |
| DQ-006a, DQ-006b | Tablas de `core` con `ingested_at` (§5.1) | Porcentaje de tablas dentro del SLO |
| DQ-006c | Sin fuente de streaming | Sin filas evaluadas; queda fuera de la media |
| DQ-007 | `raw.shipments` | Porcentaje de días con volumen dentro de ±30 % de la mediana de los 7 días anteriores, solo en días con 7 días previos |
| DQ-008 | `raw.api_items` | Porcentaje de filas sin marca de drift |
| DQ-009 | `core.fact_invoices` | Unicidad de `invoice_line_id` |
| DQ-010 | Las 7 tablas de `core` con `currency_code` | Porcentaje de filas con moneda permitida; `marts.mart_commercial` no se evalúa porque usa el marcador `UNKNOWN` |
| DQ-012 | `core.dim_driver` y columnas de `marts` | 100 si los cuatro campos PII llevan máscara y ninguna columna de `marts` tiene nombre de PII; 0 en otro caso |
| DQ-013 | `core.fact_carrier_settlements` | Unicidad de `settlement_line_id` |
| DQ-014 | `core.fact_carrier_tenders` | Porcentaje de ofertas únicas con respuesta o marca de expiración |
| DQ-015 | `core.dim_vehicle` y `core.dim_driver` | Número de inferidos con más de 7 días |

**DQ-012** está automatizada con el test dbt `assert_dq_012_pii_masked` (`dbt/tests/assert_dq_012_pii_masked.sql`). El test falla si alguno de los cuatro campos PII de `core.dim_driver` no contiene `***` ([`05_governance_policy.md`](05_governance_policy.md) §4.1) o si `marts` tiene una columna que, por patrón acotado (`phone`, `email`, `document`, `contact` como palabra del nombre) o por nombre explícito (`driver_name`, `customer_name`, `customer_contact_name`), sea PII. Su acción es «Bloqueo + alerta», alineada con `blocks_pipeline = true` en `meta.dq_rules`; el umbral de 100 % no cambia.

## 4. Separación de válidos e inválidos

Los tests de dbt marcan fallos, pero no separan filas. La separación se hace en staging:

```text
stg_<fuente>__<entidad>_validated
  ├── calcula dq_errors (array de rule_id) e is_valid
  ├── stg_<fuente>__<entidad>_valid   → where is_valid
  └── quarantine.<entidad>            → where not is_valid
```

Cada fila en cuarentena contiene:

| Columna | Contenido |
|---|---|
| `quarantine_id` | Identificador de la fila rechazada |
| `source_table` | Tabla de origen |
| `rule_id` | Regla incumplida |
| `reason` | Descripción legible |
| `payload` | Fila original en JSON |
| `detected_at` | Momento de detección |
| `run_id` | Ejecución que la produjo |
| `severity` | Alta, media o baja |

Invariante verificada por test: `raw = valid ∪ quarantine` por `run_id`, y la intersección es vacía.

## 5. DQ Score

```text
DQ Score = 0.25 * conformidad
         + 0.20 * completitud
         + 0.20 * unicidad
         + 0.15 * validez
         + 0.10 * integridad referencial
         + 0.10 * frescura
```

Los seis ponderadores son positivos y suman 1.00. La fórmula no se modifica fuera de este documento.

### 5.1 Ámbito

- Se mide sobre `core` y `marts`: refleja la calidad de lo publicado, no de lo ingerido.
- `raw`, `stg` y `quarantine` no entran en el cálculo. Ninguna regla que puntúa lee `raw` ni `meta`.
- Cada regla aporta 100 si cumple su umbral y 0 si no. Cada componente es la media de sus reglas evaluadas con filas; el DQ Score aplica los pesos anteriores y queda en escala 0–100.

| Componente | Reglas que puntúan |
|---|---|
| Conformidad | DQ-002, DQ-015 |
| Completitud | DQ-011, DQ-014 |
| Unicidad | DQ-001, DQ-009, DQ-013 |
| Validez | DQ-003, DQ-010 |
| Integridad referencial | DQ-004, DQ-005 |
| Frescura | DQ-006a, DQ-006b (DQ-006c sin fuente, fuera de la media) |

DQ-007, DQ-008 y DQ-012 no puntúan (§5.3 y §3.2).

**Frescura sobre `core`.** La frescura se mide sobre la capa publicada, no sobre `meta.datasets` ni `meta.api_runs`. En cada ejecución se toman de `information_schema.columns` las tablas de `core` con columna `ingested_at`, y para cada una se calcula `now() - max(ingested_at)`:

- **DQ-006a** (batch) evalúa las tablas de `core` con `ingested_at` cuyo nombre no empieza por `core_api__`, contra el SLO T2 de 26 h (1560 min, §2).
- **DQ-006b** (API) evalúa las tablas `core.core_api__*` contra el SLO de API de 2 h (120 min, §3).

Cada una observa el porcentaje de sus tablas dentro del SLO y registra como filas evaluadas el número de tablas.

### 5.2 Protocolo de línea base

1. La línea base se mide en las primeras dos semanas de datos publicados en `core` y `marts`.
2. Cada medición registra la fecha de medición (ISO 8601), el número de filas evaluadas y el artefacto de origen.
3. El objetivo se fija después, con datos, y se versiona en `meta.kpi_targets`.
4. No se publica un DQ Score sin fecha de medición y número de filas evaluadas.

### 5.3 Tasa de rechazo, separada

- La tasa de rechazo es `filas en cuarentena / filas ingeridas` y se calcula sobre la ingesta, no sobre lo publicado.
- Se reporta junto al DQ Score y por separado de él, con la cuarentena por regla y los eventos de cambio de esquema.
- La tasa de rechazo no forma parte de la fórmula del DQ Score ni lo corrige.
- **DQ-007** (volumen diario de `raw.shipments`) y **DQ-008** (campos esperados en `raw.api_items`) miden la ingesta, no lo publicado. Se reportan aquí, junto a la tasa de rechazo, y quedan fuera del DQ Score: cada ejecución deja su fila en `meta.dq_results` con `component` nulo y, si incumplen, su alerta en `meta.dq_alerts`, pero no entran en la media de ningún componente ni en las filas evaluadas del scorecard. DQ-008 conserva su acción «Bloqueo + alerta».

| Métrica | Valor | Umbral | Fecha | Filas evaluadas | Artefacto |
|---|---|---|---|---|---|
| Tasa de rechazo | por medir | — | — | — | — |
| DQ-007 | 67.2364672364672365 % (incumple; alerta en `meta.dq_alerts`) | 100 % | 2026-12-21 | 702 días (`raw.shipments`) | `dag_governance_quality` (`meta.dq_results`, ejecución `manual__2026-12-21T20:17:08.371046+00:00`) |
| DQ-008 | 100.0000000000000000 % (cumple) | 100 % | 2026-12-21 | 568722 (`raw.api_items`) | `dag_governance_quality` (`meta.dq_results`, ejecución `manual__2026-12-21T20:17:08.371046+00:00`) |

En DQ-007, «Filas evaluadas» cuenta días de `raw.shipments` con 7 días previos, no filas.

### 5.4 Resultados

| Métrica | Valor | Fecha | Filas evaluadas | Artefacto |
|---|---|---|---|---|
| DQ Score | 70.0000 | 2026-12-21 | 815916 | `dag_governance_quality` (`meta.dq_results`, fila `scorecard`, ejecución `manual__2026-12-21T20:17:08.371046+00:00`) |

Componentes de esa ejecución, copiados del log de la tarea `evaluate_quality` (cada regla aporta 100 si cumple su umbral y 0 si no; el componente es la media de sus reglas):

| Componente | Peso | Valor | Reglas que incumplen |
|---|---|---|---|
| `conformidad` | 0,25 | 100.0000 | — |
| `completitud` | 0,20 | 50.0000 | DQ-014 (98.0189897251062456 % sobre 100 %) |
| `unicidad` | 0,20 | 100.0000 | — |
| `validez` | 0,15 | 100.0000 | — |
| `integridad_referencial` | 0,10 | 0.0000 | DQ-004 (99.6653225806451613 %) y DQ-005 (99.6633064516129032 %), ambas sobre 100 % |
| `frescura` | 0,10 | 0.0000 | DQ-006a (0 de 9 tablas batch dentro de 1560 min) y DQ-006b (0 de 3 tablas `core_api__*` dentro de 120 min) |

La frescura en 0.0000 es un dato real de la fecha de medición: la última ingesta cargada en `core` era del 2026-12-13 (unos 12650 min antes para las tablas batch y 12626 min para las de API). DQ-006c no tiene tablas evaluadas (0 filas) y no aporta al componente. Consulta de origen del valor publicado: `select to_char(value, 'FM990.0000'), rows_evaluated, measured_on, artifact from meta.dq_results where rule_id = 'scorecard' and measured_on = date '2026-12-21' order by created_at desc limit 1`.

El DAG `dag_governance_quality` calcula el DQ Score y lo persiste en `meta.dq_results` como fila `rule_id = 'scorecard'`, con `dataset_name = 'core+marts'`, el valor en escala 0–100, la fecha de medición (`measured_on`) y las filas evaluadas de las reglas que puntúan. Los seis componentes no se guardan como filas propias: aparecen en la columna `component` de las filas de regla y en el log de la ejecución. El valor se publica aquí con punto decimal y cuatro decimales, copiado de esa fila; si no hay una fila copiada con valor, fecha y artefacto, el DQ Score se rotula **por medir**.

**Dónde se ve.** La última medición está en el dashboard «Calidad y gobierno» de Superset, con su día en UTC y sus filas evaluadas, junto a las reglas que no cumplen o no tienen dato. Los gráficos leen la vista `marts.mart_data_quality` ([`03_data_dictionary.md`](03_data_dictionary.md) §10.7), que no recalcula nada.

**Si se repite una medición:**

- Una ejecución nueva añade sus filas y conserva las anteriores. El dashboard muestra la más reciente, aunque sea del mismo día.
- Si se repite con el mismo `run_id`, los valores nuevos reemplazan a los anteriores en `meta.dq_results`. Las alertas de la hora anterior siguen en `meta.dq_alerts`, pero ya no cuentan para el resultado.

## 6. Umbrales y alertas

- Los umbrales viven en `meta.dq_rules`, versionados en la semilla `dbt/seeds/dq_rules.csv` y cargados con `dbt seed`; cada regla declara umbral, unidad, severidad, acción, componente del score y si bloquea el pipeline.
- Una regla sin umbral declarado no se ejecuta.
- Cada regla que incumple su umbral deja una fila en `meta.dq_alerts` con dataset, regla, valor observado, umbral, severidad, acción y ejecución (`run_id`).
- Solo las reglas con `blocks_pipeline = true` (DQ-008 y DQ-012) hacen fallar el DAG; el resto deja su alerta y la ejecución continúa. Los resultados y las alertas se confirman antes del fallo. El callback de fallo registra `DQ_ALERT_CALLBACK <run_id>` en el log de Airflow y marca `notified_at` en las alertas de esa ejecución.
- El triage de alertas está en [`07_runbook.md`](07_runbook.md) §5.
- Ningún umbral se ajusta para que pase una regla; se ajusta porque cambió el negocio.
