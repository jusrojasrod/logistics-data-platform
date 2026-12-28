"""Pruebas unitarias de la primera carga de ``raw.api_items``.

Un doble de la conexión guarda las filas de ``raw.api_items`` y ``meta.api_runs`` en
memoria y responde a las consultas del módulo. ``None`` representa una tabla que no
existe: consultarla sin comprobarlo antes falla, igual que en PostgreSQL.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

import nexora.ingestion.api.initial_load as initial_load
from nexora.common.api_contracts import DATASET_CONTRACTS
from nexora.ingestion.api.expose import ITEM_COLUMNS
from nexora.ingestion.api.initial_load import InitialLoadError, load_missing

SHIPMENTS = "tms_shipments"
EVENTS = "tms_shipment_events"
INCIDENTS = "tms_carrier_incidents"
ALL = (SHIPMENTS, EVENTS, INCIDENTS)
START = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


class FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None


class FakeInsertCursor:
    rowcount = 0

    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    def __enter__(self) -> FakeInsertCursor:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def executemany(self, statement: Any, values: list[tuple[Any, ...]]) -> None:
        assert self.connection.items is not None
        self.connection.items.extend(dict(zip(ITEM_COLUMNS, row, strict=True)) for row in values)
        self.rowcount = len(values)


class FakeConnection:
    """Dos tablas en memoria; ``None`` si la tabla no existe."""

    def __init__(
        self,
        items: list[dict[str, Any]] | None = None,
        runs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.items = items
        self.runs = runs

    def execute(self, statement: Any, params: tuple[Any, ...] = ()) -> FakeCursor:
        text = statement if isinstance(statement, str) else statement.as_string(None)
        if "to_regclass" in text:
            tables = {'"raw"."api_items"': self.items, '"meta"."api_runs"': self.runs}
            return FakeCursor([(None if tables[params[0]] is None else params[0],)])
        if text.startswith("create table if not exists"):
            self.items = [] if self.items is None else self.items
            return FakeCursor([])
        if '"raw"."api_items"' in text:
            assert self.items is not None, "relation raw.api_items does not exist"
            return FakeCursor([(any(row["dataset_name"] == params[0] for row in self.items),)])
        assert '"meta"."api_runs"' in text
        assert self.runs is not None, "relation meta.api_runs does not exist"
        assert "order by finished_at desc" in text
        found = [r for r in self.runs if (r["dataset_name"], r["status"]) == params]
        found.sort(key=lambda r: (r["finished_at"], r["run_id"]), reverse=True)
        return FakeCursor([(r["run_id"],) for r in found[:1]])

    def cursor(self) -> FakeInsertCursor:
        return FakeInsertCursor(self)

    def loaded(self) -> dict[str, set[str]]:
        """``run_id`` expuestos por recurso."""
        found: dict[str, set[str]] = {}
        for row in self.items or []:
            found.setdefault(row["dataset_name"], set()).add(row["run_id"])
        return found


class FakeCollection:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self.documents = documents

    def find(self, filter: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
        return (d for d in self.documents if d["run_id"] == filter["run_id"])


NO_DRIFT = FakeCollection([])


def _run(dataset: str, run_id: str, *, hours: int = 0, status: str = "ok") -> dict[str, Any]:
    return {
        "dataset_name": dataset,
        "run_id": run_id,
        "status": status,
        "finished_at": START + timedelta(hours=hours),
    }


def _landed(dataset: str, run_id: str, count: int = 2) -> dict[str, Any]:
    contract = DATASET_CONTRACTS[dataset]
    return {
        "run_id": run_id,
        "source_system": "tms",
        "endpoint": contract.endpoint,
        "page": 1,
        "payload_sha256": "a" * 64,
        "ingested_at": START,
        "payload": {"data": [{contract.natural_key: f"{run_id}-{n}"} for n in range(count)]},
    }


def _complete() -> tuple[list[dict[str, Any]], FakeCollection]:
    runs = [_run(dataset, f"run-{dataset}") for dataset in ALL]
    return runs, FakeCollection([_landed(dataset, f"run-{dataset}") for dataset in ALL])


def test_empty_database_loads_the_three_resources_and_repeating_changes_nothing() -> None:
    runs, payloads = _complete()
    connection = FakeConnection(items=None, runs=runs)

    results = load_missing(connection, payloads, NO_DRIFT)

    assert {name: result.inserted for name, result in results.items()} == dict.fromkeys(ALL, 2)
    assert connection.loaded() == {dataset: {f"run-{dataset}"} for dataset in ALL}
    assert connection.items is not None
    assert json.loads(connection.items[0]["payload"]) == {"shipment_id": "run-tms_shipments-0"}

    before = list(connection.items)
    assert load_missing(connection, payloads, NO_DRIFT) == {}
    assert connection.items == before


def test_only_the_missing_resource_is_loaded() -> None:
    runs, payloads = _complete()
    existing = [{"dataset_name": name, "run_id": "previo"} for name in (SHIPMENTS, EVENTS)]
    connection = FakeConnection(items=existing, runs=runs)

    assert list(load_missing(connection, payloads, NO_DRIFT)) == [INCIDENTS]
    assert connection.loaded() == {
        SHIPMENTS: {"previo"},
        EVENTS: {"previo"},
        INCIDENTS: {f"run-{INCIDENTS}"},
    }


def test_loaded_resources_do_not_need_a_run() -> None:
    items = [{"dataset_name": name, "run_id": "previo"} for name in ALL]
    connection = FakeConnection(items=list(items), runs=None)

    assert load_missing(connection, FakeCollection([]), NO_DRIFT) == {}
    assert connection.items == items


def test_latest_ok_run_wins_over_older_and_unsuccessful_runs() -> None:
    runs, payloads = _complete()
    runs += [
        _run(SHIPMENTS, "nueva", hours=2),
        _run(SHIPMENTS, "fallida", hours=3, status="failed"),
        _run(SHIPMENTS, "bloqueada", hours=4, status="blocked"),
    ]
    payloads.documents += [_landed(SHIPMENTS, r) for r in ("nueva", "fallida", "bloqueada")]
    connection = FakeConnection(items=[], runs=runs)

    assert load_missing(connection, payloads, NO_DRIFT)[SHIPMENTS].run_id == "nueva"
    assert connection.loaded()[SHIPMENTS] == {"nueva"}


def test_missing_runs_are_named_in_order_and_nothing_is_inserted() -> None:
    runs = [_run(EVENTS, "run-events"), _run(SHIPMENTS, "fallida", status="failed")]
    payloads = FakeCollection([_landed(EVENTS, "run-events"), _landed(SHIPMENTS, "fallida")])
    connection = FakeConnection(items=None, runs=runs)

    with pytest.raises(InitialLoadError) as error:
        load_missing(connection, payloads, NO_DRIFT)

    assert str(error.value) == "sin ejecución ok: tms_carrier_incidents, tms_shipments"
    assert connection.items is None


@pytest.mark.parametrize("items", [None, []])
def test_without_registry_no_resource_has_an_ok_run(items: list[dict[str, Any]] | None) -> None:
    connection = FakeConnection(items=items, runs=None)

    with pytest.raises(InitialLoadError) as error:
        load_missing(connection, FakeCollection([]), NO_DRIFT)

    assert str(error.value) == (
        "sin ejecución ok: tms_carrier_incidents, tms_shipment_events, tms_shipments"
    )
    assert connection.items == items


def test_ok_run_without_landed_elements_fails_instead_of_leaving_the_resource_empty() -> None:
    runs, _ = _complete()
    connection = FakeConnection(items=None, runs=runs)

    with pytest.raises(InitialLoadError, match="tms_shipments: la ejecución run-tms_shipments no"):
        load_missing(connection, FakeCollection([]), NO_DRIFT)


def test_run_initial_load_commits_only_when_everything_was_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un fallo a mitad sale por el gestor de contexto de la conexión, que revierte."""
    from contextlib import contextmanager

    outcomes: list[str] = []
    runs, payloads = _complete()
    connection = FakeConnection(items=None, runs=runs)

    @contextmanager
    def connect(conninfo: str) -> Iterator[FakeConnection]:
        try:
            yield connection
        except Exception:
            outcomes.append("rollback")
            raise
        outcomes.append("commit")

    @contextmanager
    def sources(*args: Any) -> Iterator[tuple[FakeCollection, FakeCollection]]:
        yield payloads, NO_DRIFT

    monkeypatch.setattr(initial_load.psycopg, "connect", connect)
    monkeypatch.setattr(initial_load, "mongo_sources", sources)

    assert set(initial_load.run_initial_load()) == set(ALL)
    connection.items = None
    payloads.documents = payloads.documents[:1]
    with pytest.raises(InitialLoadError, match=EVENTS):
        initial_load.run_initial_load()
    assert outcomes == ["commit", "rollback"]
