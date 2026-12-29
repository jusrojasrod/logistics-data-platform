"""Pruebas del catálogo de gobierno y del DDL de las tablas derivadas de ``meta``.

Sin base de datos: las columnas de ``information_schema`` se simulan con una
instantánea de las 25 tablas de ``core``/``marts`` (395 columnas) y las de
``raw.contacts``; el manifiesto se simula con las descripciones mínimas.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from nexora.governance import catalog, schema
from nexora.governance.catalog import ColumnInfo, ModelDoc

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "dbt" / "target" / "manifest.json"

# Instantánea de information_schema.columns de core y marts (orden ordinal).
GOLD_COLUMNS: dict[tuple[str, str], str] = {
    (
        "core",
        "bridge_shipment_trip",
    ): "shipment_id trip_id leg_sequence loaded_km weight_kg volume_m3 allocation_method run_id source_system source_file source_file_hash ingested_at empty_km_allocated",
    (
        "core",
        "core_api__carrier_incidents",
    ): "incident_id shipment_id carrier_id incident_type severity damage_flag reported_ts responded_ts resolved_ts run_id source_system endpoint page payload_sha256 ingested_at dataset_name source_key item_index",
    (
        "core",
        "core_api__shipment_events",
    ): "event_id shipment_id event_ts event_type location_city latitude longitude severity run_id source_system endpoint page payload_sha256 ingested_at dataset_name source_key item_index",
    (
        "core",
        "core_api__shipments",
    ): "shipment_id customer_id carrier_id route_id service_type_id pickup_ts pickup_date promised_delivery_ts picked_up_at delivered_at ordered_qty delivered_qty ordered_weight_kg delivered_weight_kg definitive_failure_flag run_id source_system endpoint page payload_sha256 ingested_at dataset_name source_key item_index",
    (
        "core",
        "dim_carrier",
    ): "carrier_key carrier_id carrier_name carrier_type service_level rate_index",
    (
        "core",
        "dim_customer",
    ): "customer_key customer_id customer_name segment industry region city payment_term_days",
    (
        "core",
        "dim_date",
    ): "date_key year_number quarter_number month_number iso_year_number iso_week_number day_of_week_number",
    (
        "core",
        "dim_driver",
    ): "driver_id carrier_id driver_name driver_document driver_phone driver_email license_type hire_date base_city valid_from is_current version is_inferred run_id source_system source_file source_file_hash ingested_at valid_to driver_key",
    (
        "core",
        "dim_route",
    ): "route_key route_id origin_city destination_city distance_km estimated_hours road_type",
    ("core", "dim_service_type"): "service_type_key service_type_id service_type_name sla_hours",
    (
        "core",
        "dim_tariff",
    ): "tariff_id customer_id route_id service_type_id base_amount per_km_amount fuel_surcharge_pct currency_code valid_from run_id source_system source_file source_file_hash ingested_at copy_rank valid_to is_current tariff_key",
    (
        "core",
        "dim_vehicle",
    ): "vehicle_id carrier_id plate vehicle_type capacity_kg capacity_m3 fuel_type km_per_gallon purchase_date valid_from is_current version is_inferred run_id source_system source_file source_file_hash ingested_at valid_to vehicle_key",
    (
        "core",
        "fact_carrier_incidents",
    ): "incident_id shipment_id carrier_id carrier_key incident_type severity damage_flag claim_amount currency_code reported_ts responded_ts resolved_ts response_minutes resolution_minutes run_id source_system source_file source_file_hash ingested_at",
    (
        "core",
        "fact_carrier_settlements",
    ): "settlement_line_id settlement_id shipment_id carrier_id carrier_key customer_id customer_key route_id route_key service_type_id service_type_key concept settled_date payable_amount deduction_amount fuel_surcharge_amount settlement_status currency_code",
    (
        "core",
        "fact_carrier_tenders",
    ): "tender_id shipment_id carrier_id carrier_key offered_ts responded_ts response_status offered_rate_amount accepted_rate_amount currency_code accepted_flag response_minutes run_id source_system source_file source_file_hash ingested_at",
    (
        "core",
        "fact_fuel_transactions",
    ): "fuel_txn_id trip_id vehicle_id driver_id txn_ts station_city gallons price_per_gallon_amount total_amount currency_code odometer_km run_id source_system source_file source_file_hash ingested_at vehicle_key driver_key",
    (
        "core",
        "fact_invoices",
    ): "invoice_line_id invoice_id shipment_id line_number concept tariff_amount billed_revenue_amount tax_amount currency_code invoice_date due_date invoice_status total_amount payment_id paid_date payment_amount payment_method customer_id carrier_id route_id service_type_id pickup_date customer_key carrier_key route_key service_type_key tariff_key variance_amount payment_days",
    (
        "core",
        "fact_shipment_costs",
    ): "shipment_cost_id shipment_id carrier_id carrier_key customer_id customer_key route_id route_key service_type_id service_type_key cost_component cost_date cost_amount cost_center currency_code",
    (
        "core",
        "fact_shipment_events",
    ): "event_id shipment_id event_ts event_type location_city latitude longitude severity run_id source_system source_file source_file_hash ingested_at",
    (
        "core",
        "fact_shipments",
    ): "shipment_id customer_key carrier_key route_key service_type_key customer_id carrier_id route_id service_type_id pickup_date pickup_ts promised_delivery_ts picked_up_at delivered_at ordered_qty delivered_qty ordered_weight_kg delivered_weight_kg closed_flag on_time_flag in_full_flag otif_flag",
    (
        "core",
        "fact_trips",
    ): "trip_id carrier_id vehicle_id driver_id trip_type origin_city start_ts end_ts distance_km empty_km stopped_minutes fuel_gallons run_id source_system source_file source_file_hash ingested_at carrier_key vehicle_key driver_key",
    (
        "marts",
        "mart_commercial",
    ): "month customer_key route_key currency_code shipment_count closed_shipments otif_shipments on_time_shipments in_full_shipments invoice_line_count billed_revenue_amount invoice_tariff_amount invoice_tax_amount invoice_tariff_positive_amount invoice_variance_abs_amount settlement_line_count settlement_payable_amount settlement_deduction_amount settlement_fuel_surcharge_amount carrier_cost_amount shipment_cost_line_count own_fleet_cost_amount",
    (
        "marts",
        "mart_data_quality",
    ): "run_id rule_id dataset_name measured_on measured_at component value threshold rows_evaluated rule_name result is_latest_measurement",
    (
        "marts",
        "mart_governance",
    ): "dataset_name day source_system tier description description_present freshness_slo_minutes dataset_updated_at first_run_started_at last_run_finished_at runs_total runs_ok runs_failed runs_blocked runs_with_error pages_total documents_total drift_count_total",
    (
        "marts",
        "mart_operations",
    ): "pickup_date customer_key route_key customer_id route_id closed_shipments otif_shipments on_time_shipments in_full_shipments route_label",
}

RAW_CONTACTS_COLUMNS: str = (
    "contact_id customer_id customer_contact_name contact_role contact_document "
    "customer_phone customer_email city run_id source_system source_file "
    "source_file_hash ingested_at"
)

EXPECTED_PII: set[tuple[str, str, str]] = {
    ("core", "dim_driver", "driver_name"),
    ("core", "dim_driver", "driver_document"),
    ("core", "dim_driver", "driver_phone"),
    ("core", "dim_driver", "driver_email"),
    ("raw", "contacts", "customer_contact_name"),
    ("raw", "contacts", "contact_document"),
    ("raw", "contacts", "customer_phone"),
    ("raw", "contacts", "customer_email"),
}


def _columns(table_schema: str, table_name: str, names: str) -> list[ColumnInfo]:
    return [
        ColumnInfo(table_schema, table_name, name, position, "text")
        for position, name in enumerate(names.split(), start=1)
    ]


def information_schema_columns(include_all_raw: bool = False) -> list[ColumnInfo]:
    """Columnas de oro más las PII de raw.contacts (o todas, para probar el filtro)."""
    rows = [info for (s, t), names in GOLD_COLUMNS.items() for info in _columns(s, t, names)]
    raw = _columns("raw", "contacts", RAW_CONTACTS_COLUMNS)
    if not include_all_raw:
        raw = [info for info in raw if info.column_name in catalog.raw_pii_columns()]
    return rows + raw


def documented() -> dict[tuple[str, str], ModelDoc]:
    return {key: ModelDoc(f"Tabla {key[1]}", {}) for key in GOLD_COLUMNS}


@pytest.fixture
def built() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return catalog.build_catalog(list(GOLD_COLUMNS), information_schema_columns(), documented())


def test_snapshot_has_25_tables_and_395_columns() -> None:
    assert len(GOLD_COLUMNS) == 25
    assert sum(len(names.split()) for names in GOLD_COLUMNS.values()) == 395
    assert {s for s, _ in GOLD_COLUMNS} == {"core", "marts"}
    assert sum(1 for s, _ in GOLD_COLUMNS if s == "core") == 21


def test_grain_map_covers_the_25_gold_tables_with_non_empty_grain() -> None:
    assert set(catalog.GRAINS) == set(GOLD_COLUMNS)
    assert all(grain.strip() for grain in catalog.GRAINS.values())


def test_catalog_has_25_tables_and_399_columns(built) -> None:
    tables, columns = built
    assert len(tables) == 25
    assert len(columns) == 399
    gold = [row for row in columns if row["is_gold"]]
    raw = [row for row in columns if not row["is_gold"]]
    assert len(gold) == 395
    assert len(raw) == 4
    assert {(row["table_schema"], row["table_name"]) for row in raw} == {("raw", "contacts")}
    assert all(row["grain"].strip() for row in tables)


def test_catalog_ignores_non_pii_raw_columns() -> None:
    tables, columns = catalog.build_catalog(
        list(GOLD_COLUMNS), information_schema_columns(include_all_raw=True), documented()
    )
    assert len(tables) == 25
    assert len(columns) == 399


def test_exactly_eight_pii_fields_restricted(built) -> None:
    _, columns = built
    pii = {(r["table_schema"], r["table_name"], r["column_name"]) for r in columns if r["is_pii"]}
    assert pii == EXPECTED_PII
    for row in columns:
        if row["is_pii"]:
            assert row["classification"] == "Restringido"
            assert row["retention"] == "24 meses"
        else:
            assert row["classification"] in {"Interno", "Confidencial"}


def test_monetary_columns_are_confidential(built) -> None:
    _, columns = built
    by_name = {(r["table_name"], r["column_name"]): r["classification"] for r in columns}
    assert by_name[("fact_invoices", "billed_revenue_amount")] == "Confidencial"
    assert by_name[("mart_commercial", "own_fleet_cost_amount")] == "Confidencial"
    assert by_name[("fact_shipments", "shipment_id")] == "Interno"
    assert by_name[("fact_shipments", "delivered_weight_kg")] == "Interno"


def test_table_classification_takes_highest_level(built) -> None:
    tables, _ = built
    by_table = {(r["table_schema"], r["table_name"]): r["classification"] for r in tables}
    assert by_table[("core", "dim_driver")] == "Restringido"
    assert by_table[("core", "fact_invoices")] == "Confidencial"
    assert by_table[("marts", "mart_operations")] == "Interno"
    assert set(by_table.values()) <= set(catalog.CLASSIFICATION_LEVELS)


def test_no_nulls_in_required_columns(built) -> None:
    tables, columns = built
    for row in columns:
        for field in ("classification", "owner_role", "steward_role", "retention", "domain"):
            assert row[field], (row["table_name"], row["column_name"], field)
        assert row["freshness_slo_minutes"] == 1560
    for row in tables:
        for field in ("grain", "domain", "owner_role", "steward_role", "classification"):
            assert row[field], (row["table_name"], field)
        assert row["freshness_slo_minutes"] == 1560


def test_owners_retention_and_domains(built) -> None:
    tables, columns = built
    owners = {
        "Data Owner de Operaciones",
        "Data Owner de Finanzas",
        "Data Steward de Datos y gobierno",
    }
    assert {row["owner_role"] for row in tables} <= owners
    assert {row["steward_role"] for row in tables} == {"Data Steward de Datos y gobierno"}
    by_table = {(r["table_schema"], r["table_name"]): r for r in tables}
    assert by_table[("core", "fact_invoices")]["owner_role"] == "Data Owner de Finanzas"
    assert by_table[("core", "fact_shipments")]["owner_role"] == "Data Owner de Operaciones"
    assert by_table[("marts", "mart_governance")]["domain"] == "Gobierno"
    assert by_table[("marts", "mart_data_quality")]["domain"] == "Gobierno"
    assert {r["retention"] for r in tables if r["table_schema"] == "core"} == {"24 meses"}
    assert {r["retention"] for r in tables if r["table_schema"] == "marts"} == {"Indefinida"}
    assert {r["layer"] for r in columns} == {"core", "marts", "raw"}


def test_descriptions_come_from_manifest_or_stay_null() -> None:
    manifest = {
        "nodes": {
            "model.nexora.fact_trips": {
                "resource_type": "model",
                "schema": "core",
                "name": "fact_trips",
                "alias": "fact_trips",
                "description": "Hecho de viajes.",
                "columns": {
                    "trip_id": {"description": "Identificador del viaje"},
                    "carrier_id": {"description": "   "},
                },
            },
            "model.nexora.dim_date": {
                "resource_type": "model",
                "schema": "core",
                "name": "dim_date",
                "description": "",
                "columns": {},
            },
            "model.nexora.stg_x": {
                "resource_type": "model",
                "schema": "stg",
                "name": "stg_x",
                "description": "staging",
                "columns": {},
            },
        }
    }
    docs = catalog.manifest_docs(manifest)
    assert set(docs) == {("core", "fact_trips"), ("core", "dim_date")}
    assert docs[("core", "dim_date")].description is None
    tables, columns = catalog.build_catalog(list(GOLD_COLUMNS), information_schema_columns(), docs)
    by_table = {r["table_name"]: r["description"] for r in tables}
    assert by_table["fact_trips"] == "Hecho de viajes."
    assert by_table["dim_date"] is None
    assert by_table["fact_shipments"] is None
    by_column = {(r["table_name"], r["column_name"]): r["description"] for r in columns}
    assert by_column[("fact_trips", "trip_id")] == "Identificador del viaje"
    assert by_column[("fact_trips", "carrier_id")] is None
    assert by_column[("contacts", "customer_email")] == "Correo electrónico"


def test_unknown_or_missing_gold_table_raises() -> None:
    columns = information_schema_columns()
    with pytest.raises(ValueError, match="sin grano"):
        catalog.build_catalog([*GOLD_COLUMNS, ("core", "fact_new")], columns, documented())
    with pytest.raises(ValueError, match="no existen"):
        catalog.build_catalog(list(GOLD_COLUMNS)[1:], columns, documented())


class SqliteConnection:
    """Ejecuta de verdad la consulta sobre un ``information_schema`` en memoria."""

    def __init__(self, tables: list[tuple[str, str, str]]) -> None:
        self._db = sqlite3.connect(":memory:")
        self._db.execute("attach ':memory:' as information_schema")
        self._db.execute(
            "create table information_schema.tables (table_schema, table_name, table_type)"
        )
        self._db.executemany("insert into information_schema.tables values (?, ?, ?)", tables)

    def cursor(self) -> closing:
        return closing(self._db.cursor())


def test_published_views_are_cataloged_and_other_relations_are_not() -> None:
    """Las dos vistas de gobierno cuentan entre las 25 tablas publicadas."""
    views = {("marts", "mart_data_quality"), ("marts", "mart_governance")}
    published = [(*key, "VIEW" if key in views else "BASE TABLE") for key in GOLD_COLUMNS]
    others = [
        ("stg", "stg_tms__shipments", "VIEW"),
        ("raw", "contacts", "BASE TABLE"),
        ("marts", "external_copy", "FOREIGN"),
    ]

    found = catalog.fetch_gold_tables(SqliteConnection(others + published[::-1]))

    assert found == sorted(GOLD_COLUMNS)
    assert views <= set(found)
    assert len(found) == 25


@pytest.mark.skipif(not MANIFEST.exists(), reason="sin dbt/target/manifest.json (make dbt-parse)")
def test_real_manifest_models_match_grain_map() -> None:
    docs = catalog.manifest_docs(catalog.load_manifest(MANIFEST))
    assert set(docs) == set(catalog.GRAINS)
    assert all(doc.description for doc in docs.values())


# --- DDL de las seis tablas derivadas -------------------------------------------------


def _ddl_columns(table: schema.MetaTable) -> tuple[list[str], list[str]]:
    ddl = schema.create_statement(table).as_string(None)
    body = ddl[ddl.index("(") + 1 : ddl.rindex(")")]
    lines = [line.strip().rstrip(",") for line in body.splitlines() if line.strip()]
    key_line = next(line for line in lines if line.startswith("primary key"))
    key = [part.strip() for part in key_line[key_line.index("(") + 1 : -1].split(",")]
    columns = [line.split()[0] for line in lines if not line.startswith("primary key")]
    return columns, key


def test_six_derived_tables_are_idempotent() -> None:
    names = [table.name for table in schema.DERIVED_TABLES]
    assert names == [
        "catalog_tables",
        "catalog_columns",
        "lineage",
        "business_lineage",
        "dq_results",
        "dq_alerts",
    ]
    statements = [s.as_string(None) for s in schema.create_statements()]
    assert len(statements) == 6
    for name, ddl in zip(names, statements, strict=True):
        assert ddl.startswith(f'create table if not exists "meta"."{name}" (')


@pytest.mark.parametrize("table", schema.DERIVED_TABLES, ids=lambda t: t.name)
def test_ddl_matches_declared_columns_and_key(table: schema.MetaTable) -> None:
    columns, key = _ddl_columns(table)
    assert tuple(columns) == table.columns
    assert tuple(key) == table.primary_key


def test_dq_results_and_dq_alerts_follow_plan_contract() -> None:
    assert schema.DQ_RESULTS.primary_key == ("run_id", "rule_id", "dataset_name")
    assert schema.DQ_RESULTS.columns == (
        "run_id",
        "rule_id",
        "dataset_name",
        "component",
        "value",
        "rows_evaluated",
        "measured_on",
        "artifact",
        "created_at",
    )
    assert schema.DQ_ALERTS.primary_key == ("alert_id",)
    assert schema.DQ_ALERTS.columns == (
        "alert_id",
        "run_id",
        "rule_id",
        "dataset_name",
        "observed_value",
        "threshold",
        "severity",
        "action",
        "message",
        "created_at",
        "notified_at",
    )


def test_catalog_contracts_and_row_keys(built) -> None:
    tables, columns = built
    assert schema.CATALOG_TABLES.primary_key == ("table_schema", "table_name")
    assert schema.CATALOG_COLUMNS.primary_key == ("table_schema", "table_name", "column_name")
    assert set(tables[0]) == set(schema.CATALOG_TABLES.columns)
    assert set(columns[0]) == set(schema.CATALOG_COLUMNS.columns)
    assert schema.BUSINESS_LINEAGE.primary_key == ("kpi_id",)
    assert schema.LINEAGE.primary_key == ("lineage_id",)
    keys = {(r["table_schema"], r["table_name"], r["column_name"]) for r in columns}
    assert len(keys) == len(columns)


def test_upsert_statement_updates_non_key_columns() -> None:
    text = schema.upsert_statement(
        schema.DQ_ALERTS, ["alert_id", "run_id", "rule_id", "dataset_name"]
    ).as_string(None)
    assert text.startswith('insert into "meta"."dq_alerts" ("alert_id", "run_id"')
    assert 'on conflict ("alert_id") do update set "run_id" = excluded."run_id"' in text
    with pytest.raises(ValueError, match="clave"):
        schema.upsert_statement(schema.DQ_RESULTS, ["run_id", "rule_id", "value"])
    with pytest.raises(ValueError, match="desconocidas"):
        schema.insert_statement(schema.DQ_RESULTS, ["run_id", "nope"])


class FakeCursor:
    def __init__(self, log: list[tuple[str, Any]]) -> None:
        self.log = log

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: Any, params: Any = None) -> None:
        self.log.append(("execute", statement.as_string(None)))

    def executemany(self, statement: Any, params: Any) -> None:
        self.log.append(("executemany", (statement.as_string(None), list(params))))


class FakeConn:
    def __init__(self) -> None:
        self.log: list[tuple[str, Any]] = []
        self.depth = 0

    @contextmanager
    def transaction(self):
        self.depth += 1
        self.log.append(("begin", self.depth))
        try:
            yield
        finally:
            self.log.append(("end", self.depth))
            self.depth -= 1

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.log)


def test_replace_rows_deletes_then_inserts_in_one_transaction(built) -> None:
    tables, _ = built
    conn = FakeConn()
    assert schema.replace_rows(conn, schema.CATALOG_TABLES, tables) == 25
    kinds = [entry[0] for entry in conn.log]
    assert kinds == ["begin", "execute", "executemany", "end"]
    assert conn.log[1][1] == 'delete from "meta"."catalog_tables"'
    statement, params = conn.log[2][1]
    assert statement.startswith('insert into "meta"."catalog_tables" ("table_schema"')
    assert len(params) == 25
    assert len(params[0]) == len(schema.CATALOG_TABLES.columns)


def test_ensure_tables_runs_six_create_statements() -> None:
    conn = FakeConn()
    schema.ensure_tables(conn)
    ddl = [entry[1] for entry in conn.log if entry[0] == "execute"]
    assert len(ddl) == 6
    assert all(re.match(r'create table if not exists "meta"\.', text) for text in ddl)


def test_row_columns_rejects_inconsistent_rows() -> None:
    with pytest.raises(ValueError, match="mismas columnas"):
        schema.row_columns(schema.DQ_RESULTS, [{"run_id": "a"}, {"rule_id": "b"}])
    assert schema.upsert_rows(FakeConn(), schema.DQ_RESULTS, []) == 0
