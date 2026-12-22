"""Pruebas del registro de ejecuciones de DAG en ``meta.pipeline_runs``.

Sin base de datos: el contexto de Airflow es un objeto falso y la conexión
registra transacciones y sentencias. El error de conexión se simula sustituyendo
``psycopg.connect``.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any

import psycopg
import pytest

from nexora.governance import pipeline_runs, schema

NOW = datetime(2026, 12, 20, 6, 30, tzinfo=UTC)
START = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)
END = datetime(2026, 12, 20, 6, 20, tzinfo=UTC)


class RunType(str, Enum):
    MANUAL = "manual"


@dataclass
class FakeDagRun:
    dag_id: str = "dag_backup_postgres"
    run_id: str = "manual__2026-12-20T06:00:00+00:00"
    run_type: Any = RunType.MANUAL
    start_date: datetime | None = START
    end_date: datetime | None = END


@dataclass
class FakeDag:
    dag_id: str


class FakeCursor:
    def __init__(self, log: list[tuple[str, Any]]) -> None:
        self.log = log

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: Any, params: Any = None) -> None:
        self.log.append(("execute", (statement.as_string(None), params)))


class FakeConn:
    def __init__(self) -> None:
        self.log: list[tuple[str, Any]] = []

    def __enter__(self) -> FakeConn:
        return self

    def __exit__(self, *exc: object) -> None:
        self.log.append(("close", None))

    @contextmanager
    def transaction(self):
        self.log.append(("begin", None))
        yield
        self.log.append(("commit", None))

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.log)


# --- Definición de la tabla ---------------------------------------------------------


def test_table_definition_matches_contract() -> None:
    table = pipeline_runs.pipeline_runs_table()
    assert table.name == "pipeline_runs"
    assert table.primary_key == ("dag_id", "run_id")
    assert table.columns == (
        "dag_id",
        "run_id",
        "run_type",
        "state",
        "start_ts",
        "end_ts",
        "recorded_ts",
    )
    assert "primary key (dag_id, run_id)" in table.ddl
    assert "check (state in ('success', 'failed'))" in table.ddl


def test_table_definition_is_cached() -> None:
    assert pipeline_runs.pipeline_runs_table() is pipeline_runs.pipeline_runs_table()


def test_table_is_not_derived() -> None:
    names = {table.name for table in schema.DERIVED_TABLES}
    assert "pipeline_runs" not in names
    assert "pipeline_runs" not in schema.TABLES


def test_import_does_not_load_psycopg() -> None:
    code = (
        "import sys, nexora.governance.pipeline_runs; "
        "print(sorted(m for m in sys.modules if m.split('.')[0] == 'psycopg'))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_ensure_table_creates_in_meta() -> None:
    conn = FakeConn()
    pipeline_runs.ensure_table(conn)
    statements = [entry[1][0] for entry in conn.log if entry[0] == "execute"]
    assert statements == [statements[0]]
    assert statements[0].startswith('create table if not exists "meta"."pipeline_runs"')
    assert [entry[0] for entry in conn.log] == ["begin", "execute", "commit"]


# --- Fila desde el contexto ---------------------------------------------------------


def test_build_row_from_fake_context() -> None:
    row = pipeline_runs.build_row({"dag_run": FakeDagRun()}, "success", now=NOW)
    assert row == {
        "dag_id": "dag_backup_postgres",
        "run_id": "manual__2026-12-20T06:00:00+00:00",
        "run_type": "manual",
        "state": "success",
        "start_ts": START,
        "end_ts": END,
        "recorded_ts": NOW,
    }


def test_build_row_without_end_date_uses_now() -> None:
    row = pipeline_runs.build_row({"dag_run": FakeDagRun(end_date=None)}, "failed", now=NOW)
    assert row["end_ts"] == NOW
    assert row["state"] == "failed"


def test_build_row_without_end_date_defaults_to_current_utc() -> None:
    before = datetime.now(UTC)
    row = pipeline_runs.build_row({"dag_run": FakeDagRun(end_date=None)}, "success")
    assert before <= row["end_ts"] <= datetime.now(UTC)
    assert row["end_ts"] == row["recorded_ts"]


def test_build_row_plain_run_type_and_missing_start() -> None:
    row = pipeline_runs.build_row(
        {"dag_run": FakeDagRun(run_type="scheduled", start_date=None)}, "success", now=NOW
    )
    assert row["run_type"] == "scheduled"
    assert row["start_ts"] is None


def test_build_row_falls_back_to_dag_and_run_id() -> None:
    context = {"dag": FakeDag("dag_archive_raw"), "run_id": "scheduled__x"}
    row = pipeline_runs.build_row(context, "success", now=NOW)
    assert (row["dag_id"], row["run_id"], row["run_type"]) == (
        "dag_archive_raw",
        "scheduled__x",
        None,
    )
    assert row["end_ts"] == NOW


@pytest.mark.parametrize("state", ["running", "SUCCESS", ""])
def test_build_row_rejects_unknown_state(state: str) -> None:
    with pytest.raises(ValueError):
        pipeline_runs.build_row({"dag_run": FakeDagRun()}, state, now=NOW)


def test_build_row_requires_identifiers() -> None:
    with pytest.raises(ValueError):
        pipeline_runs.build_row({}, "success", now=NOW)


# --- Upsert -------------------------------------------------------------------------


def test_write_row_creates_and_upserts_by_key_in_one_transaction() -> None:
    conn = FakeConn()
    row = pipeline_runs.build_row({"dag_run": FakeDagRun()}, "success", now=NOW)
    pipeline_runs.write_row(conn, row)
    assert [entry[0] for entry in conn.log] == ["begin", "execute", "execute", "commit"]
    create, upsert = (entry[1] for entry in conn.log if entry[0] == "execute")
    assert create[0].startswith('create table if not exists "meta"."pipeline_runs"')
    statement, params = upsert
    assert statement.startswith('insert into "meta"."pipeline_runs"')
    assert 'on conflict ("dag_id", "run_id") do update set' in statement
    for column in ("run_type", "state", "start_ts", "end_ts", "recorded_ts"):
        assert f'"{column}" = excluded."{column}"' in statement
    assert '"dag_id" = excluded' not in statement
    assert '"run_id" = excluded' not in statement
    assert params == (
        "dag_backup_postgres",
        "manual__2026-12-20T06:00:00+00:00",
        "manual",
        "success",
        START,
        END,
        NOW,
    )


def test_record_dag_run_writes_with_given_connection(caplog: pytest.LogCaptureFixture) -> None:
    conn = FakeConn()
    seen: list[str | None] = []

    def connect(conninfo: str | None) -> FakeConn:
        seen.append(conninfo)
        return conn

    caplog.set_level(logging.INFO, logger=pipeline_runs.__name__)
    ok = pipeline_runs.record_dag_run(
        {"dag_run": FakeDagRun()}, "failed", conninfo="dbname=x", connect=connect
    )
    assert ok is True
    assert seen == ["dbname=x"]
    assert conn.log[-1] == ("close", None)
    assert (
        "PIPELINE_RUN_CALLBACK dag_backup_postgres manual__2026-12-20T06:00:00+00:00 failed"
        in caplog.text
    )


def test_connect_uses_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_connect(conninfo: str, **kwargs: Any) -> FakeConn:
        calls.append((conninfo, kwargs))
        return FakeConn()

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    assert pipeline_runs.record_dag_run({"dag_run": FakeDagRun()}, "success", conninfo="dbname=x")
    assert calls == [("dbname=x", {"connect_timeout": 5})]


# --- Errores que no se propagan -----------------------------------------------------


@pytest.mark.parametrize(
    ("callback", "state"),
    [
        (pipeline_runs.record_dag_success, "success"),
        (pipeline_runs.record_dag_failure, "failed"),
    ],
)
def test_callbacks_swallow_connection_error(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    callback: Any,
    state: str,
) -> None:
    calls: list[dict[str, Any]] = []

    def failing_connect(conninfo: str, **kwargs: Any) -> None:
        calls.append(kwargs)
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(psycopg, "connect", failing_connect)
    caplog.set_level(logging.INFO, logger=pipeline_runs.__name__)
    assert callback({"dag_run": FakeDagRun()}) is None
    assert calls == [{"connect_timeout": 5}]
    expected = (
        f"PIPELINE_RUN_CALLBACK dag_backup_postgres manual__2026-12-20T06:00:00+00:00 {state}"
    )
    assert expected in caplog.text
    assert "connection refused" in caplog.text
    assert any(record.levelno == logging.ERROR for record in caplog.records)


def test_callback_swallows_bad_context(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=pipeline_runs.__name__)
    assert pipeline_runs.record_dag_success({}) is None
    assert "PIPELINE_RUN_CALLBACK ? ? success" in caplog.text


def test_record_dag_run_swallows_write_error() -> None:
    class BrokenConn(FakeConn):
        def cursor(self) -> FakeCursor:
            raise RuntimeError("disk full")

    ok = pipeline_runs.record_dag_run(
        {"dag_run": FakeDagRun()}, "success", connect=lambda _c: BrokenConn()
    )
    assert ok is False
