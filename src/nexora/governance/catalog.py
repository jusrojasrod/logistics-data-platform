"""Catalog of the published tables (``core`` and ``marts``) and their columns.

The catalog has one row per gold table (21 of ``core`` + 4 of ``marts`` = 25)
in ``meta.catalog_tables`` and one row per column in ``meta.catalog_columns``:
the 395 columns of ``core``/``marts`` plus the four PII columns of
``raw.contacts`` (``is_gold = false``), 399 in total.

Sources, without invented values:

* Tables and columns: ``information_schema`` (:func:`fetch_gold_tables`,
  :func:`fetch_columns`). ``marts.mart_governance`` and
  ``marts.mart_data_quality`` are views and count as published tables.
* Descriptions: the dbt manifest (``schema.yml``). A table or column without a
  description keeps ``NULL`` and does not count as documented. The four PII
  columns of ``raw.contacts`` have no dbt source; their description is the
  content declared in ``docs/05_governance_policy.md`` §4.
* Grain: the explicit map :data:`GRAINS`, taken from
  ``docs/03_data_dictionary.md`` (``core``: §9, §12.7 and §13 to §15;
  ``marts``: §10). A published table without a declared grain stops the
  build.
* Domain, owner and steward: the domain of each table in
  ``docs/03_data_dictionary.md`` and the owner roles of
  ``docs/02_kpi_catalog.md``.
* Classification: ``Restringido`` for the eight PII fields, ``Confidencial``
  for monetary amounts (``*_amount``) and ``Interno`` otherwise
  (``docs/05_governance_policy.md`` §3). A table takes the highest level of its
  columns.
* Retention: ``docs/05_governance_policy.md`` §5 (``core`` 24 months,
  ``marts`` indefinite, PII 24 months).
* Freshness SLO: tier T2 of ``docs/06_quality_rules.md`` §2 (< 26 h).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexora.governance.schema import (
    CATALOG_COLUMNS,
    CATALOG_TABLES,
    META_SCHEMA,
    replace_rows,
)

GOLD_SCHEMAS: tuple[str, ...] = ("core", "marts")

# Raw table with PII cataloged outside the gold layer: raw.contacts.
RAW_PII_SCHEMA: str = "raw"
RAW_PII_TABLE: str = "contacts"

# The eight PII fields (docs/05_governance_policy.md §4).
PII_COLUMNS: dict[tuple[str, str], tuple[str, ...]] = {
    ("core", "dim_driver"): ("driver_name", "driver_document", "driver_phone", "driver_email"),
    (RAW_PII_SCHEMA, RAW_PII_TABLE): (
        "customer_contact_name",
        "contact_document",
        "customer_phone",
        "customer_email",
    ),
}

# Content of the raw.contacts PII fields, as declared in docs/05 §4.
RAW_PII_DESCRIPTIONS: dict[str, str] = {
    "customer_contact_name": "Nombre del contacto",
    "contact_document": "Documento de identidad del contacto",
    "customer_phone": "Teléfono",
    "customer_email": "Correo electrónico",
}

CLASSIFICATION_INTERNAL: str = "Interno"
CLASSIFICATION_CONFIDENTIAL: str = "Confidencial"
CLASSIFICATION_RESTRICTED: str = "Restringido"
CLASSIFICATION_LEVELS: tuple[str, ...] = (
    CLASSIFICATION_INTERNAL,
    CLASSIFICATION_CONFIDENTIAL,
    CLASSIFICATION_RESTRICTED,
)

MONETARY_COLUMN = re.compile(r"(^|_)amount$")

DOMAIN_OPERATIONS: str = "Operación"
DOMAIN_FINANCE: str = "Finanzas"
DOMAIN_GOVERNANCE: str = "Gobierno"

OWNER_OPERATIONS: str = "Data Owner de Operaciones"
OWNER_FINANCE: str = "Data Owner de Finanzas"
STEWARD_ROLE: str = "Data Steward de Datos y gobierno"

# Owner role of each domain, from the "Dueño" column of docs/02.
DOMAIN_OWNERS: dict[str, str] = {
    DOMAIN_OPERATIONS: OWNER_OPERATIONS,
    DOMAIN_FINANCE: OWNER_FINANCE,
    DOMAIN_GOVERNANCE: STEWARD_ROLE,
}

RETENTION_CORE: str = "24 meses"
RETENTION_MARTS: str = "Indefinida"
RETENTION_RAW: str = "24 meses"
RETENTION_PII: str = "24 meses"
RETENTION_BY_LAYER: dict[str, str] = {
    "core": RETENTION_CORE,
    "marts": RETENTION_MARTS,
    "raw": RETENTION_RAW,
}

# Tier T2 of docs/06 §2: < 26 h.
FRESHNESS_SLO_MINUTES: int = 26 * 60

# Declared grain of the 25 published tables (docs/03_data_dictionary.md:
# core in §9, §12.7 and §13 to §15; marts in §10).
GRAINS: dict[tuple[str, str], str] = {
    ("core", "bridge_shipment_trip"): (
        "Un envío en un tramo de un viaje (shipment_id, trip_id, leg_sequence)"
    ),
    ("core", "core_api__carrier_incidents"): (
        "Un elemento válido de la vía API (run_id, endpoint, page, item_index)"
    ),
    ("core", "core_api__shipment_events"): (
        "Un elemento válido de la vía API (run_id, endpoint, page, item_index)"
    ),
    ("core", "core_api__shipments"): (
        "Un elemento válido de la vía API (run_id, endpoint, page, item_index)"
    ),
    ("core", "dim_carrier"): "Una versión de un carrier (carrier_key)",
    ("core", "dim_customer"): "Una versión de un cliente (customer_key)",
    ("core", "dim_date"): "Un día del calendario (date_key)",
    ("core", "dim_driver"): "Una versión de un conductor (driver_key)",
    ("core", "dim_route"): "Una ruta por id natural (route_key)",
    ("core", "dim_service_type"): "Un tipo de servicio por id natural (service_type_key)",
    ("core", "dim_tariff"): "Una versión de una tarifa (tariff_key)",
    ("core", "dim_vehicle"): "Una versión de un vehículo (vehicle_key)",
    ("core", "fact_carrier_incidents"): "Una incidencia (incident_id)",
    ("core", "fact_carrier_settlements"): (
        "Una línea de liquidación de un envío × carrier × concepto (settlement_line_id)"
    ),
    ("core", "fact_carrier_tenders"): "Una oferta de viaje (tender_id)",
    ("core", "fact_fuel_transactions"): "Una compra de combustible (fuel_txn_id)",
    ("core", "fact_invoices"): "Una línea de factura (invoice_line_id)",
    ("core", "fact_shipment_costs"): "Un envío × componente de costo (shipment_cost_id)",
    ("core", "fact_shipment_events"): "Un evento de un envío (event_id)",
    ("core", "fact_shipments"): "Un envío (shipment_id)",
    ("core", "fact_trips"): "Un viaje (trip_id)",
    ("marts", "mart_commercial"): (
        "Una combinación observada de month × customer_key × route_key × currency_code"
    ),
    ("marts", "mart_data_quality"): (
        "Una medición de una regla en un dataset (run_id, rule_id, dataset_name)"
    ),
    ("marts", "mart_governance"): "Una combinación observada de dataset_name × day",
    ("marts", "mart_operations"): (
        "Una combinación observada de pickup_date × customer_key × route_key"
    ),
}

# Domain of each published table, following the sections of docs/03.
TABLE_DOMAINS: dict[tuple[str, str], str] = {
    **{key: DOMAIN_OPERATIONS for key in GRAINS},
    ("core", "dim_tariff"): DOMAIN_FINANCE,
    ("core", "fact_invoices"): DOMAIN_FINANCE,
    ("core", "fact_carrier_settlements"): DOMAIN_FINANCE,
    ("core", "fact_shipment_costs"): DOMAIN_FINANCE,
    ("marts", "mart_commercial"): DOMAIN_FINANCE,
    ("marts", "mart_data_quality"): DOMAIN_GOVERNANCE,
    ("marts", "mart_governance"): DOMAIN_GOVERNANCE,
    # raw.contacts holds the customer contacts, like core.dim_customer.
    (RAW_PII_SCHEMA, RAW_PII_TABLE): DOMAIN_OPERATIONS,
}

GOLD_TABLES_QUERY: str = (
    "select table_schema, table_name from information_schema.tables "
    "where table_schema in ('core', 'marts') and table_type in ('BASE TABLE', 'VIEW') "
    "order by table_schema, table_name"
)

COLUMNS_QUERY: str = (
    "select table_schema, table_name, column_name, ordinal_position, data_type "
    "from information_schema.columns "
    "where table_schema in ('core', 'marts') "
    "or (table_schema = 'raw' and table_name = 'contacts' and column_name = any(%s)) "
    "order by table_schema, table_name, ordinal_position"
)


@dataclass(frozen=True)
class ColumnInfo:
    """A column as seen in ``information_schema.columns``."""

    table_schema: str
    table_name: str
    column_name: str
    ordinal_position: int
    data_type: str


@dataclass(frozen=True)
class ModelDoc:
    """Descriptions of one dbt model: the table and its documented columns."""

    description: str | None
    columns: dict[str, str]


def _clean(text: Any) -> str | None:
    if text is None:
        return None
    value = str(text).strip()
    return value or None


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Read the dbt manifest (``dbt/target/manifest.json``)."""
    with Path(path).open(encoding="utf-8") as handle:
        return json.load(handle)


