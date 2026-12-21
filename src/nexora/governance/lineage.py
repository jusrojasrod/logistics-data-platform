"""Technical and business lineage of the published models.

Two graphs, both rewritten on every run (idempotent):

* ``meta.lineage`` (technical): one edge per parent of each of the 24 published
  models (``core`` + ``marts``) in the ``parent_map`` of the dbt manifest
  (``dbt/target/manifest.json``). A model without parents (today
  ``mart_governance``, which reads ``meta`` with plain SQL) gets its own row
  with a null source. Column-to-column edges are written only when the model
  exposes ``depends_on.columns``; the current manifest does not.
* ``meta.business_lineage`` (business): one row per KPI of the tables of
  ``docs/02_kpi_catalog.md``. The destination is the model of the first dbt
  link of the row; ``source_tables`` is the ``text[]`` of qualified names
  ``schema.table`` resolved from the ``Fuente`` column.

Resolution of the ``Fuente`` column, without invented values:

* ``schema.table`` tokens are kept as they are.
* Bare names resolve to the model, seed or source of the manifest with that
  name; a bare schema name (``quarantine``) expands to every model of that
  schema. An unknown or ambiguous name stops the build.
* KPI references (``FI-02, FI-03``) expand to the sources of those KPIs.
* Tokens that are not identifiers (for example a hyphenated label) are ignored.
* The destination itself is removed from its sources, so that a KPI computed on
  its own source table does not create a self-loop; if nothing remains, the
  sources are the parents of the destination model in ``parent_map``.

A link to a folder instead of a ``.sql`` model, or a row without link, leaves
the KPI without destination model. Both graphs are checked for cycles before
they are written.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from nexora.governance.catalog import GOLD_SCHEMAS, load_manifest
from nexora.governance.schema import BUSINESS_LINEAGE, LINEAGE, META_SCHEMA, replace_rows

KPI_CATALOG_FILE: str = "02_kpi_catalog.md"

EDGE_MODEL: str = "model"
EDGE_COLUMN: str = "column"

RELATION_RESOURCE_TYPES: tuple[str, ...] = ("model", "seed", "snapshot")

KPI_ID = re.compile(r"^[A-Z]{2}-\d{2}$")
KPI_REFERENCE = re.compile(r"\b[A-Z]{2}-\d{2}\b")
BACKTICK = re.compile(r"`([^`]+)`")
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
QUALIFIED = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")

# Headers of the KPI tables of docs/02 used by the business lineage.
HEADER_ID: str = "ID"
HEADER_NAME: str = "Indicador"
HEADER_SOURCE: str = "Fuente"
HEADER_OWNER: str = "Dueño"
HEADER_LINK: str = "Enlace dbt"


@dataclass(frozen=True, order=True)
class Relation:
    """A relation of the warehouse: ``schema.name``."""

    schema: str
    name: str

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass(frozen=True)
class KpiRow:
    """A KPI row of ``docs/02_kpi_catalog.md``, with the cells used by the lineage."""

    kpi_id: str
    kpi_name: str
    kpi_owner: str | None
    source: str
    link: str


def kpi_catalog_path(docs_dir: str | Path) -> Path:
    """Return the path of ``02_kpi_catalog.md`` inside ``docs_dir``."""
    return Path(docs_dir) / KPI_CATALOG_FILE


# --- Manifest -------------------------------------------------------------------------


def manifest_relations(manifest: Mapping[str, Any]) -> dict[str, Relation]:
    """Return the relation of every model, seed, snapshot and source, by ``unique_id``."""
    relations: dict[str, Relation] = {}
    for unique_id, node in manifest.get("nodes", {}).items():
        if node.get("resource_type") in RELATION_RESOURCE_TYPES:
            relations[unique_id] = Relation(node["schema"], node.get("alias") or node["name"])
    for unique_id, source in manifest.get("sources", {}).items():
        relations[unique_id] = Relation(
            source["schema"], source.get("identifier") or source["name"]
        )
    return relations


def published_models(manifest: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """Return ``(unique_id, node)`` of the ``core``/``marts`` models, by relation."""
    models = [
        (unique_id, node)
        for unique_id, node in manifest.get("nodes", {}).items()
        if node.get("resource_type") == "model" and node.get("schema") in GOLD_SCHEMAS
    ]
    return sorted(models, key=lambda item: (item[1]["schema"], item[1].get("alias") or ""))


def _parents(manifest: Mapping[str, Any], unique_id: str) -> list[str]:
    return sorted(manifest.get("parent_map", {}).get(unique_id, []))


def _relation(relations: Mapping[str, Relation], unique_id: str, child: str) -> Relation:
    try:
        return relations[unique_id]
    except KeyError:
        raise ValueError(
            f"{child}: el padre {unique_id} no es una relación del manifiesto"
        ) from None


# --- Technical lineage ----------------------------------------------------------------


def _lineage_row(
    edge_type: str,
    model_name: str,
    source: Relation | None,
    destination: Relation,
    source_column: str | None = None,
    destination_column: str | None = None,
) -> dict[str, Any]:
    source_key = source.qualified if source else ""
    if source_column:
        source_key = f"{source_key}.{source_column}"
    destination_key = destination.qualified
    if destination_column:
        destination_key = f"{destination_key}.{destination_column}"
    return {
        "lineage_id": f"{edge_type}:{source_key}->{destination_key}",
        "edge_type": edge_type,
        "model_name": model_name,
        "source_schema": source.schema if source else None,
        "source_table": source.name if source else None,
        "source_column": source_column,
        "destination_schema": destination.schema,
        "destination_table": destination.name,
        "destination_column": destination_column,
        "kpi_id": None,
    }


def column_edges(
    node: Mapping[str, Any], destination: Relation, relations: Mapping[str, Relation]
) -> list[dict[str, Any]]:
    """Return the column-to-column edges of a model from ``depends_on.columns``.

    Supported shape: a mapping ``destination column -> ["<parent unique_id>.<column>",
    ...]``. Empty or missing means no column lineage; any other shape stops the
    build instead of being guessed.
    """
    columns = (node.get("depends_on") or {}).get("columns")
    if not columns:
        return []
    if not isinstance(columns, Mapping):
        raise ValueError(f"{destination.qualified}: formato de depends_on.columns no soportado")
    rows: list[dict[str, Any]] = []
    for destination_column in sorted(columns):
        references = columns[destination_column]
        if isinstance(references, str) or not isinstance(references, Iterable):
            raise ValueError(
                f"{destination.qualified}.{destination_column}: formato de depends_on.columns "
                "no soportado"
            )
        for reference in sorted(references):
            parent_id, _, source_column = str(reference).rpartition(".")
            if not parent_id or not source_column:
                raise ValueError(
                    f"{destination.qualified}.{destination_column}: referencia de columna "
                    f"inválida {reference!r}"
                )
            source = _relation(relations, parent_id, destination.qualified)
            rows.append(
                _lineage_row(
                    EDGE_COLUMN,
                    node["name"],
                    source,
                    destination,
                    source_column,
                    destination_column,
                )
            )
    return rows


def build_technical_lineage(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build the rows of ``meta.lineage`` from the ``parent_map`` of the manifest.

    One ``model`` edge per parent of each published model, a row with null
    source for the models without parents, and the ``column`` edges when the
    manifest exposes them.
    """
    relations = manifest_relations(manifest)
    rows: list[dict[str, Any]] = []
    for unique_id, node in published_models(manifest):
        destination = relations[unique_id]
        parents = _parents(manifest, unique_id)
        if not parents:
            rows.append(_lineage_row(EDGE_MODEL, node["name"], None, destination))
        for parent_id in parents:
            source = _relation(relations, parent_id, destination.qualified)
            rows.append(_lineage_row(EDGE_MODEL, node["name"], source, destination))
        rows.extend(column_edges(node, destination, relations))
    ids = [row["lineage_id"] for row in rows]
    if len(set(ids)) != len(ids):
        raise ValueError("linaje técnico con lineage_id repetidos")
    return rows


