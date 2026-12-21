"""Pruebas del archivo de ``raw`` a Parquet y de la restauración.

Sin base de datos: la conexión simulada responde a las consultas de
``information_schema``, los conteos y las filas de una partición, y registra las
sentencias de la restauración (esquema, tablas, COPY y cast de ``jsonb``). Los
Parquet y manifiestos se escriben solo en ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from nexora.governance import archive
from scripts import restore_from_archive as restore

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "restore_from_archive.py"
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
TS = datetime(2026, 12, 5, 8, 30, tzinfo=UTC)

COLUMNS: dict[str, list[tuple[str, str]]] = {
    "api_items": [
        ("run_id", "text"),
        ("page", "integer"),
        ("payload", "jsonb"),
        ("has_drift_flag", "boolean"),
        ("ingested_at", "timestamp with time zone"),
    ],
    "shipments": [
        ("shipment_id", "text"),
        ("pickup_date", "date"),
        ("ordered_weight_kg", "numeric"),
        ("ingested_at", "timestamp with time zone"),
    ],
}

# Filas tal como las devuelve la consulta de exportación: jsonb ya como texto.
ROWS: dict[str, list[tuple[Any, ...]]] = {
    "api_items": [
        ("run-1", 1, '{"shipment_id": "SHP-1", "status": "delivered"}', False, TS),
        ("run-1", 2, '{"shipment_id": "SHP-2", "status": "in_transit"}', True, TS),
    ],
    "shipments": [
        ("SHP-1", date(2026, 11, 3), Decimal("1250.50"), TS),
        ("SHP-2", date(2026, 11, 4), Decimal("980.125"), TS),
        ("SHP-3", date(2026, 11, 5), None, TS),
    ],
}


def _text(query: Any) -> str:
    return query if isinstance(query, str) else query.as_string(None)


class FakeCopy:
    def __init__(self, conn: FakeConn, table: str) -> None:
        self.conn = conn
        self.table = table

    def write_row(self, row: Any) -> None:
        self.conn.copied.setdefault(self.table, []).append(tuple(row))


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self._one: Any = None
        self._all: list[Any] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        text = _text(query)
        self.conn.executed.append((text, params))
        self._one, self._all = None, []
        if "from information_schema.columns c" in text:
            self._all = [(name,) for name in sorted(self.conn.source_columns)]
        elif "from information_schema.columns" in text:
            self._all = list(self.conn.source_columns[params[1]])
        elif "from information_schema.tables" in text:
            self._one = (1,) if params[1] in self.conn.existing else None
        elif "from pg_namespace" in text:
            self._one = (1,) if self.conn.schema_exists else None
        elif text.startswith("select count(*) from") and "where" in text:
            table = text.split('"raw".')[1].split('"')[1]
            self._one = (self.conn.source_counts.get(table, len(self.conn.source_rows[table])),)
        elif text.startswith("select count(*) from"):
            table = text.rsplit(".", 1)[1].strip('"')
            restored = len(self.conn.copied.get(table, []))
            self._one = (restored + self.conn.count_offset,)
        elif text.startswith("select") and '"raw".' in text and "union" not in text:
            table = text.split('"raw".')[1].split('"')[1]
            self._all = list(self.conn.source_rows[table])

    def fetchone(self) -> Any:
        return self._one

    def fetchall(self) -> list[Any]:
        return self._all

    @contextmanager
    def copy(self, query: Any):
        text = _text(query)
        self.conn.executed.append((text, None))
        table = text.split(" (")[0].rsplit(".", 1)[1].strip('"')
        yield FakeCopy(self.conn, table)


class FakeConn:
    def __init__(self) -> None:
        self.source_columns = COLUMNS
        self.source_rows = ROWS
        self.source_counts: dict[str, int] = {}
        self.executed: list[tuple[str, Any]] = []
        self.copied: dict[str, list[tuple[Any, ...]]] = {}
        self.existing: set[str] = set()
        self.schema_exists = False
        self.count_offset = 0
        self.transactions = 0

    def __enter__(self) -> FakeConn:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    @contextmanager
    def transaction(self):
        self.transactions += 1
        yield

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def statements(self) -> list[str]:
        return [text for text, _ in self.executed]


@pytest.fixture
def archived(tmp_path: Path) -> Path:
    """Partición 2026-12 archivada en tmp_path con la conexión simulada."""
    archive.archive_partition(FakeConn(), "2026-12", tmp_path, now=NOW)
    return tmp_path


# ---------------------------------------------------------------- particiones


def test_parse_partition_and_bounds() -> None:
    assert archive.parse_partition("2026-12") == date(2026, 12, 1)
    start, end = archive.partition_bounds("2026-12")
    assert start == datetime(2026, 12, 1, tzinfo=UTC)
    assert end == datetime(2027, 1, 1, tzinfo=UTC)
    for bad in ("2026-13", "2026-1", "26-12", "2026/12", ""):
        with pytest.raises(ValueError):
            archive.parse_partition(bad)


def test_add_months_clamps_day() -> None:
    assert archive.add_months(date(2026, 8, 31), -6) == date(2026, 2, 28)
    assert archive.add_months(date(2026, 12, 21), 1) == date(2027, 1, 21)
    assert archive.add_months(date(2026, 1, 15), -1) == date(2025, 12, 15)


def test_select_cold_partitions_hot_window_of_six_months() -> None:
    available = ["2026-12", "2026-06", "2026-05", "2025-11", "2026-07"]
    # Referencia 2026-12-21: frontera 2026-06-21; 2026-05 termina el 2026-06-01.
    assert archive.select_cold_partitions(available, date(2026, 12, 21)) == ["2025-11", "2026-05"]
    # El día de ejecución del DAG mensual: 2026-12-01 - 6 meses = 2026-06-01.
    assert archive.is_cold("2026-05", date(2026, 12, 1))
    assert not archive.is_cold("2026-06", date(2026, 12, 1))
    assert archive.select_cold_partitions(available, date(2026, 12, 21), archived=["2025-11"]) == [
        "2026-05"
    ]
    assert archive.select_cold_partitions(["2026-12"], date(2026, 12, 21)) == []


def test_archived_partitions_needs_manifest(tmp_path: Path) -> None:
    (tmp_path / "2026-01").mkdir()
    (tmp_path / "2026-02").mkdir()
    (tmp_path / "2026-02" / archive.MANIFEST_NAME).write_text("{}", encoding="utf-8")
    (tmp_path / "otro").mkdir()
    assert archive.archived_partitions(tmp_path) == ["2026-02"]
    assert archive.archived_partitions(tmp_path / "no-existe") == []


def test_archive_cold_partitions_skips_hot_and_archived(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(archive, "fetch_raw_tables", lambda conn, schema="raw": ["shipments"])
    monkeypatch.setattr(
        archive,
        "fetch_partitions",
        lambda conn, tables, schema="raw": ["2026-01", "2026-04", "2026-11", "2026-12"],
    )
    monkeypatch.setattr(
        archive,
        "archive_partition",
        lambda conn, p, d, tables, schema: calls.append(p) or {"partition": p},
    )
    (tmp_path / "2026-01").mkdir()
    (tmp_path / "2026-01" / archive.MANIFEST_NAME).write_text("{}", encoding="utf-8")
    result = archive.archive_cold_partitions(object(), tmp_path, date(2026, 12, 1))
    assert calls == ["2026-04"]
    assert result == [{"partition": "2026-04"}]


def test_partitions_query_uses_ingested_at_in_utc() -> None:
    text = archive.partitions_query(["shipments", "api_items"]).as_string(None)
    assert text.count("union") == 1
    assert "to_char(\"ingested_at\" at time zone 'UTC', 'YYYY-MM')" in text
    assert '"raw"."shipments"' in text and '"raw"."api_items"' in text


# ---------------------------------------------------------------- exportación


def test_jsonb_is_exported_as_text() -> None:
    columns = [archive.Column(n, t) for n, t in COLUMNS["api_items"]]
    query = archive.select_query(columns, "api_items").as_string(None)
    assert '"payload"::text as "payload"' in query
    assert '"page"::text' not in query
    assert '"ingested_at" >= %s and "ingested_at" < %s' in query
    table = archive.rows_to_arrow(columns, ROWS["api_items"])
    assert table.schema.field("payload").type == pa.string()
    assert table.schema.field("page").type == pa.int32()
    assert table.schema.field("ingested_at").type == pa.timestamp("us", tz="UTC")
    assert json.loads(table.column("payload")[0].as_py())["shipment_id"] == "SHP-1"


def test_numeric_keeps_exact_decimals() -> None:
    columns = [archive.Column(n, t) for n, t in COLUMNS["shipments"]]
    table = archive.rows_to_arrow(columns, ROWS["shipments"])
    assert pa.types.is_decimal(table.schema.field("ordered_weight_kg").type)
    assert table.column("ordered_weight_kg").to_pylist()[1] == Decimal("980.125")
    empty = archive.rows_to_arrow(columns, [])
    assert empty.num_rows == 0
    assert empty.schema.field("ordered_weight_kg").type == archive.EMPTY_NUMERIC_ARROW


def test_archive_partition_writes_parquet_and_manifest(archived: Path) -> None:
    directory = archived / "2026-12"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["partition"] == "2026-12"
    assert manifest["source_schema"] == "raw"
    assert manifest["partition_column"] == "ingested_at"
    assert manifest["range_start"] == "2026-12-01T00:00:00+00:00"
    assert manifest["range_end"] == "2027-01-01T00:00:00+00:00"
    assert manifest["table_count"] == 2
    assert manifest["row_count"] == 5
    assert [t["table"] for t in manifest["tables"]] == ["api_items", "shipments"]
    for entry in manifest["tables"]:
        path = directory / entry["file"]
        assert entry["file"] == f"{entry['table']}.parquet"
        assert entry["row_count"] == entry["source_row_count"] == len(ROWS[entry["table"]])
        assert entry["sha256"] == archive.sha256_file(path)
        assert len(entry["sha256"]) == 64
        assert pq.ParquetFile(path).metadata.num_rows == entry["row_count"]
        assert [c["name"] for c in entry["columns"]] == [n for n, _ in COLUMNS[entry["table"]]]
    payload = pq.read_table(directory / "api_items.parquet").column("payload").to_pylist()
    assert all(isinstance(value, str) for value in payload)
    assert not list(directory.glob("*.tmp"))


def test_archive_partition_reads_in_one_repeatable_read_transaction(tmp_path: Path) -> None:
    conn = FakeConn()
    archive.archive_partition(conn, "2026-12", tmp_path, now=NOW)
    statements = conn.statements()
    assert conn.transactions == 1
    assert statements[0] == "set transaction isolation level repeatable read, read only"
    # Solo lectura: ninguna sentencia de escritura sobre raw.
    for text in statements:
        assert text.lstrip().lower().startswith(("select", "set transaction")), text


def test_export_fails_when_counts_differ(tmp_path: Path) -> None:
    conn = FakeConn()
    conn.source_counts = {"shipments": 4}
    with pytest.raises(archive.ArchiveError, match="4 filas en origen, 3 leídas y 3 en Parquet"):
        archive.archive_partition(conn, "2026-12", tmp_path, now=NOW)
    assert not (tmp_path / "2026-12" / "manifest.json").exists()


# ---------------------------------------------------------------- verificación


def test_verify_partition_accepts_intact_archive(archived: Path) -> None:
    manifest = archive.verify_partition(archived, "2026-12")
    assert manifest["row_count"] == 5


def test_verify_partition_detects_altered_sha256(archived: Path) -> None:
    path = archived / "2026-12" / "shipments.parquet"
    # Mismo número de filas, contenido distinto: solo el SHA-256 lo detecta.
    table = pq.read_table(path)
    altered = table.set_column(0, "shipment_id", pa.array(["SHP-1", "SHP-2", "SHP-X"]))
    pq.write_table(altered, path)
    assert pq.ParquetFile(path).metadata.num_rows == 3
    with pytest.raises(archive.ArchiveIntegrityError) as excinfo:
        archive.verify_partition(archived, "2026-12")
    assert excinfo.value.partition == "2026-12"
    assert len(excinfo.value.problems) == 1
    assert excinfo.value.problems[0].startswith("shipments: sha256 ")


def test_verify_partition_detects_count_and_missing_file(archived: Path) -> None:
    directory = archived / "2026-12"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    manifest["tables"][1]["row_count"] = 99
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "api_items.parquet").unlink()
    with pytest.raises(archive.ArchiveIntegrityError) as excinfo:
        archive.verify_partition(archived, "2026-12")
    assert excinfo.value.problems == [
        "api_items: falta el archivo api_items.parquet",
        "shipments: 3 filas en Parquet y 99 en el manifiesto",
    ]


def test_verify_partition_without_manifest(tmp_path: Path) -> None:
    with pytest.raises(archive.ArchiveError, match="no existe el manifiesto"):
        archive.verify_partition(tmp_path, "2026-12")


# ---------------------------------------------------------------- restauración


@pytest.mark.parametrize("schema", sorted(archive.PROTECTED_SCHEMAS))
def test_protected_schemas_are_rejected(schema: str) -> None:
    with pytest.raises(ValueError, match="esquema protegido"):
        archive.validate_target_schema(schema)


def test_target_schema_must_be_plain_identifier() -> None:
    assert archive.validate_target_schema("archive_restore") == "archive_restore"
    for bad in ("Archive", "a-b", "x;drop", "", "1abc"):
        with pytest.raises(ValueError):
            archive.validate_target_schema(bad)


def test_restore_rejects_core_without_reading_or_connecting(archived: Path, capsys) -> None:
    def factory(settings: Any) -> FakeConn:
        raise AssertionError("no debe conectar")

    code = restore.main(
        ["--partition", "2026-12", "--target-schema", "core", "--archive-dir", str(archived)],
        conn_factory=factory,
    )
    assert code == restore.EXIT_USAGE
    assert "esquema protegido como destino: 'core'" in capsys.readouterr().err


def test_restore_loads_rows_and_casts_jsonb(archived: Path, capsys) -> None:
    conn = FakeConn()
    code = restore.main(
        [
            "--partition",
            "2026-12",
            "--target-schema",
            "archive_restore",
            "--archive-dir",
            str(archived),
        ],
        conn_factory=lambda settings: conn,
    )
    assert code == restore.EXIT_OK
    statements = conn.statements()
    assert 'create schema "archive_restore"' in statements
    assert (
        'create table "archive_restore"."api_items" ("run_id" text, "page" integer, '
        '"payload" text, "has_drift_flag" boolean, "ingested_at" timestamp with time zone)'
    ) in statements
    assert (
        'alter table "archive_restore"."api_items" alter column "payload" '
        'type jsonb using "payload"::jsonb'
    ) in statements
    assert not any('"raw".' in text for text in statements)
    assert conn.copied["shipments"][1] == ("SHP-2", date(2026, 11, 4), Decimal("980.125"), TS)
    assert len(conn.copied["api_items"]) == 2
    out = capsys.readouterr().out
    assert "restaurada: archive_restore.shipments antes=3 después=3" in out
    assert "conteos iguales: 2 tablas, antes=5 después=5 en archive_restore" in out


def test_restore_fails_on_altered_partition_before_connecting(archived: Path, capsys) -> None:
    altered = archived / "copy"
    shutil.copytree(archived / "2026-12", altered / "2026-12")
    path = altered / "2026-12" / "api_items.parquet"
    path.write_bytes(path.read_bytes() + b"\x00")

    def factory(settings: Any) -> FakeConn:
        raise AssertionError("no debe conectar")

    code = restore.main(
        [
            "--partition",
            "2026-12",
            "--target-schema",
            "archive_restore",
            "--archive-dir",
            str(altered),
        ],
        conn_factory=factory,
    )
    assert code == restore.EXIT_FAILED
    err = capsys.readouterr().err
    assert "partición 2026-12 alterada" in err
    assert "api_items: sha256 " in err


def test_restore_fails_when_restored_count_differs(archived: Path, capsys) -> None:
    conn = FakeConn()
    conn.count_offset = -1
    code = restore.main(
        [
            "--partition",
            "2026-12",
            "--target-schema",
            "archive_restore",
            "--archive-dir",
            str(archived),
        ],
        conn_factory=lambda settings: conn,
    )
    assert code == restore.EXIT_FAILED
    assert "conteos distintos: api_items manifiesto=2 parquet=2 restauradas=1" in (
        capsys.readouterr().err
    )


def test_restore_existing_table_needs_replace(archived: Path) -> None:
    manifest = archive.verify_partition(archived, "2026-12")
    conn = FakeConn()
    conn.schema_exists = True
    conn.existing = {"api_items"}
    with pytest.raises(restore.RestoreError, match="use --replace"):
        restore.restore_partition(conn, manifest, archived / "2026-12", "archive_restore")
    conn = FakeConn()
    conn.schema_exists = True
    conn.existing = {"api_items"}
    results = restore.restore_partition(
        conn, manifest, archived / "2026-12", "archive_restore", replace=True
    )
    assert 'drop table "archive_restore"."api_items"' in conn.statements()
    assert not any(text.startswith("create schema") for text in conn.statements())
    assert all(result.matches for result in results)


# ---------------------------------------------------------------- cabecera e intérprete


def test_polyglot_header() -> None:
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert lines[1].startswith('""":"')
    assert 'exec "$P" "$0" "$@"' in lines[1]
    assert lines[1].index("VIRTUAL_ENV") < lines[1].index(".venv/bin/python")
    assert lines[1].index(".venv/bin/python") < lines[1].index("P=python3")