def manifest_docs(manifest: Mapping[str, Any]) -> dict[tuple[str, str], ModelDoc]:
    """Return the descriptions of the ``core`` and ``marts`` models of the manifest.

    The key is ``(schema, relation name)``; the relation name is the model alias.
    Empty descriptions become ``None``.
    """
    docs: dict[tuple[str, str], ModelDoc] = {}
    for node in manifest.get("nodes", {}).values():
        if node.get("resource_type") != "model" or node.get("schema") not in GOLD_SCHEMAS:
            continue
        name = node.get("alias") or node["name"]
        columns = {
            column_name: description
            for column_name, column in (node.get("columns") or {}).items()
            if (description := _clean(column.get("description"))) is not None
        }
        docs[(node["schema"], name)] = ModelDoc(_clean(node.get("description")), columns)
    return docs


def is_pii(table_schema: str, table_name: str, column_name: str) -> bool:
    """Return whether the column is one of the eight PII fields."""
    return column_name in PII_COLUMNS.get((table_schema, table_name), ())


def classify_column(table_schema: str, table_name: str, column_name: str) -> str:
    """Return the classification of one column (docs/05 §3)."""
    if is_pii(table_schema, table_name, column_name):
        return CLASSIFICATION_RESTRICTED
    if MONETARY_COLUMN.search(column_name):
        return CLASSIFICATION_CONFIDENTIAL
    return CLASSIFICATION_INTERNAL