def technical_edges(rows: Iterable[Mapping[str, Any]]) -> set[tuple[str, str]]:
    """Return the ``source -> destination`` table edges of ``meta.lineage`` rows."""
    return {
        (
            f"{row['source_schema']}.{row['source_table']}",
            f"{row['destination_schema']}.{row['destination_table']}",
        )
        for row in rows
        if row["source_table"] is not None and row["destination_table"] is not None
    }


# --- Business lineage -----------------------------------------------------------------


def _cells(line: str) -> list[str]:
    """Split a Markdown table row on ``|`` outside backticks."""
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    for char in line.strip().strip("|"):
        if char == "`":
            in_code = not in_code
        if char == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    cells.append("".join(current).strip())
    return cells


def parse_kpi_catalog(text: str) -> list[KpiRow]:
    """Return the KPI rows of the tables of ``docs/02_kpi_catalog.md``.

    Only tables whose header has ``ID``, ``Indicador``, ``Fuente`` and
    ``Enlace dbt`` are read, and only rows whose ``ID`` looks like ``XX-NN``.
    A repeated ``ID`` stops the build.
    """
    rows: list[KpiRow] = []
    header: dict[str, int] | None = None
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            header = None
            continue
        cells = _cells(line)
        if header is None:
            names = {name: index for index, name in enumerate(cells)}
            required = (HEADER_ID, HEADER_NAME, HEADER_SOURCE, HEADER_LINK)
            header = names if all(name in names for name in required) else {}
            continue
        if not header or not KPI_ID.match(cells[header[HEADER_ID]]):
            continue
        owner_index = header.get(HEADER_OWNER)
        rows.append(
            KpiRow(
                kpi_id=cells[header[HEADER_ID]],
                kpi_name=cells[header[HEADER_NAME]],
                kpi_owner=(cells[owner_index] or None) if owner_index is not None else None,
                source=cells[header[HEADER_SOURCE]],
                link=cells[header[HEADER_LINK]],
            )
        )
    ids = [row.kpi_id for row in rows]
    repeated = sorted({kpi_id for kpi_id in ids if ids.count(kpi_id) > 1})
    if repeated:
        raise ValueError(f"KPIs repetidos en {KPI_CATALOG_FILE}: {repeated}")
    return rows


