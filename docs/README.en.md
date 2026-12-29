# Where do Nexora's shipments fail, and where is it worth looking first?

**Nexora Data Platform**: a data platform for a logistics operation, from the sources to the answers to business questions.

[Español](../README.md) · **English**

[![ci](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/ci.yml)
[![structure-guard](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml/badge.svg)](https://github.com/jusrojasrod/logistics-data-platform/actions/workflows/structure-guard.yml)
[![MIT license](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)

> **Notice:** Nexora Logística is a fictitious company and all data is synthetic. The patterns are set by the program that generates the data: the analysis finds them, but it does not describe a real business.

**In short.** Nexora fails to meet the promise on **three in ten shipments, mainly through late delivery**. Service drops in **the same four months every year**, and **higher tariffs do not bring better service**. Cost per shipment seems to jump in January, but that is an effect of **the date on which it is recorded**, not of the operation.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="assets/story/en/cards-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="assets/story/en/cards-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="assets/story/en/cards-wide-dark.svg">
  <img src="assets/story/en/cards-wide-light.svg" width="100%" alt="Four figures: 71.0 % of shipments arrive complete and on time; 55.8 % of failures are late deliveries; service is 5.4 points lower in April, May, October and November; cost per km is 39 % higher from the low to the high tariff.">
</picture>

<sub>**Meeting the promise** means delivering in full and by the promised date; in logistics this is called OTIF (*on time, in full*). Figures from the rehearsal of 2026-12-29, with shipments picked up from 2024-12-01 to 2026-11-09.</sub>

## What the data says

### 1. Three in ten shipments do not meet the promise, and lateness is the main reason

*Question from Operations: where do the shipments that miss the promise fail?*

71.0 % of shipments arrive complete and on time. Of the rest, more than half are delivered, but late: the median delay is 12.0 hours.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="assets/story/en/reasons-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="assets/story/en/reasons-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="assets/story/en/reasons-wide-dark.svg">
  <img src="assets/story/en/reasons-wide-light.svg" width="100%" alt="Bars with the reason why shipments failed: delivered late, 55.8 %; not delivered, 25.0 %; on time but incomplete, 18.1 %; no promised date, 1.1 %. A line marks one half.">
</picture>

<sub>Base: 49 432 closed shipments, of which 14 328 did not meet the promise.</sub>

- **Example recommendation.** Tackle punctuality first: late shipments are 55.8 % of the failures; those that arrive on time but incomplete, 18.1 %.
- **Limit.** It shows where shipments fail, not why they are late.

If lateness is the main failure, the next thing to find out is whether it happens all year round or at specific times.

### 2. Service drops in the same four months every year

*Question from Operations: when does service drop?*

In April, May, October and November, 67.3 % of shipments meet the promise, against 72.7 % in the other months: 5.4 points lower. December, the month with the most shipments, does not show that drop.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="assets/story/en/service-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="assets/story/en/service-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="assets/story/en/service-wide-dark.svg">
  <img src="assets/story/en/service-wide-light.svg" width="100%" alt="Monthly service line, from Dec 2024 to Oct 2026. April, May, October and November are shaded: 67.3 %, against 72.7 % for the others. The axis starts at 60 %.">
</picture>

<sub>Base: 48 929 closed shipments, picked up from December 2024 to October 2026. November 2026 is left out because it is incomplete.</sub>

- **Example recommendation.** Prepare for those four months in advance: more slack in the promised dates and daily monitoring.
- **Limit.** The data covers almost two years, and November is only seen complete once. The drop coincides with those months, but it does not prove the cause.

One option would be to hire more expensive carriers. First, it is worth checking whether they perform better.

### 3. Paying carriers more does not come with better service

*Question from Finance: do higher tariffs come with better service?*

The 9 most expensive carriers cost 39 % more per kilometre than the 9 cheapest, and their service is practically the same.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="assets/story/en/tariffs-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="assets/story/en/tariffs-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="assets/story/en/tariffs-wide-dark.svg">
  <img src="assets/story/en/tariffs-wide-light.svg" width="100%" alt="Two groups of bars by tariff, from low to high. Cost per route km in COP: 9 cheapest, 3 035; 12 mid-priced, 3 625; 9 most expensive, 4 213. Shipments complete and on time: 9 cheapest, 71.2 %; 12 mid-priced, 70.9 %; 9 most expensive, 70.7 %.">
</picture>

<sub>Base: 30 external carriers, 24 588 closed shipments for service and 22 311 with a settlement for cost. Cost per km uses the kilometres of the route; it is not an indicator in the catalog.</sub>

- **Example recommendation.** Review the high tariffs when renewing contracts, and tie part of the payment to punctuality.
- **Limit.** It compares groups of routes of similar length, not the same shipments. The difference in service, 0.6 points, could be due to chance.

The tariff is not the only thing that can mislead when looking at cost: the month in which it is recorded matters too.

### 4. The January cost jump comes from the calendar, not from the operation

*Question from Finance: did cost per shipment really rise in January?*

In January, many shipments from December, the busiest month, are settled, and fewer are picked up. If each cost is assigned to the month of its shipment, the jump disappears.

<picture>
  <source media="(max-width: 767px) and (prefers-color-scheme: dark)" srcset="assets/story/en/costs-narrow-dark.svg">
  <source media="(max-width: 767px)" srcset="assets/story/en/costs-narrow-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="assets/story/en/costs-wide-dark.svg">
  <img src="assets/story/en/costs-wide-light.svg" width="100%" alt="Two lines of cost per shipment, from Jan 2025 to Sep 2026. By date of each cost, January 2025 is 22.2 % above the median and January 2026, 25.1 %. By pickup month, +0.4 % and −2.1 %.">
</picture>

<sub>Base: 42 214 shipments, from January 2025 to September 2026. Average cost: 2.11 million COP per shipment. The count leaves out 1 606 shipments with no financial record at all.</sub>

- **Example recommendation.** Do not cut spending on the basis of the January figure. Use cost by pickup month to decide.
- **Limit.** Synthetic Colombian pesos. The cost does not include the carriers' fuel surcharge or fleet maintenance and depreciation.

## What is missing to decide

The findings say where to look. Before acting, each decision needs one more piece of data:

| Decision | What is missing |
|---|---|
| Which delays to tackle first | The cause of each delay: match late shipments with incidents and events |
| How to prepare for the four low months | Another full year and the capacity available in each month |
| Which tariffs to renegotiate | A comparison of carriers on the same route and with the same type of load |
| Whether cost is rising | Adding the fuel surcharge, maintenance and depreciation |

## From question to answer

1. **Question.** What Operations and Finance need to know: [business context, in Spanish](01_business_context.md#4-preguntas-que-debe-responder-la-plataforma).
2. **Sources.** A transport management system (TMS), an ERP, a CRM and APIs, all [simulated with a fixed seed](../src/nexora/generators) and with errors added on purpose.
3. **Ingestion.** It only loads what is new; repeating it does not duplicate rows: [connectors](../src/nexora/ingestion).
4. **Model.** One row per shipment and one definition per indicator: [`fact_shipments`](../dbt/models/core/facts/fact_shipments.sql) and the [KPI catalog, in Spanish](02_kpi_catalog.md).
5. **Quality.** Invalid rows are set aside with their reason, and 17 rules measure the rest. In the rehearsal of 2026-12-28, 4 did not reach their threshold and another had no data: [rules](06_quality_rules.md) and [measurements](../benchmarks/results/actions_rehearsal.md), in Spanish.
6. **Analysis.** The queries are read-only, and 16 conditions protect the headlines: [`story.py`](../scripts/rehearsal/story.py). For example, the best of the four low months has to stay below the worst of the others. If a condition fails, the rehearsal fails and the page is not updated.
7. **Recommendation.** One example per finding, with its limit and what is missing to decide.

**Where the figures come from.** From the [rehearsal of 2026-12-29](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52577739408), which brings the platform up from scratch on a temporary machine. It is not a running service. The figures on this page are fixed and carry that date: [details and queries, in Spanish](../benchmarks/results/data_story.md). The tables behind each chart and the technical evidence are on the **[results page](https://jusrojasrod.github.io/logistics-data-platform/)**, in Spanish.

## The platform

### What problem it solves

The operation combines its own fleet with external carriers, and its information is scattered across a TMS, an ERP, a CRM, files and APIs. Reports are assembled by hand, each area defines its indicators its own way, and nobody can say how reliable a figure is or where it comes from. The platform aims for a single number per indicator, for every row to be traceable to its origin, and for quality to be measured rather than assumed.

### Architecture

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

Solid lines work today; dotted lines are extensions not yet in `main`. For Power BI there is only a [documentation annex](08_powerbi_mapping.md). Layers and contracts: [architecture](04_architecture.md). Both documents are in Spanish.

**Tools:** PostgreSQL 16 · MongoDB 7 · dbt-core · Apache Airflow 3.4 · Apache Superset 6 · Docker Compose · Python 3.12 · GitHub Actions.

### What it includes

- **Ingestion that can be repeated.** Incremental loading, files registered by their content, and an API client with retries and schema-change detection.
- **Dimensional model with history.** Dimensions that keep their versions, facts with a declared grain and 346 dbt tests (count as of 2026-12-29).
- **Visible quality.** Quarantine with rule and reason, DQ Score and alerts, instead of hiding the errors.
- **Governance and access.** Catalog, lineage, masked personal data, and each carrier seeing only its own shipments.
- **Automated operation.** Seven DAGs, backups with a test restore, and continuous integration.
- **Verifiable results.** Anyone can see the run that computed the figures, with its commit and its queries.

The detail of each part, with links to the code, and the measurements are in [capabilities and measurements](10_platform_overview.en.md).

### Dashboards

![«Operación» dashboard in Superset: three monthly lines for OTIF, OTD and In Full, and bars of OTIF by customer and by route with the 20 highest values](assets/screenshots/operations_overview.png)

*«Operación» (operations), in Superset. The bar charts only show the 20 highest values. [Rehearsal of 2026-12-28](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52405035072), synthetic data.*

![«Comercial y rentabilidad» dashboard in Superset: a note on how to read the amounts and eight monthly line charts of revenue, costs, margin, cost per shipment and invoice accuracy](assets/screenshots/commercial_profitability.png)

*«Comercial y rentabilidad» (commercial and profitability), in Superset. Amounts in Colombian pesos (COP). [Rehearsal of 2026-12-29](https://github.com/jusrojasrod/logistics-data-platform/actions/runs/52435909834), synthetic data.*

### Indicators

| Indicator | Status |
|---|---|
| **OTIF**: shipments complete and on time | 71.01 % on 2026-12-29 ([details, in Spanish](../benchmarks/results/data_story.md)) |
| **Cost per shipment**: recorded cost divided by shipments picked up | 2 114 614.04 COP on 2026-12-29 ([details, in Spanish](../benchmarks/results/data_story.md)) |
| **DQ Score**: data quality, from 0 to 100 | 80 on 2026-12-28 ([measurements, in Spanish](../benchmarks/results/actions_rehearsal.md)) |
| **OTD** and **In Full**: punctuality and complete delivery, separately | to be measured |
| **Gross margin**: revenue minus logistics cost | to be measured |
| **Empty kilometres**: distance travelled without a load | to be measured |

**To be measured** means there is no published measurement backing the figure yet. Formulas and grain: [KPI catalog, in Spanish](02_kpi_catalog.md).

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

## Technical decisions

PostgreSQL as the engine ([ADR-001](adr/ADR-001-postgresql.md)), a layered architecture ([ADR-002](adr/ADR-002-medallion.md)), dbt for transformations ([ADR-003](adr/ADR-003-dbt.md)), Airflow 3 for orchestration ([ADR-004](adr/ADR-004-airflow-3.md)) and Superset for dashboards ([ADR-005](adr/ADR-005-superset.md)), all in Spanish. The modelling decisions are in [capabilities and measurements](10_platform_overview.en.md#design-decisions).

## Pending

- Carrier scorecard.
- Measured query benchmark: the [protocol](09_performance.md) exists, with no published times.
- Published measurements of the other costs, margin, freshness and rejection rate.
- Retention-based deletion in PostgreSQL: today `raw` is archived without deleting rows.
- Deployment on Oracle Cloud and CD. Access will be private.
- Extension: GPS telemetry streaming with Redpanda and an ETA prediction model.

## Documentation

The numbered documents are in Spanish, except the last one.

[Business context](01_business_context.md) · [KPI catalog](02_kpi_catalog.md) · [Data dictionary](03_data_dictionary.md) · [Architecture](04_architecture.md) · [Data governance](05_governance_policy.md) · [Quality rules](06_quality_rules.md) · [Runbook](07_runbook.md) · [Power BI mapping](08_powerbi_mapping.md) · [Performance and benchmark](09_performance.md) · [Capabilities and measurements](10_platform_overview.en.md)

## License

MIT. See [`LICENSE`](../LICENSE).
