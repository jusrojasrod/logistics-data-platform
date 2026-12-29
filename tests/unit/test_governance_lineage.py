"""Pruebas del linaje técnico (manifiesto dbt) y de negocio (``docs/02_kpi_catalog.md``).

Sin base de datos. El manifiesto se simula con los 25 modelos publicados del
mapa de granos del catálogo (instantánea de ``information_schema``), sus
padres de ``stg`` y los cinco modelos de ``quarantine``; las pruebas con el
manifiesto real se omiten si no existe ``dbt/target/manifest.json``. El
catálogo de KPIs es el ``docs/02_kpi_catalog.md`` real.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from nexora.governance import catalog, lineage, schema

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "dbt" / "target" / "manifest.json"
DOCS_DIR = ROOT / "docs"
KPI_TEXT = lineage.kpi_catalog_path(DOCS_DIR).read_text(encoding="utf-8")

# Los 25 modelos publicados: las tablas base de core/marts en information_schema.
PUBLISHED: set[tuple[str, str]] = set(catalog.GRAINS)
QUARANTINE = (
    "api_items",
    "carrier_performance_items",
    "financial_items",
    "operational_items",
    "shipments",
)
SEEDS = ("dq_rules", "access_matrix", "kpi_targets")

# Padres publicados de algunos modelos, como en el manifiesto real.
GOLD_PARENTS: dict[str, tuple[str, ...]] = {
    "mart_operations": ("dim_customer", "dim_route", "fact_shipments"),
    "mart_commercial": (
        "fact_carrier_settlements",
        "fact_invoices",
        "fact_shipment_costs",
        "fact_shipments",
    ),
    "mart_governance": (),
    "fact_invoices": ("dim_tariff", "fact_shipments"),
    "fact_trips": ("dim_driver", "dim_vehicle"),
    "bridge_shipment_trip": ("fact_trips",),
}


def _model(name: str, model_schema: str) -> dict[str, Any]:
    return {
        "resource_type": "model",
        "schema": model_schema,
        "name": name,
        "alias": name,
        "depends_on": {"nodes": [], "macros": []},
    }


def fake_manifest() -> dict[str, Any]:
    nodes: dict[str, Any] = {}
    parent_map: dict[str, list[str]] = {}
    sources = {
        "source.nexora.raw.shipments": {"schema": "raw", "name": "shipments"},
    }
    for model_schema, name in sorted(PUBLISHED):
        uid = f"model.nexora.{name}"
        nodes[uid] = _model(name, model_schema)
        if name == "mart_data_quality":
            # Solo la semilla: las otras dos tablas de meta van con nombre literal.
            parent_map[uid] = ["seed.nexora.dq_rules"]
            continue
        gold = [f"model.nexora.{parent}" for parent in GOLD_PARENTS.get(name, ())]
        if name in GOLD_PARENTS and not GOLD_PARENTS[name] and model_schema == "marts":
            parent_map[uid] = []
            continue
        stg_uid = f"model.nexora.stg_{name}"
        nodes[stg_uid] = _model(f"stg_{name}", "stg")
        parent_map[stg_uid] = ["source.nexora.raw.shipments"]
        parent_map[uid] = [*gold, stg_uid]
    for name in QUARANTINE:
        uid = f"model.nexora.q_{name}"
        nodes[uid] = {**_model(f"q_{name}", "quarantine"), "alias": name}
        parent_map[uid] = []
    for name in SEEDS:
        nodes[f"seed.nexora.{name}"] = {"resource_type": "seed", "schema": "meta", "name": name}
    nodes["test.nexora.not_null_x"] = {"resource_type": "test", "schema": "dbt_test__audit"}
    return {"nodes": nodes, "sources": sources, "parent_map": parent_map}


def doc_kpi_ids() -> list[str]:
    """IDs de KPI de docs/02 leídos con una expresión independiente del parser."""
    return re.findall(r"^\| ([A-Z]{2}-\d{2}) \|", KPI_TEXT, flags=re.MULTILINE)


@pytest.fixture(scope="module")
def built() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return lineage.build_lineage(fake_manifest(), KPI_TEXT)


# --- Linaje técnico -------------------------------------------------------------------


def test_technical_lineage_covers_25_models(built) -> None:
    technical, _ = built
    assert len({row["model_name"] for row in technical}) == 25
    destinations = {(row["destination_schema"], row["destination_table"]) for row in technical}
    assert destinations == PUBLISHED


def test_technical_destinations_exist_in_information_schema(built) -> None:
    technical, _ = built
    assert all(
        (row["destination_schema"], row["destination_table"]) in PUBLISHED for row in technical
    )


def test_one_edge_per_parent_in_parent_map(built) -> None:
    technical, _ = built
    manifest = fake_manifest()
    expected = sum(max(1, len(manifest["parent_map"][f"model.nexora.{n}"])) for _, n in PUBLISHED)
    assert len(technical) == expected
    commercial = {
        row["source_table"] for row in technical if row["model_name"] == "mart_commercial"
    }
    assert commercial == {*GOLD_PARENTS["mart_commercial"], "stg_mart_commercial"}
    assert all(row["edge_type"] == "model" and row["kpi_id"] is None for row in technical)
    assert len({row["lineage_id"] for row in technical}) == len(technical)


def test_mart_governance_has_its_own_row_without_parents(built) -> None:
    technical, _ = built
    rows = [row for row in technical if row["model_name"] == "mart_governance"]
    assert len(rows) == 1
    row = rows[0]
    assert row["source_schema"] is None and row["source_table"] is None
    assert (row["destination_schema"], row["destination_table"]) == ("marts", "mart_governance")


def test_column_edges_only_when_manifest_exposes_them() -> None:
    manifest = fake_manifest()
    assert (
        lineage.column_edges(
            manifest["nodes"]["model.nexora.mart_operations"],
            lineage.Relation("marts", "mart_operations"),
            lineage.manifest_relations(manifest),
        )
        == []
    )
    manifest["nodes"]["model.nexora.mart_operations"]["depends_on"]["columns"] = {
        "closed_shipments": ["model.nexora.fact_shipments.closed_flag"]
    }
    rows = lineage.build_technical_lineage(manifest)
    columns = [row for row in rows if row["edge_type"] == "column"]
    assert len(columns) == 1
    assert columns[0]["source_table"] == "fact_shipments"
    assert columns[0]["source_column"] == "closed_flag"
    assert columns[0]["destination_column"] == "closed_shipments"


def test_unsupported_column_lineage_shape_stops_the_build() -> None:
    manifest = fake_manifest()
    manifest["nodes"]["model.nexora.mart_operations"]["depends_on"]["columns"] = ["closed_flag"]
    with pytest.raises(ValueError, match="no soportado"):
        lineage.build_technical_lineage(manifest)


def test_unknown_parent_stops_the_build() -> None:
    manifest = fake_manifest()
    manifest["parent_map"]["model.nexora.mart_operations"] = ["model.nexora.missing"]
    with pytest.raises(ValueError, match="no es una relación"):
        lineage.build_technical_lineage(manifest)


# --- Linaje de negocio ----------------------------------------------------------------


def test_business_lineage_has_exactly_the_27_kpis_of_docs_02(built) -> None:
    _, business = built
    ids = [row["kpi_id"] for row in business]
    assert len(doc_kpi_ids()) == 27
    assert ids == doc_kpi_ids()
    assert len(set(ids)) == 27


def test_source_tables_are_qualified_names(built) -> None:
    _, business = built
    for row in business:
        assert isinstance(row["source_tables"], list) and row["source_tables"]
        assert all(re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", name) for name in row["source_tables"])


def test_business_destination_is_first_dbt_link(built) -> None:
    _, business = built
    by_id = {row["kpi_id"]: row for row in business}
    assert by_id["OP-01"]["model_name"] == "mart_operations"
    assert by_id["OP-01"]["source_tables"] == ["core.fact_shipments"]
    assert by_id["FI-01"]["destination_table"] == "mart_commercial"
    assert by_id["DG-03"]["source_tables"] == ["meta.datasets"]
    for row in business:
        if row["destination_table"] is not None:
            assert (row["destination_schema"], row["destination_table"]) in PUBLISHED


def test_kpi_references_expand_to_their_sources(built) -> None:
    _, business = built
    by_id = {row["kpi_id"]: row for row in business}
    assert by_id["FI-04"]["source_tables"] == [
        "core.fact_carrier_settlements",
        "core.fact_shipment_costs",
    ]
    assert by_id["FI-05"]["source_tables"] == [
        "core.fact_carrier_settlements",
        "core.fact_invoices",
        "core.fact_shipment_costs",
    ]
    assert "core.fact_shipments" in by_id["FI-08"]["source_tables"]


def test_destination_is_removed_from_its_own_sources(built) -> None:
    _, business = built
    by_id = {row["kpi_id"]: row for row in business}
    # OP-09: fuente fact_trips y fact_fuel_transactions, destino fact_trips.
    assert by_id["OP-09"]["source_tables"] == ["core.fact_fuel_transactions"]
    # OP-04: la única fuente es el destino; quedan los padres de fact_shipments.
    assert by_id["OP-04"]["source_tables"] == ["stg.stg_fact_shipments"]
    for row in business:
        destination = f"{row['destination_schema']}.{row['destination_table']}"
        assert destination not in row["source_tables"]


def test_rows_without_model_link_have_no_destination(built) -> None:
    _, business = built
    by_id = {row["kpi_id"]: row for row in business}
    assert by_id["DG-05"]["model_name"] is None
    assert by_id["DG-05"]["destination_table"] is None
    assert by_id["DG-05"]["source_tables"] == ["meta.pipeline_runs"]
    # DG-02 enlaza una carpeta; la fuente `quarantine` expande sus modelos.
    assert by_id["DG-02"]["destination_table"] is None
    assert by_id["DG-02"]["source_tables"] == [f"quarantine.{name}" for name in QUARANTINE]


def test_dq_score_goes_from_the_results_to_its_mart(built) -> None:
    technical, business = built
    score = next(row for row in business if row["kpi_id"] == "DG-01")
    destination = (score["destination_schema"], score["destination_table"])
    assert destination == ("marts", "mart_data_quality")
    assert score["source_tables"] == ["meta.dq_results"]
    edges = [row for row in technical if row["model_name"] == "mart_data_quality"]
    assert [(row["source_schema"], row["source_table"]) for row in edges] == [("meta", "dq_rules")]


def test_unknown_source_stops_the_build() -> None:
    text = KPI_TEXT.replace("| `fact_trips` |", "| `fact_tripz` |", 1)
    with pytest.raises(ValueError, match="fuente desconocida 'fact_tripz'"):
        lineage.build_business_lineage(lineage.parse_kpi_catalog(text), fake_manifest())


def test_repeated_kpi_stops_the_build() -> None:
    text = KPI_TEXT.replace("| OP-02 |", "| OP-01 |", 1)
    with pytest.raises(ValueError, match="repetidos"):
        lineage.parse_kpi_catalog(text)


# --- Ciclos ---------------------------------------------------------------------------


def test_find_cycle_detects_cycles_and_self_loops() -> None:
    assert lineage.find_cycle([("a", "b"), ("b", "c")]) is None
    assert lineage.find_cycle([("a", "b"), ("b", "c"), ("c", "a")]) == ["a", "b", "c", "a"]
    assert lineage.find_cycle([("a", "a")]) == ["a", "a"]
    with pytest.raises(ValueError, match="ciclo"):
        lineage.assert_acyclic([("x", "y"), ("y", "x")], "linaje técnico")


def test_no_cycles_in_either_graph(built) -> None:
    technical, business = built
    assert lineage.technical_edges(technical)
    assert lineage.business_edges(business)
    assert lineage.find_cycle(lineage.technical_edges(technical)) is None
    assert lineage.find_cycle(lineage.business_edges(business)) is None


def test_kpi_reference_cycle_stops_the_build() -> None:
    text = KPI_TEXT.replace("| FI-02, FI-03 |", "| FI-05 |", 1)
    with pytest.raises(ValueError, match="circular"):
        lineage.build_business_lineage(lineage.parse_kpi_catalog(text), fake_manifest())


# --- Manifiesto real ------------------------------------------------------------------


@pytest.mark.skipif(not MANIFEST.exists(), reason="sin dbt/target/manifest.json (make dbt-parse)")
def test_real_manifest_lineage() -> None:
    technical, business = lineage.build_lineage(catalog.load_manifest(MANIFEST), KPI_TEXT)
    assert len({row["model_name"] for row in technical}) == 25
    assert {(r["destination_schema"], r["destination_table"]) for r in technical} == PUBLISHED
    governance = [row for row in technical if row["model_name"] == "mart_governance"]
    assert len(governance) == 1 and governance[0]["source_table"] is None
    quality = [row for row in technical if row["model_name"] == "mart_data_quality"]
    assert [(r["source_schema"], r["source_table"]) for r in quality] == [("meta", "dq_rules")]
    assert [row["kpi_id"] for row in business] == doc_kpi_ids()
    assert lineage.find_cycle(lineage.technical_edges(technical)) is None
    assert lineage.find_cycle(lineage.business_edges(business)) is None


# --- Persistencia ---------------------------------------------------------------------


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


def test_materialize_replaces_both_tables_in_one_transaction(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lineage, "load_manifest", lambda _path: fake_manifest())
    docs = tmp_path / "docs"
    docs.mkdir()
    lineage.kpi_catalog_path(docs).write_text(KPI_TEXT, encoding="utf-8")
    conn = FakeConn()
    technical, business = lineage.materialize_lineage(conn, "manifest.json", docs)
    assert business == 27 and technical >= 25
    assert conn.log[0] == ("begin", 1) and conn.log[-1] == ("end", 1)
    deletes = [entry[1] for entry in conn.log if entry[0] == "execute"]
    assert deletes == ['delete from "meta"."lineage"', 'delete from "meta"."business_lineage"']
    inserts = [entry[1] for entry in conn.log if entry[0] == "executemany"]
    assert len(inserts[0][1]) == technical and len(inserts[1][1]) == business
    columns = schema.row_columns(
        schema.BUSINESS_LINEAGE, lineage.build_lineage(fake_manifest(), KPI_TEXT)[1]
    )
    assert "source_tables" in columns
    assert all(isinstance(params[columns.index("source_tables")], list) for params in inserts[1][1])
