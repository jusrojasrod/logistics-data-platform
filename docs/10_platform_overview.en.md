# Capabilities and measurements

Technical detail of the platform presented in the [README](README.en.md), with synthetic data from a fictitious company: what it does today, what has been measured, how its indicators are computed and what state it is in.

## Problem

Nexora Logística runs its own fleet alongside third-party carriers. Its information is scattered across a TMS, an ERP, a CRM, Excel files and external APIs. Reports are assembled by hand, each area defines its indicators its own way, and nobody can say how reliable a figure is or where it comes from.

The platform solves three things:

1. **One number.** Each indicator is defined once and computed the same way everywhere.
2. **Traceability.** Every row can be followed from the source to the dashboard.
3. **Measurable trust.** Quality and freshness are monitored, not assumed.

## Tools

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

## Screenshots

The Superset and Airflow screenshots are from two rehearsals on GitHub Actions: «Comercial y rentabilidad», of 2026-12-29 ([run 52435909834](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52435909834)); «Operación» and Airflow, of 2026-12-28 ([run 52405035072](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52405035072)). Both are later than the one behind the [published measurements](../benchmarks/results/actions_rehearsal.md) (in Spanish). The data is synthetic: its values are not business results.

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

## Design decisions

- **SCD2 with inferred member** for facts that arrive before their dimension: [`dim_vehicle`](../dbt/models/core/dimensions/dim_vehicle.sql) and [`dim_driver`](../dbt/models/core/dimensions/dim_driver.sql).
- **Quarantine with rule and reason**, not just failing tests: [`dbt/models/quarantine/`](../dbt/models/quarantine).
- **Append-only `raw`**, with a per-table watermark ([`watermark.py`](../src/nexora/ingestion/batch/watermark.py)) and a file registry by hash ([`loaders.py`](../src/nexora/ingestion/batch/loaders.py)).
- **Amounts in their original currency**, with `currency_code`: [`fact_invoices`](../dbt/models/core/facts/fact_invoices.sql).
- **Allocation in the bridge table** of empty kilometres, without amounts that duplicate the costs: [`bridge_shipment_trip`](../dbt/models/core/bridge/bridge_shipment_trip.sql).

## Status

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

What is left is in [Pending](README.en.md#pending).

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
