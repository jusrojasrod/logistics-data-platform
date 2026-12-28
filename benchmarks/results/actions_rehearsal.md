# Ensayo de la plataforma en GitHub Actions — 2026-12-28

Medidas de una sola ejecución del workflow [`platform-rehearsal.yml`](../../.github/workflows/platform-rehearsal.yml), que arranca la plataforma desde cero en una máquina temporal y la destruye al terminar.

**Es un ensayo puntual, lanzado a mano. No es producción ni operación continua.** Nexora es una empresa ficticia y todos los datos son sintéticos. Los DAGs se registraron como ejecuciones `manual`, así que estas cifras no miden la tasa de éxito de las ejecuciones programadas, que sigue por medir.

| | |
|---|---|
| Fecha de las comprobaciones | 2026-12-28 20:42:14 UTC |
| Ejecución | [52377988425](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52377988425) |
| Commit | [`a8fe4039301c666921008883e91c755a4007a06a`](https://github.com/jusrojasrod/logistics-data-platform/commit/a8fe4039301c666921008883e91c755a4007a06a) |
| Máquina | `ubuntu-24.04`, imagen `20261129.29.1` |
| Datos | perfil `demo` |
| Navegador de las capturas | Chrome 158.0.8127.88 |

La suma de las fases, de `images` a `capture`, es de 20 min 57 s. No incluye la preparación de la máquina ni la subida de los artefactos.

## Lo que no sale bien

- **4 de 17 reglas de calidad no cumplen su umbral** y una no tiene datos.
- **dbt dejó 12 avisos,** sin errores.

Los datos sintéticos traen defectos a propósito, para probar estas comprobaciones.

| Regla | Valor | Umbral | Resultado | Filas evaluadas |
|---|---|---|---|---|
| DQ-004 · `carrier_id` existe en `dim_carrier` | 99.66 % | 100 % | no cumple | 49 600 |
| DQ-005 · `customer_id` existe en `dim_customer` | 99.66 % | 100 % | no cumple | 49 600 |
| DQ-007 · Volumen diario dentro de ±30 % de la mediana de 7 días | 67.23 % | 100 % | no cumple | 702 |
| DQ-014 · `tender_id` único y con respuesta o marca de expiración | 98.01 % | 100 % | no cumple | 74 356 |
| DQ-006c · Frescura streaming < 5 min | sin dato | 100 % | sin dato | 0 |

Los porcentajes están truncados a dos decimales. Las otras 12 reglas cumplen. **DQ Score: 80**, en una escala de 0 a 100, medido el 2026-12-28 sobre 815 916 filas.

**Tasa de rechazo: por medir.** Es la parte de las filas ingeridas que acaba en cuarentena. Mide la ingesta, no lo publicado, y no forma parte del DQ Score ([`06_quality_rules.md`](../../docs/06_quality_rules.md) §5.3).

| Aviso de dbt | Casos |
|---|---|
| `assert_carrier_performance_tender_response` | 1 484 |
| `assert_dimension_foreign_keys` | 333 |
| Costos de ERP sin envío válido (`stg_erp__shipment_costs_valid`) | 588 |
| Líneas de factura sin envío válido (`stg_erp__invoice_lines_valid`) | 800 |
| Liquidaciones sin envío válido (`stg_erp__carrier_settlements_valid`) | 198 |
| Incidencias sin envío en `fact_shipments` (`stg_tms__carrier_incidents_valid`) | 42 |
| Ofertas sin envío en `fact_shipments` (`stg_tms__carrier_tenders_valid`) | 597 |
| Tramos sin envío en `fact_shipments` (`stg_tms__shipment_legs_valid`) | 222 |
| Paradas sin envío en `fact_shipments` (`stg_tms__shipment_stops_valid`) | 1 220 |
| Eventos sin envío en `fact_shipments` (`stg_tms__shipment_events_valid`) | 3 982 |
| `fact_shipment_events` sin envío en `fact_shipments` | 3 982 |
| `bridge_shipment_trip` sin envío en `fact_shipments` | 222 |

## Recorrido de los datos

| DAG | Estado | Duración |
|---|---|---|
| `dag_ingest_batch` | `success` | 13.0 s |
| `dag_ingest_apis` | `success` | 13 min 48 s |
| `dag_build_marts` | `success` | 2 min 14 s |
| `dag_governance_quality` | `success` | 4.0 s |

dbt 1.12.8 ejecutó 432 elementos en 1 min 35 s: 324 `pass`, 96 `success` y 12 `warn`.

| Tabla | Filas |
|---|---|
| `core.fact_shipments` | 49 600 |
| `core.fact_shipment_events` | 502 535 |
| `core.fact_trips` | 23 130 |
| `core.fact_invoices` | 91 504 |
| `core.fact_shipment_costs` | 74 610 |
| `marts.mart_operations` | 49 487 |
| `marts.mart_commercial` | 59 335 |
| `marts.mart_governance` | 6 |

## Tiempo, disco y memoria

| Fase | Duración | Disco usado (pico) | Disco libre (mínimo) | Memoria del equipo (pico) |
|---|---|---|---|---|
| `images` | 69.2 s | 69.48 GB | 85.39 GB | 1879 MiB |
| `up` | 61.3 s | 69.99 GB | 84.89 GB | 3306 MiB |
| `seed` | 28.1 s | 70.70 GB | 84.17 GB | 3536 MiB |
| `ingest_batch` | 26.6 s | 71.19 GB | 83.68 GB | 3678 MiB |
| `ingest_apis` | 841.6 s | 71.22 GB | 83.65 GB | 3804 MiB |
| `build_marts` | 148.7 s | 72.94 GB | 81.93 GB | 4501 MiB |
| `governance` | 16.5 s | 72.37 GB | 82.50 GB | 4155 MiB |
| `superset` | 32.4 s | 72.38 GB | 82.50 GB | 4219 MiB |
| `checks` | 0.8 s | 72.38 GB | 82.50 GB | 3918 MiB |
| `capture` | 31.4 s | 72.44 GB | 82.44 GB | 4486 MiB |
| `page` | 0.2 s | 72.39 GB | 82.49 GB | 4065 MiB |

- **Disco que necesitó el ensayo: 8.68 GB,** el aumento máximo desde el inicio. Es el dato útil para saber si cabe.
- **El espacio libre no está garantizado.** Esta máquina tenía siempre más de 81 GB libres; la documentación de GitHub indica 14 GB. El disco usado incluye lo que la máquina ya traía.
- **Memoria:** el pico del equipo fue de 4501 MiB, en `build_marts`. No hubo procesos cortados por falta de memoria (`oom_kill 0`).

| Contenedor | Memoria (pico) | Fase del pico |
|---|---|---|
| `nexora-airflow-api` | 436 MiB | `governance` |
| `nexora-airflow-dag-processor` | 235 MiB | `seed` |
| `nexora-airflow-init` | 180 MiB | `up` |
| `nexora-airflow-scheduler` | 828 MiB | `build_marts` |
| `nexora-airflow-triggerer` | 229 MiB | `capture` |
| `nexora-mock-api` | 50 MiB | `ingest_apis` |
| `nexora-mongo` | 383 MiB | `capture` |
| `nexora-postgres` | 211 MiB | `build_marts` |
| `nexora-redis` | 7 MiB | `ingest_apis` |
| `nexora-superset` | 387 MiB | `superset` |
| `nexora-superset-beat` | 176 MiB | `build_marts` |
| `nexora-superset-worker` | 521 MiB | `build_marts` |

## Cómo se midió

- Una muestra por segundo durante cada fase, con [`phase.py`](../../scripts/rehearsal/phase.py).
- **Disco:** uso del sistema de archivos de Docker. **Memoria del equipo:** `MemTotal - MemAvailable`. **Memoria de cada contenedor:** campo `anon` de `memory.stat`.
- Los valores salen del resumen y de la página de esa ejecución. Es una sola muestra: otra puede dar cifras distintas.
- La búsqueda de las contraseñas del ensayo en los registros, el resumen, la página y las imágenes dio 0 coincidencias.

Cómo se lanza, se aprueba y se lee un fallo: [runbook, §2.2](../../docs/07_runbook.md#22-ensayo-en-github-actions).