class _NameIndex:
    """Bare names of the manifest: relations by name and models by schema."""

    def __init__(self, manifest: Mapping[str, Any]) -> None:
        self.relations = manifest_relations(manifest)
        self.by_name: dict[str, set[Relation]] = {}
        self.models_by_name: dict[str, str] = {}
        self.models_by_schema: dict[str, set[Relation]] = {}
        for unique_id, node in manifest.get("nodes", {}).items():
            if node.get("resource_type") not in RELATION_RESOURCE_TYPES:
                continue
            relation = self.relations[unique_id]
            self.by_name.setdefault(node["name"], set()).add(relation)
            if node["resource_type"] == "model":
                self.models_by_name[node["name"]] = unique_id
                self.models_by_schema.setdefault(relation.schema, set()).add(relation)
        for unique_id, source in manifest.get("sources", {}).items():
            self.by_name.setdefault(source["name"], set()).add(self.relations[unique_id])

    def resolve(self, token: str, kpi_id: str) -> list[str]:
        """Return the qualified names of one ``Fuente`` token (empty if ignored)."""
        if QUALIFIED.match(token):
            return [token]
        if not IDENTIFIER.match(token):
            return []
        matches = self.by_name.get(token, set())
        if len(matches) == 1:
            return [next(iter(matches)).qualified]
        if len(matches) > 1:
            names = sorted(relation.qualified for relation in matches)
            raise ValueError(f"{kpi_id}: fuente ambigua {token!r}: {names}")
        if token in self.models_by_schema:
            return sorted(relation.qualified for relation in self.models_by_schema[token])
        raise ValueError(f"{kpi_id}: fuente desconocida {token!r}")


def _first_model_link(row: KpiRow) -> str | None:
    """Return the model name of the first dbt link, or ``None`` if it is not a model."""
    match = MARKDOWN_LINK.search(row.link)
    if match is None:
        return None
    path = PurePosixPath(match.group(1))
    return path.stem if path.suffix == ".sql" else None


def _resolve_sources(
    kpi_id: str,
    rows: Mapping[str, KpiRow],
    index: _NameIndex,
    cache: dict[str, set[str]],
    stack: tuple[str, ...] = (),
) -> set[str]:
    if kpi_id in cache:
        return cache[kpi_id]
    if kpi_id in stack:
        raise ValueError(f"referencia circular entre KPIs: {' -> '.join((*stack, kpi_id))}")
    row = rows[kpi_id]
    sources: set[str] = set()
    for token in BACKTICK.findall(row.source):
        sources.update(index.resolve(token.strip(), kpi_id))
    for reference in KPI_REFERENCE.findall(BACKTICK.sub(" ", row.source)):
        if reference not in rows:
            raise ValueError(f"{kpi_id}: referencia a un KPI inexistente {reference}")
        sources.update(_resolve_sources(reference, rows, index, cache, (*stack, kpi_id)))
    cache[kpi_id] = sources
    return sources