def highest_classification(levels: Iterable[str]) -> str:
    """Return the most restrictive classification of ``levels`` (``Interno`` if empty)."""
    return max(levels, key=CLASSIFICATION_LEVELS.index, default=CLASSIFICATION_INTERNAL)


def column_retention(table_schema: str, table_name: str, column_name: str) -> str:
    """Return the retention of one column: PII 24 months, otherwise that of its layer."""
    if is_pii(table_schema, table_name, column_name):
        return RETENTION_PII
    return RETENTION_BY_LAYER[table_schema]


def _domain(table_schema: str, table_name: str) -> str:
    try:
        return TABLE_DOMAINS[(table_schema, table_name)]
    except KeyError:
        raise ValueError(f"{table_schema}.{table_name} no tiene dominio declarado") from None


def build_catalog(
    gold_tables: Iterable[tuple[str, str]],
    columns: Iterable[ColumnInfo],
    docs: Mapping[tuple[str, str], ModelDoc],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build the rows of ``meta.catalog_tables`` and ``meta.catalog_columns``.

    ``gold_tables`` are the base tables of ``core``/``marts`` and ``columns``
    the rows of ``information_schema.columns`` (gold columns and the PII
    columns of ``raw.contacts``). The set of gold tables must match
    :data:`GRAINS` exactly: a table without declared grain, or a declared one
    that does not exist, raises :class:`ValueError`. Columns of other raw
    tables, or non-PII columns of ``raw.contacts``, are ignored.
    """
    tables = sorted(set(gold_tables))
    unknown = [f"{s}.{t}" for s, t in tables if (s, t) not in GRAINS]
    if unknown:
        raise ValueError(f"tablas publicadas sin grano declarado: {unknown}")
    absent = sorted(f"{s}.{t}" for s, t in set(GRAINS) - set(tables))
    if absent:
        raise ValueError(f"tablas declaradas que no existen: {absent}")

    gold = set(tables)
    column_rows: list[dict[str, Any]] = []
    levels: dict[tuple[str, str], list[str]] = {key: [] for key in tables}
    for info in sorted(columns, key=lambda c: (c.table_schema, c.table_name, c.ordinal_position)):
        key = (info.table_schema, info.table_name)
        is_gold = key in gold
        pii = is_pii(info.table_schema, info.table_name, info.column_name)
        if not is_gold and not (key == (RAW_PII_SCHEMA, RAW_PII_TABLE) and pii):
            continue
        domain = _domain(*key)
        classification = classify_column(*key, info.column_name)
        if is_gold:
            levels[key].append(classification)
            description = docs.get(key, ModelDoc(None, {})).columns.get(info.column_name)
        else:
            description = RAW_PII_DESCRIPTIONS.get(info.column_name)
        column_rows.append(
            {
                "table_schema": info.table_schema,
                "table_name": info.table_name,
                "column_name": info.column_name,
                "ordinal_position": info.ordinal_position,
                "data_type": info.data_type,
                "layer": info.table_schema,
                "domain": domain,
                "is_gold": is_gold,
                "description": description,
                "classification": classification,
                "is_pii": pii,
                "owner_role": DOMAIN_OWNERS[domain],
                "steward_role": STEWARD_ROLE,
                "retention": column_retention(*key, info.column_name),
                "freshness_slo_minutes": FRESHNESS_SLO_MINUTES,
            }
        )

    table_rows: list[dict[str, Any]] = []
    for table_schema, table_name in tables:
        key = (table_schema, table_name)
        domain = _domain(*key)
        doc = docs.get(key)
        table_rows.append(
            {
                "table_schema": table_schema,
                "table_name": table_name,
                "layer": table_schema,
                "domain": domain,
                "grain": GRAINS[key],
                "description": doc.description if doc else None,
                "owner_role": DOMAIN_OWNERS[domain],
                "steward_role": STEWARD_ROLE,
                "classification": highest_classification(levels[key]),
                "retention": RETENTION_BY_LAYER[table_schema],
                "freshness_slo_minutes": FRESHNESS_SLO_MINUTES,
            }
        )
    return table_rows, column_rows


def raw_pii_columns() -> list[str]:
    """Return the names of the PII columns of ``raw.contacts``."""
    return list(PII_COLUMNS[(RAW_PII_SCHEMA, RAW_PII_TABLE)])


def fetch_gold_tables(conn: Any) -> list[tuple[str, str]]:
    """Read the tables and views of ``core`` and ``marts`` from ``information_schema``."""
    with conn.cursor() as cur:
        cur.execute(GOLD_TABLES_QUERY)
        return [(row[0], row[1]) for row in cur.fetchall()]


def fetch_columns(conn: Any) -> list[ColumnInfo]:
    """Read the columns of ``core``/``marts`` and the PII columns of ``raw.contacts``."""
    with conn.cursor() as cur:
        cur.execute(COLUMNS_QUERY, (raw_pii_columns(),))
        return [ColumnInfo(*row) for row in cur.fetchall()]


def materialize_catalog(
    conn: Any, manifest_path: str | Path, schema: str = META_SCHEMA
) -> tuple[int, int]:
    """Rewrite ``catalog_tables`` and ``catalog_columns`` in one transaction.

    The tables must exist (:func:`nexora.governance.schema.ensure_tables`).
    Returns the number of table rows and column rows written.
    """
    docs = manifest_docs(load_manifest(manifest_path))
    table_rows, column_rows = build_catalog(fetch_gold_tables(conn), fetch_columns(conn), docs)
    with conn.transaction():
        replace_rows(conn, CATALOG_TABLES, table_rows, schema)
        replace_rows(conn, CATALOG_COLUMNS, column_rows, schema)
    return len(table_rows), len(column_rows)