def _fake_python(path: Path, label: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho "{label} $*"\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run_copy(tmp_path: Path, env: dict[str, str]) -> str:
    script = tmp_path / "repo" / "scripts" / "restore_from_archive.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(SCRIPT, script)
    result = subprocess.run(
        ["bash", str(script), "--help"], env=env, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def test_interpreter_resolution_order(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    _fake_python(bin_dir / "python3", "python3")
    base_env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    # Sin entorno virtual activo ni .venv: python3 del PATH.
    assert _run_copy(tmp_path, base_env).startswith("python3 ")
    # Con .venv en la raíz del repo.
    _fake_python(tmp_path / "repo" / ".venv" / "bin" / "python", "dotvenv")
    assert _run_copy(tmp_path, base_env).startswith("dotvenv ")
    # El entorno virtual activo tiene prioridad.
    _fake_python(tmp_path / "active" / "bin" / "python", "virtualenv")
    out = _run_copy(tmp_path, {**base_env, "VIRTUAL_ENV": str(tmp_path / "active")})
    assert out.startswith("virtualenv ")
    assert out.endswith("restore_from_archive.py --help")


def test_help_runs_with_bash_and_python() -> None:
    env = {**os.environ, "PATH": f"{ROOT / '.venv' / 'bin'}:{os.environ.get('PATH', '')}"}
    for command in (["bash", str(SCRIPT), "--help"], ["python", str(SCRIPT), "--help"]):
        result = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
        assert "--target-schema" in result.stdout
        assert "--archive-dir" in result.stdout