def build_business_lineage(
    kpi_rows: Sequence[KpiRow], manifest: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Build the rows of ``meta.business_lineage``: one per KPI of ``docs/02``."""
    index = _NameIndex(manifest)
    by_id = {row.kpi_id: row for row in kpi_rows}
    cache: dict[str, set[str]] = {}
    result: list[dict[str, Any]] = []
    for row in kpi_rows:
        sources = set(_resolve_sources(row.kpi_id, by_id, index, cache))
        model_name = _first_model_link(row)
        destination: Relation | None = None
        if model_name is not None:
            unique_id = index.models_by_name.get(model_name)
            if unique_id is None:
                raise ValueError(f"{row.kpi_id}: el enlace dbt {model_name!r} no es un modelo")
            destination = index.relations[unique_id]
            sources.discard(destination.qualified)
            if not sources:
                sources = {
                    _relation(index.relations, parent_id, destination.qualified).qualified
                    for parent_id in _parents(manifest, unique_id)
                }
        if not sources:
            raise ValueError(f"{row.kpi_id}: sin fuente declarada")
        result.append(
            {
                "kpi_id": row.kpi_id,
                "kpi_name": row.kpi_name,
                "kpi_owner": row.kpi_owner,
                "model_name": model_name,
                "destination_schema": destination.schema if destination else None,
                "destination_table": destination.name if destination else None,
                "source_tables": sorted(sources),
            }
        )
    return result


def business_edges(rows: Iterable[Mapping[str, Any]]) -> set[tuple[str, str]]:
    """Return the ``destination -> source`` edges of ``meta.business_lineage`` rows.

    Same direction as the cycle check of the verification (destination first).
    """
    return {
        (f"{row['destination_schema']}.{row['destination_table']}", source)
        for row in rows
        if row["destination_table"] is not None
        for source in row["source_tables"]
    }


# --- Cycles ---------------------------------------------------------------------------


def find_cycle(edges: Iterable[tuple[str, str]]) -> list[str] | None:
    """Return one cycle of the directed graph ``edges`` as a node path, or ``None``.

    A self-loop counts as a cycle.
    """
    graph: dict[str, list[str]] = {}
    for source, destination in edges:
        graph.setdefault(source, []).append(destination)
        graph.setdefault(destination, [])
    state: dict[str, int] = {}  # 1 = on the current path, 2 = done
    for start in sorted(graph):
        if state.get(start):
            continue
        path: list[str] = [start]
        iterators = [iter(sorted(graph[start]))]
        state[start] = 1
        while iterators:
            child = next(iterators[-1], None)
            if child is None:
                state[path.pop()] = 2
                iterators.pop()
                continue
            if state.get(child) == 1:
                return [*path[path.index(child) :], child]
            if not state.get(child):
                state[child] = 1
                path.append(child)
                iterators.append(iter(sorted(graph[child])))
    return None


def assert_acyclic(edges: Iterable[tuple[str, str]], graph_name: str) -> None:
    """Raise :class:`ValueError` if the graph has a cycle."""
    cycle = find_cycle(edges)
    if cycle is not None:
        raise ValueError(f"ciclo en el {graph_name}: {' -> '.join(cycle)}")


# --- Persistence ----------------------------------------------------------------------


def build_lineage(
    manifest: Mapping[str, Any], kpi_catalog_text: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build and check both graphs: technical rows and business rows."""
    technical = build_technical_lineage(manifest)
    business = build_business_lineage(parse_kpi_catalog(kpi_catalog_text), manifest)
    assert_acyclic(technical_edges(technical), "linaje técnico")
    assert_acyclic(business_edges(business), "linaje de negocio")
    return technical, business


def materialize_lineage(
    conn: Any,
    manifest_path: str | Path,
    docs_dir: str | Path,
    schema: str = META_SCHEMA,
) -> tuple[int, int]:
    """Rewrite ``lineage`` and ``business_lineage`` in one transaction.

    The tables must exist (:func:`nexora.governance.schema.ensure_tables`).
    Returns the number of technical rows and business rows written.
    """
    text = kpi_catalog_path(docs_dir).read_text(encoding="utf-8")
    technical, business = build_lineage(load_manifest(manifest_path), text)
    with conn.transaction():
        replace_rows(conn, LINEAGE, technical, schema)
        replace_rows(conn, BUSINESS_LINEAGE, business, schema)
    return len(technical), len(business)
