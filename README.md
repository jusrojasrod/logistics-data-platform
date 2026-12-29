# Nexora Data Platform

Plataforma de analítica y gobierno de datos para una operación logística: ingesta de fuentes transaccionales y APIs, un data warehouse dimensional, indicadores de negocio, dashboards y controles de calidad y gobierno.

**Español** · [English](docs/README.en.md)

[![ci](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml)
[![structure-guard](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml)
[![Licencia MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1.svg)
![dbt-core 1.x](https://img.shields.io/badge/dbt--core-1.x-FF694B.svg)
![Airflow 3.4](https://img.shields.io/badge/Airflow-3.4-017CEE.svg)
![Superset 6](https://img.shields.io/badge/Superset-6-20A6C9.svg)

> **Aviso:** Nexora Logística es una empresa ficticia creada para este proyecto. Todos los datos son sintéticos. No se utiliza información de empresas ni de personas reales.

**[Ver qué dicen los datos](https://jusrojasrod.github.io/logistics-data-platform/)**: una página con la historia de los datos y otra con la prueba técnica, de un ensayo puntual con datos sintéticos. No es un servicio en marcha.

![Dashboard «Operación» en Superset: tres líneas mensuales de OTIF, OTD e In Full, y barras de OTIF por cliente y por ruta con los 20 valores más altos](docs/assets/screenshots/operations_overview.png)

*Dashboard «Operación» en Superset. Captura del ensayo del 2026-12-28, con datos sintéticos.*

## Problema

La operación de Nexora Logística combina flota propia y transportadores terceros. La información vive dispersa en un TMS, un ERP, un CRM, archivos de Excel y APIs externas. Los reportes se arman a mano, cada área define sus indicadores a su manera y nadie puede decir qué tan confiable es un dato ni de dónde viene.

La plataforma resuelve tres cosas:

1. **Un solo número.** Cada indicador se define una vez y se calcula igual en todas partes.
2. **Trazabilidad.** Cada fila se puede seguir desde la fuente hasta el dashboard.
3. **Confianza medible.** La calidad y la frescura se monitorean, no se suponen.

## Arquitectura

```mermaid
flowchart LR
    subgraph Fuentes
        TMS["TMS (PostgreSQL, esquema tms)"]
        ERP["ERP (CSV)"]
        CRM["CRM (CSV)"]
        API["API TMS y APIs externas (simuladas)"]
    end
    subgraph Ingesta
        BATCH["Batch: watermark y registro por hash"]
        CLIENT["Cliente API"]
        MONGO[("MongoDB: payloads crudos")]
    end
    subgraph Warehouse["PostgreSQL"]
        RAW[("raw")]
        STG["stg"]
        QUA["quarantine"]
        CORE["core"]
        MARTS["marts: operación, comercial, gobierno y calidad"]
        META["meta"]
    end
    TMS & ERP & CRM --> BATCH
    API --> CLIENT --> MONGO --> RAW
    BATCH --> RAW & META
    AIRFLOW{{"Airflow"}} --> BATCH & CLIENT & DBT
    RAW --> STG --> CORE --> MARTS --> SUPERSET["Superset: roles y RLS"]
    META --> MARTS
    STG --> QUA
    DBT{{"dbt"}} --> STG & CORE & MARTS
    GPS["Telemetría GPS"] -.-> RP["Streaming con Redpanda"] -.-> RAW
    MARTS -.-> PBI["Power BI"]
```

Las líneas continuas funcionan hoy; las punteadas son extensiones que todavía no están en `main`; de Power BI solo hay un [anexo documental](docs/08_powerbi_mapping.md). Las capas y sus contratos están descritos en [`docs/04_architecture.md`](docs/04_architecture.md).

### Stack

| Componente | Herramienta |
|---|---|
| Base relacional y warehouse | PostgreSQL 16 |
| Documentos y telemetría | MongoDB 7 |
| Transformación | dbt-core |
| Orquestación | Apache Airflow 3.4 |
| BI | Apache Superset 6 |
| Streaming (extensión, no incluida en `main`) | Redpanda |
| Contenedores | Docker Compose |

## Qué hace hoy

- **Entorno local.** Docker Compose con PostgreSQL, MongoDB y Airflow, con healthchecks ([`docker-compose.yml`](docker-compose.yml)), y un perfil de BI con Superset y Redis ([`docker-compose.bi.yml`](docker-compose.bi.yml)). Esquemas `tms`, `raw`, `stg`, `quarantine`, `core`, `marts` y `meta`, con roles separados para publicar, cargar y leer ([`infra/postgres/init`](infra/postgres/init)).
- **Generador sintético.** Perfiles `demo` (50 000 envíos), `local` (200 000) y `benchmark` (2 000 000) para el TMS, el ERP y el CRM ([`cli.py`](src/nexora/generators/cli.py)); inyecta defectos registrados en un manifiesto ([`defects.py`](src/nexora/generators/defects.py)) y separa cerca del 3 % de las filas de ERP y CRM como archivos tardíos ([`late_files.py`](src/nexora/generators/late_files.py)).
- **Ingesta batch.** Extracción incremental de `tms` a `raw` por watermark de cada tabla ([`watermark.py`](src/nexora/ingestion/batch/watermark.py)) y carga de los archivos ERP y CRM con registro por hash, primero la carpeta principal y después los tardíos ([`loaders.py`](src/nexora/ingestion/batch/loaders.py)). Repetir una ingesta sin cambios no inserta filas y `raw` es append-only. El DAG diario [`dag_ingest_batch`](airflow/dags/dag_ingest_batch.py), pausado al crearse, ejecuta las dos vías.
- **Ingesta de APIs.** API TMS simulada con token Bearer, paginación, fallos y cambios de esquema deterministas ([`app.py`](src/nexora/generators/api/app.py)); cliente HTTP con reintentos, backoff, `Retry-After` y límite de tasa ([`client.py`](src/nexora/ingestion/api/client.py)); detección de cambios de esquema que bloquea la ejecución ([`drift.py`](src/nexora/ingestion/api/drift.py)); aterrizaje del payload crudo en MongoDB ([`landing.py`](src/nexora/ingestion/api/landing.py)) y DAG horario [`dag_ingest_apis`](airflow/dags/dag_ingest_apis.py), pausado al crearse. dbt tipa los recursos en [`staging/api`](dbt/models/staging/api) y publica los elementos válidos en `core_api__*` ([`core_api__shipments.sql`](dbt/models/core/api/core_api__shipments.sql)).
- **Staging y cuarentena.** Los dominios TMS, ERP y API tipan, deduplican y validan en staging ([`stg_tms__shipments_validated.sql`](dbt/models/staging/tms/stg_tms__shipments_validated.sql)) y separan las filas rechazadas en `quarantine`, con regla y motivo ([`quarantine/shipments.sql`](dbt/models/quarantine/shipments.sql)).
- **Core de envíos.** Dimensiones de cliente, carrier, ruta, tipo de servicio y fecha, y el hecho [`fact_shipments`](dbt/models/core/facts/fact_shipments.sql), con una fila por envío.
- **Core operativo.** Dimensiones SCD2 con miembro inferido [`dim_vehicle`](dbt/models/core/dimensions/dim_vehicle.sql) y [`dim_driver`](dbt/models/core/dimensions/dim_driver.sql); hechos de viajes ([`fact_trips`](dbt/models/core/facts/fact_trips.sql)), eventos de envío ([`fact_shipment_events`](dbt/models/core/facts/fact_shipment_events.sql)) y combustible ([`fact_fuel_transactions`](dbt/models/core/facts/fact_fuel_transactions.sql)); tabla puente envío–viaje que reparte los kilómetros en vacío del viaje por peso o volumen por kilómetro cargado, o en partes iguales ([`bridge_shipment_trip`](dbt/models/core/bridge/bridge_shipment_trip.sql)).
- **Core financiero.** Tarifas SCD2 ([`dim_tariff`](dbt/models/core/dimensions/dim_tariff.sql)); facturación por línea de factura con su pago ([`fact_invoices`](dbt/models/core/facts/fact_invoices.sql)), liquidaciones a carriers ([`fact_carrier_settlements`](dbt/models/core/facts/fact_carrier_settlements.sql)) y costos por envío y componente ([`fact_shipment_costs`](dbt/models/core/facts/fact_shipment_costs.sql)), con los montos en su moneda original.
- **Incidencias y ofertas.** Hechos de incidencias de carriers ([`fact_carrier_incidents`](dbt/models/core/facts/fact_carrier_incidents.sql)) y de ofertas de carga con su respuesta ([`fact_carrier_tenders`](dbt/models/core/facts/fact_carrier_tenders.sql)), ligados a `fact_shipments` y `dim_carrier`.
- **Cuatro marts.** [`mart_operations`](dbt/models/marts/operations/mart_operations.sql), diario, con los conteos de OTIF, OTD e In Full; [`mart_commercial`](dbt/models/marts/commercial/mart_commercial.sql), mensual y por moneda, sin convertir, con ingresos, costos y sus conteos; [`mart_governance`](dbt/models/marts/governance/mart_governance.sql), con la frescura, la documentación y las ejecuciones de los datasets de la API; y [`mart_data_quality`](dbt/models/marts/governance/mart_data_quality.sql), con las mediciones de calidad y el resultado de cada regla. Cuatro tests de dbt los concilian con sus fuentes ([operación](dbt/tests/assert_mart_reconciles_fact_shipments.sql), [comercial](dbt/tests/assert_mart_commercial_reconciles.sql), [gobierno](dbt/tests/assert_mart_governance_reconciles.sql), [calidad](dbt/tests/assert_mart_data_quality_matches_results.sql)).
- **Construcción diaria.** [`dag_build_marts`](airflow/dags/dag_build_marts.py) construye y prueba todo el proyecto de dbt con un único `dbt build`, programado a las 03:30.
- **Gobierno y calidad.** [`dag_governance_quality`](airflow/dags/dag_governance_quality.py), programado a las 04:00, escribe en `meta` el catálogo, el linaje técnico y de negocio, el resultado de 17 reglas de calidad, el DQ Score y las alertas. Los datos personales de conductores se publican enmascarados ([`dim_driver`](dbt/models/core/dimensions/dim_driver.sql)) y la [matriz de accesos](docs/05_governance_policy.md#6-matriz-de-accesos) se comprueba con [`check_access_matrix.py`](scripts/check_access_matrix.py).
- **Archivo y respaldos.** [`dag_archive_raw`](airflow/dags/dag_archive_raw.py) exporta cada mes a Parquet las particiones de `raw` de más de seis meses, sin borrar filas. [`dag_backup_postgres`](airflow/dags/dag_backup_postgres.py) vuelca cada semana las tres bases en una carpeta local, con manifiestos, y conserva 30 días. Las dos vías tienen una restauración de prueba ([runbook, §5.2](docs/07_runbook.md#52-restauración-de-prueba) y [§6.4](docs/07_runbook.md#64-restauración-de-prueba)).
- **Siete DAGs.** Los seis anteriores nacen pausados y dejan un registro de cada ejecución en `meta.pipeline_runs`; el séptimo, [`dag_smoke`](airflow/dags/dag_smoke.py), solo comprueba el entorno.
- **BI.** Cuatro dashboards en Superset con 21 gráficos: [«Operación»](dashboards/superset/dashboards/operations_overview.yaml), [«Comercial y rentabilidad»](dashboards/superset/dashboards/commercial_profitability.yaml), [«Calidad y gobierno»](dashboards/superset/dashboards/data_quality.yaml) y [«Mi operación»](dashboards/superset/dashboards/my_operations.yaml). [Cinco roles](dashboards/superset/roles.yaml) deciden quién ve cada uno, y [una regla RLS](dashboards/superset/rls/carrier_external.yaml) limita a cada carrier a sus propios envíos. Todo está versionado en YAML, se importa con `make import-superset` ([`import_superset.sh`](scripts/import_superset.sh)) y lee por una conexión de solo lectura. «Calidad y gobierno» muestra el DQ Score de la última medición, con su día y sus filas evaluadas, y las reglas que no cumplen o no tienen dato.
- **CI y estructura.** GitHub Actions ejecuta ruff, black, pytest, `dbt parse` y la verificación de estructura ([`ci.yml`](.github/workflows/ci.yml)); un segundo workflow ([`structure-guard.yml`](.github/workflows/structure-guard.yml)) aplica la allowlist de rutas de [`verify_structure.py`](scripts/verify_structure.py). sqlfluff corre en local con `make lint` y en pre-commit.
- **Ensayo en GitHub Actions.** El workflow [`platform-rehearsal.yml`](.github/workflows/platform-rehearsal.yml), que solo se lanza a mano, levanta la plataforma desde cero en una máquina temporal, ejecuta con Airflow la ingesta, dbt y la medición de calidad, y prepara dos páginas estáticas: una con la historia de los datos y otra con la prueba técnica, con las medidas y capturas de Superset y Airflow. **Es un ensayo puntual, no producción ni operación continua:** la máquina se destruye al terminar y ningún servicio queda en marcha. El ensayo del 2026-12-28 que recogen las [medidas publicadas](benchmarks/results/actions_rehearsal.md) terminó sin errores, con 12 avisos de dbt y 4 de 17 reglas de calidad por debajo de su umbral y otra sin datos. La [página pública](https://jusrojasrod.github.io/logistics-data-platform/) solo cambia cuando se aprueba la publicación de un ensayo. Cómo se lanza y se aprueba: [runbook, §2.2](docs/07_runbook.md#22-ensayo-en-github-actions).
- **Mediciones.** Tiempo, memoria y disco del generador y de la ingesta batch, en [`tms_generator_scale.md`](benchmarks/results/tms_generator_scale.md) y [`erp_crm_generator_scale.md`](benchmarks/results/erp_crm_generator_scale.md).

## Resultados medidos

Cifras copiadas de las mediciones publicadas; la máquina, el volumen y los comandos están en cada tabla completa. Generador TMS, publicación en `tms` y extracción a `raw`, medición del 2026-11-15 ([tabla completa](benchmarks/results/tms_generator_scale.md)):

| Métrica | Valor | Fecha | Artefacto |
|---|---|---|---|
| `benchmark`: generación, tiempo | 4:51.40 (min:s) | 2026-11-15 | `data/tmp/time_benchmark.txt` |
| `benchmark`: generación, RSS máximo | 218 648 KB (213,5 MiB) | 2026-11-15 | `data/tmp/time_benchmark.txt` |
| `benchmark`: generación, disco | 3 634 233 068 B (3,63 GB) | 2026-11-15 | `du -sb data/tmp/benchmark` |
| `local`: publicación, tiempo | 0:59.74 (min:s) | 2026-11-15 | `data/tmp/time_local_publish.txt` |
| `local`: extracción, tiempo | 0:26.95 (min:s) | 2026-11-15 | `data/tmp/time_local_extract.txt` |

Generador ERP/CRM y carga de archivos a `raw`, medición del 2026-11-16 ([tabla completa](benchmarks/results/erp_crm_generator_scale.md)):

| Métrica | Valor | Fecha | Artefacto |
|---|---|---|---|
| `benchmark`: generación, tiempo | 6:16.20 (min:s) | 2026-11-16 | `data/tmp/time_benchmark.txt` |
| `benchmark`: generación, disco | 4 537 439 291 B (4,54 GB) | 2026-11-16 | `du -sb data/tmp/benchmark` |
| `local`: carga de la carpeta, tiempo | 0:04.94 (min:s) | 2026-11-16 | `data/tmp/time_local_load.txt` |
| `local`: carga de `late/`, tiempo | 0:00.34 (min:s) | 2026-11-16 | `data/tmp/time_local_load_late.txt` |

### Tamaño del proyecto

Conteo del 2026-12-29 sobre el repositorio, con `find`, `ls`, `dbt ls --resource-type test` y `pytest --collect-only -q`:

| Elemento | Cantidad |
|---|---|
| Modelos dbt en `staging` | 64 |
| Modelos dbt en `quarantine` | 5 |
| Modelos dbt en `core` | 21 |
| Modelos dbt en `marts` | 4 |
| Tests singulares de dbt (`dbt/tests/`) | 33 |
| Tests de dbt (genéricos y singulares) | 346 |
| DAGs de Airflow | 7 |
| Tests de pytest recogidos | 1228 |
| ADRs | 5 |

## Galería

Las capturas de Superset y Airflow son de dos ensayos en GitHub Actions: «Comercial y rentabilidad», del 2026-12-29 ([ejecución 52435909834](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52435909834)); «Operación» y Airflow, del 2026-12-28 ([ejecución 52405035072](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52405035072)). Los dos son posteriores al de las [medidas publicadas](benchmarks/results/actions_rehearsal.md). Los datos son sintéticos: sus valores no son resultados de negocio.

![Dashboard «Operación» en Superset: tres líneas mensuales de OTIF, OTD e In Full, y barras de OTIF por cliente y por ruta con los 20 valores más altos](docs/assets/screenshots/operations_overview.png)

*Superset, dashboard «Operación», sobre `mart_operations`. Los dos gráficos de barras solo muestran los 20 valores más altos. Ensayo del 2026-12-28, datos sintéticos.*

![Dashboard «Comercial y rentabilidad» en Superset: una nota sobre cómo leer los importes y ocho gráficos de líneas mensuales de ingreso, costos, margen, costo por envío y exactitud de factura](docs/assets/screenshots/commercial_profitability.png)

*Superset, dashboard «Comercial y rentabilidad», sobre `mart_commercial`. Importes en pesos colombianos (COP). Ensayo del 2026-12-29, datos sintéticos.*

![Ejecución de dag_build_marts en Airflow, con las tareas prepare_inputs y dbt_build en estado Success](docs/assets/screenshots/airflow_build_marts.png)

*Airflow, ejecución manual de `dag_build_marts`: `prepare_inputs` y `dbt_build` terminaron bien. Ensayo del 2026-12-28, datos sintéticos.*

![Linaje de fact_shipments en dbt docs](docs/assets/screenshots/dbt_lineage.png)

*dbt docs, linaje `+fact_shipments+`: fuentes TMS y ERP, staging, dimensiones, `fact_shipments` y lo que depende de él (hechos financieros, de incidencias, ofertas y eventos, `mart_operations` y tests singulares). Captura del 2026-11-23, anterior a `mart_commercial`, que por eso no aparece.*

## Indicadores

| Indicador | Cálculo | Medición |
|---|---|---|
| OTIF | `mart_operations` y dashboard «Operación» | medido el 2026-12-29, con datos sintéticos: 71.01 % de 49 432 envíos cerrados ([detalle](benchmarks/results/data_story.md), [ejecución 52562644799](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52562644799)) |
| OTD, In Full | `mart_operations` y dashboard «Operación» | por medir |
| Costo por envío | `mart_commercial` y dashboard «Comercial y rentabilidad» | medido el 2026-12-29, con datos sintéticos: 2 114 614.04 COP, de enero de 2025 a septiembre de 2026, sobre 42 214 envíos ([detalle](benchmarks/results/data_story.md), [ejecución 52562644799](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52562644799)) |
| Margen bruto | `mart_commercial` y dashboard «Comercial y rentabilidad» | por medir |
| Deadhead y utilización de flota | pendiente | por medir |
| Calidad del dato (DQ Score) | `mart_data_quality` y dashboard «Calidad y gobierno» | medido en dos ejecuciones distintas, que no indican una mejora: 70.0000 el 2026-12-21 ([detalle](docs/06_quality_rules.md#54-resultados)) y 80 el 2026-12-28 ([ensayo](benchmarks/results/actions_rehearsal.md)), cada una sobre 815 916 filas evaluadas. Tasa de rechazo, aparte: por medir |
| Rendimiento de consultas | consulta de referencia en `benchmarks/queries/` | por medir |
| Escala del generador y de la ingesta batch | generación, publicación, extracción y carga | medida en [`benchmarks/results/`](benchmarks/results/) |

**Por medir** significa que todavía no hay una medición publicada que respalde la cifra. El catálogo completo, con fórmula y grano, está en [`docs/02_kpi_catalog.md`](docs/02_kpi_catalog.md).

## Decisiones técnicas

- [ADR-001](docs/adr/ADR-001-postgresql.md): PostgreSQL como motor principal.
- [ADR-002](docs/adr/ADR-002-medallion.md): arquitectura por capas.
- [ADR-003](docs/adr/ADR-003-dbt.md): dbt para las transformaciones.
- [ADR-004](docs/adr/ADR-004-airflow-3.md): Airflow 3.
- [ADR-005](docs/adr/ADR-005-superset.md): Apache Superset como herramienta de BI.
- **SCD2 con miembro inferido** para hechos que llegan antes que su dimensión: [`dim_vehicle`](dbt/models/core/dimensions/dim_vehicle.sql) y [`dim_driver`](dbt/models/core/dimensions/dim_driver.sql).
- **Cuarentena con regla y motivo**, no solo tests que fallan: [`dbt/models/quarantine/`](dbt/models/quarantine).
- **`raw` append-only**, con watermark por tabla ([`watermark.py`](src/nexora/ingestion/batch/watermark.py)) y registro de archivos por hash ([`loaders.py`](src/nexora/ingestion/batch/loaders.py)).
- **Montos en su moneda original**, con `currency_code`: [`fact_invoices`](dbt/models/core/facts/fact_invoices.sql).
- **Reparto en la tabla puente** de los kilómetros en vacío, sin montos que dupliquen los costos: [`bridge_shipment_trip`](dbt/models/core/bridge/bridge_shipment_trip.sql).

## Hoja de ruta

### Hecho

- Entorno local, generador sintético e ingesta batch ([`dag_ingest_batch.py`](airflow/dags/dag_ingest_batch.py)).
- Ingesta de APIs con aterrizaje en MongoDB, staging y core propios ([`dag_ingest_apis.py`](airflow/dags/dag_ingest_apis.py)).
- Staging con cuarentena y core de envíos ([`fact_shipments.sql`](dbt/models/core/facts/fact_shipments.sql)).
- Core operativo: flota SCD2, viajes, eventos, combustible y tabla puente ([`bridge_shipment_trip.sql`](dbt/models/core/bridge/bridge_shipment_trip.sql)).
- Core financiero, incidencias y ofertas ([`fact_invoices.sql`](dbt/models/core/facts/fact_invoices.sql), [`fact_carrier_tenders.sql`](dbt/models/core/facts/fact_carrier_tenders.sql)).
- Marts de operación, comercial, de gobierno y de calidad, con construcción diaria ([`dag_build_marts.py`](airflow/dags/dag_build_marts.py)).
- Cuatro dashboards, con el DQ Score en «Calidad y gobierno», cinco roles y RLS en Superset ([`dashboards/superset/`](dashboards/superset/README.md)).
- Gobierno de datos: catálogo y linaje en `meta`, máscara de datos personales, matriz de accesos y primeras mediciones del DQ Score ([`05_governance_policy.md`](docs/05_governance_policy.md), [`06_quality_rules.md`](docs/06_quality_rules.md)).
- Archivo de `raw` en Parquet y respaldos locales con restauración de prueba ([`dag_archive_raw.py`](airflow/dags/dag_archive_raw.py), [`dag_backup_postgres.py`](airflow/dags/dag_backup_postgres.py)).
- Anexo documental de Power BI ([`08_powerbi_mapping.md`](docs/08_powerbi_mapping.md)).
- CI, ensayo en GitHub Actions y mediciones de escala ([`ci.yml`](.github/workflows/ci.yml), [`platform-rehearsal.yml`](.github/workflows/platform-rehearsal.yml), [`tms_generator_scale.md`](benchmarks/results/tms_generator_scale.md)).

### En curso

- Nada en desarrollo activo; lo siguiente es la primera línea de Pendiente.

### Pendiente

- Scorecard de carriers.
- Benchmark de consultas medido: el [protocolo](docs/09_performance.md) existe, sin tiempos publicados.
- Mediciones publicadas de los demás costos, margen, frescura y tasa de rechazo.
- Borrado por retención en PostgreSQL: hoy `raw` se archiva sin borrar filas.
- Despliegue en Oracle Cloud y CD. El acceso será privado.
- Extensión: streaming de telemetría GPS con Redpanda y modelo de predicción de ETA.

## Inicio rápido

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env        # completar secretos locales y poner en AIRFLOW_UID la salida de `id -u`
mkdir -p data/archive data/backups
make up                     # postgres, mongo, airflow y API simulada
make up-bi                  # añade superset y redis
make ps
NEXORA_PG_DSN=postgresql://etl_writer@127.0.0.1:5432/nexora bash scripts/seed_db.sh demo
docker exec nexora-airflow-scheduler airflow dags test dag_ingest_batch "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_ingest_apis "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_build_marts "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_governance_quality "$(date +%F)"
make import-superset        # importa los cuatro dashboards
```

- **Secretos.** `AIRFLOW_FERNET_KEY` y `SUPERSET_SECRET_KEY` vienen vacías. Genera la primera con `openssl rand -base64 32 | tr '+/' '-_'` y la segunda con `openssl rand -base64 42`. La contraseña dentro de `NEXORA_MONGO_APP_DSN` tiene que ser la de `MONGO_APP_PASSWORD`.
- **Datos.** `scripts/seed_db.sh demo` genera los datos sintéticos, los publica en `tms` y carga en `raw` los archivos ERP y CRM. Los DAGs cargan el resto y construyen los marts; sin ellos, los dashboards salen vacíos. `make data SCALE=local` solo genera archivos.
- **DAGs.** Nacen pausados; `dags test` los ejecuta una vez sin activarlos. El [ensayo en GitHub Actions](docs/07_runbook.md#22-ensayo-en-github-actions) sigue este mismo orden, pero los activa y los lanza con `trigger`. Esta secuencia exacta no se ha probado entera en una instalación limpia.
- **Acceso.** Airflow queda en `http://localhost:8080` y Superset en `http://localhost:8088`. Ningún servicio se expone fuera de la máquina local.

La operación diaria, el reproceso y los respaldos están en el [runbook](docs/07_runbook.md).

## Estructura

```text
docs/          contexto, catálogo de KPIs, diccionario, arquitectura, gobierno, runbook, ADRs
dbt/           modelos staging, cuarentena, core y marts; tests
src/nexora/    generador sintético, conectores de ingesta y configuración
airflow/       DAGs y plugins
infra/         inicialización de Postgres, imágenes, Superset, túnel
dashboards/    definiciones versionadas de Superset
benchmarks/    consultas y resultados medidos
tests/         unitarios e integración
```

## Documentación

[Contexto de negocio](docs/01_business_context.md) · [Catálogo de KPIs](docs/02_kpi_catalog.md) · [Diccionario de datos](docs/03_data_dictionary.md) · [Arquitectura](docs/04_architecture.md) · [Gobierno de datos](docs/05_governance_policy.md) · [Reglas de calidad](docs/06_quality_rules.md) · [Runbook](docs/07_runbook.md) · [Mapeo a Power BI](docs/08_powerbi_mapping.md) · [Rendimiento y benchmark](docs/09_performance.md)

## Licencia

MIT. Ver [`LICENSE`](LICENSE).
