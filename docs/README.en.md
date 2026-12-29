# Nexora Data Platform

Analytics and data governance platform for a logistics operation: ingestion of transactional sources and APIs, a dimensional data warehouse, business indicators, dashboards, and quality and governance controls.

[Español](../README.md) · **English**

[![ci](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml)
[![structure-guard](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml)
[![MIT license](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1.svg)
![dbt-core 1.x](https://img.shields.io/badge/dbt--core-1.x-FF694B.svg)
![Airflow 3.4](https://img.shields.io/badge/Airflow-3.4-017CEE.svg)
![Superset 6](https://img.shields.io/badge/Superset-6-20A6C9.svg)

> **Notice:** Nexora Logística is a fictitious company created for this project. All data is synthetic. No information from real companies or people is used.

**[See what the data says](https://jusrojasrod.github.io/logistics-data-platform/)** (in Spanish): one page with the data story and another with the technical evidence, from a one-off rehearsal with synthetic data. It is not a running service.

![«Operación» dashboard in Superset: three monthly lines for OTIF, OTD and In Full, and bars of OTIF by customer and by route with the 20 highest values](assets/screenshots/operations_overview.png)

*«Operación» (operations) dashboard in Superset. Screenshot from the rehearsal of 2026-12-28, with synthetic data.*

## Problem

Nexora Logística runs its own fleet alongside third-party carriers. Its information is scattered across a TMS, an ERP, a CRM, Excel files and external APIs. Reports are assembled by hand, each area defines its indicators its own way, and nobody can say how reliable a figure is or where it comes from.

The platform solves three things:

1. **One number.** Each indicator is defined once and computed the same way everywhere.
2. **Traceability.** Every row can be followed from the source to the dashboard.
3. **Measurable trust.** Quality and freshness are monitored, not assumed.

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        TMS["TMS (PostgreSQL, tms schema)"]
        ERP["ERP (CSV)"]
        CRM["CRM (CSV)"]
        API["TMS API and external APIs (simulated)"]
    end
    subgraph Ingestion
        BATCH["Batch: watermark and hash registry"]
        CLIENT["API client"]
        MONGO[("MongoDB: raw payloads")]
    end
    subgraph Warehouse["PostgreSQL"]
        RAW[("raw")]
        STG["stg"]
        QUA["quarantine"]
        CORE["core"]
        MARTS["marts: operations, commercial, governance and quality"]
        META["meta"]
    end
    TMS & ERP & CRM --> BATCH
    API --> CLIENT --> MONGO --> RAW
    BATCH --> RAW & META
    AIRFLOW{{"Airflow"}} --> BATCH & CLIENT & DBT
    RAW --> STG --> CORE --> MARTS --> SUPERSET["Superset: roles and RLS"]
    META --> MARTS
    STG --> QUA
    DBT{{"dbt"}} --> STG & CORE & MARTS
    GPS["GPS telemetry"] -.-> RP["Streaming with Redpanda"] -.-> RAW
    MARTS -.-> PBI["Power BI"]
```

Solid lines work today; dotted lines are extensions not yet in `main`; for Power BI there is only a [documentation annex](08_powerbi_mapping.md). The layers and their contracts are described in [`04_architecture.md`](04_architecture.md).

### Stack

| Component | Tool |
|---|---|
| Relational database and warehouse | PostgreSQL 16 |
| Documents and telemetry | MongoDB 7 |
| Transformation | dbt-core |
| Orchestration | Apache Airflow 3.4 |
| BI | Apache Superset 6 |
| Streaming (extension, not included in `main`) | Redpanda |
| Containers | Docker Compose |

## What it does today

- **Local environment.** Docker Compose with PostgreSQL, MongoDB and Airflow, with healthchecks ([`docker-compose.yml`](../docker-compose.yml)), and a BI profile with Superset and Redis ([`docker-compose.bi.yml`](../docker-compose.bi.yml)). Schemas `tms`, `raw`, `stg`, `quarantine`, `core`, `marts` and `meta`, with separate roles to publish, load and read ([`infra/postgres/init`](../infra/postgres/init)).
- **Synthetic generator.** Profiles `demo` (50 000 shipments), `local` (200 000) and `benchmark` (2 000 000) for the TMS, the ERP and the CRM ([`cli.py`](../src/nexora/generators/cli.py)); it injects defects recorded in a manifest ([`defects.py`](../src/nexora/generators/defects.py)) and sets aside about 3 % of the ERP and CRM rows as late files ([`late_files.py`](../src/nexora/generators/late_files.py)).
- **Batch ingestion.** Incremental extraction from `tms` to `raw` by a per-table watermark ([`watermark.py`](../src/nexora/ingestion/batch/watermark.py)) and loading of the ERP and CRM files with a hash registry, first the main folder and then the late files ([`loaders.py`](../src/nexora/ingestion/batch/loaders.py)). Re-running an ingestion without source changes inserts no rows, and `raw` is append-only. The daily DAG [`dag_ingest_batch`](../airflow/dags/dag_ingest_batch.py), paused on creation, runs both paths.
- **API ingestion.** Simulated TMS API with Bearer token, pagination, and deterministic faults and schema changes ([`app.py`](../src/nexora/generators/api/app.py)); HTTP client with retries, backoff, `Retry-After` and rate limiting ([`client.py`](../src/nexora/ingestion/api/client.py)); schema-change detection that blocks the run ([`drift.py`](../src/nexora/ingestion/api/drift.py)); landing of the raw payload in MongoDB ([`landing.py`](../src/nexora/ingestion/api/landing.py)) and the hourly DAG [`dag_ingest_apis`](../airflow/dags/dag_ingest_apis.py), paused on creation. dbt types the resources in [`staging/api`](../dbt/models/staging/api) and publishes the valid items in `core_api__*` ([`core_api__shipments.sql`](../dbt/models/core/api/core_api__shipments.sql)).
- **Staging and quarantine.** The TMS, ERP and API domains type, deduplicate and validate in staging ([`stg_tms__shipments_validated.sql`](../dbt/models/staging/tms/stg_tms__shipments_validated.sql)) and move rejected rows to `quarantine`, with rule and reason ([`quarantine/shipments.sql`](../dbt/models/quarantine/shipments.sql)).
- **Shipments core.** Customer, carrier, route, service type and date dimensions, and the fact [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql), with one row per shipment.
- **Operational core.** SCD2 dimensions with inferred member [`dim_vehicle`](../dbt/models/core/dimensions/dim_vehicle.sql) and [`dim_driver`](../dbt/models/core/dimensions/dim_driver.sql); facts for trips ([`fact_trips`](../dbt/models/core/facts/fact_trips.sql)), shipment events ([`fact_shipment_events`](../dbt/models/core/facts/fact_shipment_events.sql)) and fuel ([`fact_fuel_transactions`](../dbt/models/core/facts/fact_fuel_transactions.sql)); a shipment–trip bridge table that allocates the trip's empty kilometres by weight or volume times loaded kilometres, or in equal parts ([`bridge_shipment_trip`](../dbt/models/core/bridge/bridge_shipment_trip.sql)).
- **Financial core.** SCD2 tariffs ([`dim_tariff`](../dbt/models/core/dimensions/dim_tariff.sql)); invoicing per invoice line with its payment ([`fact_invoices`](../dbt/models/core/facts/fact_invoices.sql)), carrier settlements ([`fact_carrier_settlements`](../dbt/models/core/facts/fact_carrier_settlements.sql)) and costs per shipment and component ([`fact_shipment_costs`](../dbt/models/core/facts/fact_shipment_costs.sql)), with amounts in their original currency.
- **Incidents and tenders.** Facts for carrier incidents ([`fact_carrier_incidents`](../dbt/models/core/facts/fact_carrier_incidents.sql)) and load tenders with their response ([`fact_carrier_tenders`](../dbt/models/core/facts/fact_carrier_tenders.sql)), linked to `fact_shipments` and `dim_carrier`.
- **Four marts.** [`mart_operations`](../dbt/models/marts/operations/mart_operations.sql), daily, with the OTIF, OTD and In Full counts; [`mart_commercial`](../dbt/models/marts/commercial/mart_commercial.sql), monthly and by currency, without conversion, with revenue, costs and their counts; [`mart_governance`](../dbt/models/marts/governance/mart_governance.sql), with the freshness, documentation and runs of the API datasets; and [`mart_data_quality`](../dbt/models/marts/governance/mart_data_quality.sql), with the quality measurements and the result of each rule. Four dbt tests reconcile them with their sources ([operations](../dbt/tests/assert_mart_reconciles_fact_shipments.sql), [commercial](../dbt/tests/assert_mart_commercial_reconciles.sql), [governance](../dbt/tests/assert_mart_governance_reconciles.sql), [quality](../dbt/tests/assert_mart_data_quality_matches_results.sql)).
- **Daily build.** [`dag_build_marts`](../airflow/dags/dag_build_marts.py) builds and tests the whole dbt project with a single `dbt build`, scheduled at 03:30.
- **Governance and quality.** [`dag_governance_quality`](../airflow/dags/dag_governance_quality.py), scheduled at 04:00, writes to `meta` the catalog, the technical and business lineage, the result of 17 quality rules, the DQ Score and the alerts. Drivers' personal data is published masked ([`dim_driver`](../dbt/models/core/dimensions/dim_driver.sql)) and the [access matrix](05_governance_policy.md#6-matriz-de-accesos) is checked with [`check_access_matrix.py`](../scripts/check_access_matrix.py).
- **Archive and backups.** [`dag_archive_raw`](../airflow/dags/dag_archive_raw.py) exports to Parquet every month the `raw` partitions older than six months, without deleting rows. [`dag_backup_postgres`](../airflow/dags/dag_backup_postgres.py) dumps the three databases every week to a local folder, with manifests, and keeps 30 days. Both have a test restore ([runbook, §5.2](07_runbook.md#52-restauración-de-prueba) and [§6.4](07_runbook.md#64-restauración-de-prueba), in Spanish).
- **Seven DAGs.** The six above are paused on creation and record every run in `meta.pipeline_runs`; the seventh, [`dag_smoke`](../airflow/dags/dag_smoke.py), only checks the environment.
- **BI.** Four dashboards in Superset with 21 charts: [«Operación»](../dashboards/superset/dashboards/operations_overview.yaml) (operations), [«Comercial y rentabilidad»](../dashboards/superset/dashboards/commercial_profitability.yaml) (commercial and profitability), [«Calidad y gobierno»](../dashboards/superset/dashboards/data_quality.yaml) (quality and governance) and [«Mi operación»](../dashboards/superset/dashboards/my_operations.yaml) (my operation). [Five roles](../dashboards/superset/roles.yaml) decide who sees each one, and [one RLS rule](../dashboards/superset/rls/carrier_external.yaml) limits each carrier to its own shipments. Everything is versioned as YAML, imported with `make import-superset` ([`import_superset.sh`](../scripts/import_superset.sh)) and read over a read-only connection. «Calidad y gobierno» shows the DQ Score of the latest measurement, with its day and evaluated rows, and the rules that are not met or have no data. Dashboard labels, like the documents in `docs/`, are in Spanish.
- **CI and structure.** GitHub Actions runs ruff, black, pytest, `dbt parse` and the structure check ([`ci.yml`](../.github/workflows/ci.yml)); a second workflow ([`structure-guard.yml`](../.github/workflows/structure-guard.yml)) enforces the path allowlist of [`verify_structure.py`](../scripts/verify_structure.py). sqlfluff runs locally with `make lint` and in pre-commit.
- **Rehearsal on GitHub Actions.** The [`platform-rehearsal.yml`](../.github/workflows/platform-rehearsal.yml) workflow, started only by hand, brings the platform up from scratch on a temporary machine, runs the ingestion, dbt and the quality measurement with Airflow, and prepares two static pages: one with the data story and another with the technical evidence, with the measurements and screenshots of Superset and Airflow. **It is a one-off rehearsal, not production or continuous operation:** the machine is destroyed at the end and no service stays up. The rehearsal of 2026-12-28 behind the [published measurements](../benchmarks/results/actions_rehearsal.md) (in Spanish) finished without errors, with 12 dbt warnings and 4 of 17 quality rules below their threshold and another without data. The [public page](https://jusrojasrod.github.io/logistics-data-platform/) only changes when the publication of a rehearsal is approved. How to start and approve it: [runbook, §2.2, in Spanish](07_runbook.md#22-ensayo-en-github-actions).
- **Measurements.** Time, memory and disk of the generator and the batch ingestion, in [`tms_generator_scale.md`](../benchmarks/results/tms_generator_scale.md) and [`erp_crm_generator_scale.md`](../benchmarks/results/erp_crm_generator_scale.md).

## Measured results

Figures copied from the published measurements; the machine, the volume and the commands are in each full table. TMS generator, publishing to `tms` and extraction to `raw`, measured on 2026-11-15 ([full table](../benchmarks/results/tms_generator_scale.md)):

| Metric | Value | Date | Artifact |
|---|---|---|---|
| `benchmark`: generation, time | 4:51.40 (min:s) | 2026-11-15 | `data/tmp/time_benchmark.txt` |
| `benchmark`: generation, max RSS | 218 648 KB (213,5 MiB) | 2026-11-15 | `data/tmp/time_benchmark.txt` |
| `benchmark`: generation, disk | 3 634 233 068 B (3,63 GB) | 2026-11-15 | `du -sb data/tmp/benchmark` |
| `local`: publishing, time | 0:59.74 (min:s) | 2026-11-15 | `data/tmp/time_local_publish.txt` |
| `local`: extraction, time | 0:26.95 (min:s) | 2026-11-15 | `data/tmp/time_local_extract.txt` |

ERP/CRM generator and file loading to `raw`, measured on 2026-11-16 ([full table](../benchmarks/results/erp_crm_generator_scale.md)):

| Metric | Value | Date | Artifact |
|---|---|---|---|
| `benchmark`: generation, time | 6:16.20 (min:s) | 2026-11-16 | `data/tmp/time_benchmark.txt` |
| `benchmark`: generation, disk | 4 537 439 291 B (4,54 GB) | 2026-11-16 | `du -sb data/tmp/benchmark` |
| `local`: folder load, time | 0:04.94 (min:s) | 2026-11-16 | `data/tmp/time_local_load.txt` |
| `local`: `late/` load, time | 0:00.34 (min:s) | 2026-11-16 | `data/tmp/time_local_load_late.txt` |

### Project size

Count as of 2026-12-29 on the repository, with `find`, `ls`, `dbt ls --resource-type test` and `pytest --collect-only -q`:

| Item | Count |
|---|---|
| dbt models in `staging` | 64 |
| dbt models in `quarantine` | 5 |
| dbt models in `core` | 21 |
| dbt models in `marts` | 4 |
| dbt singular tests (`dbt/tests/`) | 33 |
| dbt tests (generic and singular) | 346 |
| Airflow DAGs | 7 |
| Collected pytest tests | 1228 |
| ADRs | 5 |

## Gallery

The Superset and Airflow screenshots are from two rehearsals on GitHub Actions: «Comercial y rentabilidad», of 2026-12-29 ([run 52435909834](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52435909834)); «Operación» and Airflow, of 2026-12-28 ([run 52405035072](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52405035072)). Both are later than the one behind the [published measurements](../benchmarks/results/actions_rehearsal.md) (in Spanish). The data is synthetic: its values are not business results.

![«Operación» dashboard in Superset: three monthly lines for OTIF, OTD and In Full, and bars of OTIF by customer and by route with the 20 highest values](assets/screenshots/operations_overview.png)

*Superset, «Operación» (operations) dashboard, over `mart_operations`. The two bar charts only show the 20 highest values. Rehearsal of 2026-12-28, synthetic data.*

![«Comercial y rentabilidad» dashboard in Superset: a note on how to read the amounts and eight monthly line charts of revenue, costs, margin, cost per shipment and invoice accuracy](assets/screenshots/commercial_profitability.png)

*Superset, «Comercial y rentabilidad» (commercial and profitability) dashboard, over `mart_commercial`. Amounts in Colombian pesos (COP). Rehearsal of 2026-12-29, synthetic data.*

![Run of dag_build_marts in Airflow, with the prepare_inputs and dbt_build tasks in Success state](assets/screenshots/airflow_build_marts.png)

*Airflow, manual run of `dag_build_marts`: `prepare_inputs` and `dbt_build` finished successfully. Rehearsal of 2026-12-28, synthetic data.*

![Lineage of fact_shipments in dbt docs](assets/screenshots/dbt_lineage.png)

*dbt docs, `+fact_shipments+` lineage: TMS and ERP sources, staging, dimensions, `fact_shipments` and what depends on it (financial, incident, tender and event facts, `mart_operations` and singular tests). Screenshot of 2026-11-23, earlier than `mart_commercial`, which is why it is not shown.*

## Indicators

| Indicator | Calculation | Measurement |
|---|---|---|
| OTIF | `mart_operations` and «Operación» dashboard | measured on 2026-12-29, with synthetic data: 71.01 % of 49 432 closed shipments ([details, in Spanish](../benchmarks/results/data_story.md), [run 52562644799](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52562644799)) |
| OTD, In Full | `mart_operations` and «Operación» dashboard | to be measured |
| Cost per shipment | `mart_commercial` and «Comercial y rentabilidad» dashboard | measured on 2026-12-29, with synthetic data: 2 114 614.04 COP, from January 2025 to September 2026, over 42 214 shipments ([details, in Spanish](../benchmarks/results/data_story.md), [run 52562644799](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52562644799)) |
| Gross margin | `mart_commercial` and «Comercial y rentabilidad» dashboard | to be measured |
| Deadhead and fleet utilization | pending | to be measured |
| Data quality (DQ Score) | `mart_data_quality` and «Calidad y gobierno» dashboard | measured in two separate runs, which do not indicate an improvement: 70.0000 on 2026-12-21 ([details](06_quality_rules.md#54-resultados)) and 80 on 2026-12-28 ([rehearsal](../benchmarks/results/actions_rehearsal.md)), each over 815 916 evaluated rows. Rejection rate, reported separately: to be measured |
| Query performance | reference query in `benchmarks/queries/` | to be measured |
| Scale of the generator and the batch ingestion | generation, publishing, extraction and loading | measured in [`benchmarks/results/`](../benchmarks/results/) |

**To be measured** means there is no published measurement backing the figure yet. The full catalog, with formula and grain, is in [`02_kpi_catalog.md`](02_kpi_catalog.md).

## Technical decisions

- [ADR-001](adr/ADR-001-postgresql.md): PostgreSQL as the main engine.
- [ADR-002](adr/ADR-002-medallion.md): layered architecture.
- [ADR-003](adr/ADR-003-dbt.md): dbt for transformations.
- [ADR-004](adr/ADR-004-airflow-3.md): Airflow 3.
- [ADR-005](adr/ADR-005-superset.md): Apache Superset as the BI tool.
- **SCD2 with inferred member** for facts that arrive before their dimension: [`dim_vehicle`](../dbt/models/core/dimensions/dim_vehicle.sql) and [`dim_driver`](../dbt/models/core/dimensions/dim_driver.sql).
- **Quarantine with rule and reason**, not just failing tests: [`dbt/models/quarantine/`](../dbt/models/quarantine).
- **Append-only `raw`**, with a per-table watermark ([`watermark.py`](../src/nexora/ingestion/batch/watermark.py)) and a file registry by hash ([`loaders.py`](../src/nexora/ingestion/batch/loaders.py)).
- **Amounts in their original currency**, with `currency_code`: [`fact_invoices`](../dbt/models/core/facts/fact_invoices.sql).
- **Allocation in the bridge table** of empty kilometres, without amounts that duplicate the costs: [`bridge_shipment_trip`](../dbt/models/core/bridge/bridge_shipment_trip.sql).

## Roadmap

### Done

- Local environment, synthetic generator and batch ingestion ([`dag_ingest_batch.py`](../airflow/dags/dag_ingest_batch.py)).
- API ingestion with landing in MongoDB, its own staging and core ([`dag_ingest_apis.py`](../airflow/dags/dag_ingest_apis.py)).
- Staging with quarantine and shipments core ([`fact_shipments.sql`](../dbt/models/core/facts/fact_shipments.sql)).
- Operational core: SCD2 fleet, trips, events, fuel and bridge table ([`bridge_shipment_trip.sql`](../dbt/models/core/bridge/bridge_shipment_trip.sql)).
- Financial core, incidents and tenders ([`fact_invoices.sql`](../dbt/models/core/facts/fact_invoices.sql), [`fact_carrier_tenders.sql`](../dbt/models/core/facts/fact_carrier_tenders.sql)).
- Operations, commercial, governance and quality marts, with a daily build ([`dag_build_marts.py`](../airflow/dags/dag_build_marts.py)).
- Four dashboards, with the DQ Score in «Calidad y gobierno», five roles and RLS in Superset ([`dashboards/superset/`](../dashboards/superset/README.md)).
- Data governance: catalog and lineage in `meta`, personal data masking, access matrix and first DQ Score measurements ([`05_governance_policy.md`](05_governance_policy.md), [`06_quality_rules.md`](06_quality_rules.md)).
- `raw` archive in Parquet and local backups with a test restore ([`dag_archive_raw.py`](../airflow/dags/dag_archive_raw.py), [`dag_backup_postgres.py`](../airflow/dags/dag_backup_postgres.py)).
- Power BI documentation annex ([`08_powerbi_mapping.md`](08_powerbi_mapping.md)).
- CI, rehearsal on GitHub Actions and scale measurements ([`ci.yml`](../.github/workflows/ci.yml), [`platform-rehearsal.yml`](../.github/workflows/platform-rehearsal.yml), [`tms_generator_scale.md`](../benchmarks/results/tms_generator_scale.md)).

### In progress

- Nothing under active development; next is the first line of Pending.

### Pending

- Carrier scorecard.
- Measured query benchmark: the [protocol](09_performance.md) exists, with no published times.
- Published measurements of the other costs, margin, freshness and rejection rate.
- Retention-based deletion in PostgreSQL: today `raw` is archived without deleting rows.
- Deployment on Oracle Cloud and CD. Access will be private.
- Extension: GPS telemetry streaming with Redpanda and an ETA prediction model.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env        # fill in local secrets and set AIRFLOW_UID to the output of `id -u`
mkdir -p data/archive data/backups
make up                     # postgres, mongo, airflow and simulated API
make up-bi                  # adds superset and redis
make ps
NEXORA_PG_DSN=postgresql://etl_writer@127.0.0.1:5432/nexora bash scripts/seed_db.sh demo
docker exec nexora-airflow-scheduler airflow dags test dag_ingest_batch "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_ingest_apis "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_build_marts "$(date +%F)"
docker exec nexora-airflow-scheduler airflow dags test dag_governance_quality "$(date +%F)"
make import-superset        # imports the four dashboards
```

- **Secrets.** `AIRFLOW_FERNET_KEY` and `SUPERSET_SECRET_KEY` are empty. Generate the first with `openssl rand -base64 32 | tr '+/' '-_'` and the second with `openssl rand -base64 42`. The password inside `NEXORA_MONGO_APP_DSN` must be the one in `MONGO_APP_PASSWORD`.
- **Data.** `scripts/seed_db.sh demo` generates the synthetic data, publishes it to `tms` and loads the ERP and CRM files into `raw`. The DAGs load the rest and build the marts; without them, the dashboards are empty. `make data SCALE=local` only generates files.
- **DAGs.** They are paused on creation; `dags test` runs them once without activating them. The [rehearsal on GitHub Actions](07_runbook.md#22-ensayo-en-github-actions) follows this same order, but activates them and starts them with `trigger`. This exact sequence has not been tested end to end on a clean installation.
- **Access.** Airflow runs at `http://localhost:8080` and Superset at `http://localhost:8088`. No service is exposed outside the local machine.

Daily operation, reprocessing and backups are in the [runbook](07_runbook.md), in Spanish.

## Structure

```text
docs/          context, KPI catalog, dictionary, architecture, governance, runbook, ADRs
dbt/           staging, quarantine, core and marts models; tests
src/nexora/    synthetic generator, ingestion connectors and configuration
airflow/       DAGs and plugins
infra/         Postgres initialization, images, Superset, tunnel
dashboards/    versioned Superset definitions
benchmarks/    queries and measured results
tests/         unit and integration
```

## Documentation

[Business context](01_business_context.md) · [KPI catalog](02_kpi_catalog.md) · [Data dictionary](03_data_dictionary.md) · [Architecture](04_architecture.md) · [Data governance](05_governance_policy.md) · [Quality rules](06_quality_rules.md) · [Runbook](07_runbook.md) · [Power BI mapping](08_powerbi_mapping.md) · [Performance and benchmark](09_performance.md)

## License

MIT. See [`LICENSE`](../LICENSE).
