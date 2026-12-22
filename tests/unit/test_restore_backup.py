"""Pruebas de ``scripts/restore_backup.py`` sin base de datos ni Docker.

``subprocess.run`` y ``subprocess.Popen`` del script se sustituyen por dobles
que responden a ``pg_restore -l`` con una lista TOC sintética, a
``pg_restore -f -`` con un SQL sintético y a ``psql`` con un código configurable,
y registran el ``argv``, la entrada y el entorno de cada ``docker exec``. Las
conexiones se sustituyen por una fábrica falsa; los volcados, manifiestos y
archivos temporales se escriben en ``tmp_path``.
"""

from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from psycopg.conninfo import conninfo_to_dict

from nexora.common.config import Settings
from nexora.governance import backup
from scripts import restore_backup as restore

SENTINEL = "s3ntinel-Etl-Pa55"
TARGET = "nexora_restore_check"
ROW_COUNTS = {"core.dim_carrier": 12, "marts.mart_operations": 7, "meta.pipeline_runs": 0}

TOC = """;
; Archive created at 2026-12-22 01:59:06 UTC
;     dbname: nexora
;
; Selected TOC Entries:
;
8; 2615 16388 SCHEMA - core nexora
3; 3079 16402 EXTENSION - pg_stat_statements
4322; 0 0 COMMENT - EXTENSION pg_stat_statements
2; 3079 16433 EXTENSION - pgcrypto
4323; 0 0 COMMENT - EXTENSION pgcrypto
301; 1259 16500 TABLE core dim_carrier nexora
4400; 0 16500 TABLE DATA core dim_carrier nexora
"""


def _settings(password: str | None = SENTINEL, dsn_password: str | None = None) -> Settings:
    auth = f"etl_writer:{dsn_password}" if dsn_password else "etl_writer"
    values: dict[str, Any] = {
        "_env_file": None,
        "pg_dsn": f"postgresql://{auth}@localhost:5432/nexora",
    }
    if password is not None:
        values["ETL_WRITER_PASSWORD"] = password
    return Settings(**values)


SET_LINE = b"SET transaction_timeout = 0;\n"
SQL_HEAD = b"--\n-- PostgreSQL database dump\n--\n\\restrict abc\n\nSET statement_timeout = 0;\n"
SQL_TAIL = (
    b"SET client_encoding = 'UTF8';\n"
    b"DROP TABLE IF EXISTS core.dim_carrier;\n"
    b"COPY core.dim_carrier (carrier_id, name) FROM stdin;\n"
    b"1\tTransportes \xc3\x91and\xc3\xba\n"
    b"\\.\n"
    b"\\unrestrict abc\n"
)
SQL = SQL_HEAD + SET_LINE + SQL_TAIL


class FakeProcess:
    """``Popen`` falso de ``pg_restore -f -``: guarda el stdin y sirve ``stdout``."""

    def __init__(self, stdout: bytes, returncode: int, stderr: bytes, errors: Any) -> None:
        self.stdin = io.BytesIO()
        self.stdin.close = lambda: None  # type: ignore[method-assign]
        self.stdout = io.BytesIO(stdout)
        self.returncode = returncode
        self.killed = False
        errors.write(stderr)

    def wait(self) -> int:
        return self.returncode

    def kill(self) -> None:
        self.killed = True


class FakeDocker:
    """Dobles de ``subprocess.run`` y ``subprocess.Popen`` para las tres llamadas."""

    def __init__(self, sql: bytes = SQL, restore_code: int = 0, psql_code: int = 0) -> None:
        self.calls: list[dict[str, Any]] = []
        self.sql = sql
        self.restore_code = restore_code
        self.psql_code = psql_code
        self.processes: list[FakeProcess] = []

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        call: dict[str, Any] = {"argv": list(argv), "kind": "run", **kwargs}
        self.calls.append(call)
        if "-l" in argv:
            return subprocess.CompletedProcess(argv, 0, TOC, "")
        assert restore.PSQL_BINARY in argv
        sql_file = kwargs["stdin"]
        call["sql"] = sql_file.read()
        call["sql_path"] = sql_file.name
        call["sql_mode"] = os.stat(sql_file.name).st_mode & 0o777
        stderr = b"psql:<stdin>:12: ERROR:  simulado\n" if self.psql_code else b""
        return subprocess.CompletedProcess(argv, self.psql_code, None, stderr)

    def popen(self, argv: list[str], **kwargs: Any) -> FakeProcess:
        stderr = b"pg_restore: error: simulado\n" if self.restore_code else b""
        process = FakeProcess(self.sql, self.restore_code, stderr, kwargs["stderr"])
        self.calls.append({"argv": list(argv), "kind": "popen", "process": process, **kwargs})
        self.processes.append(process)
        return process

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
        monkeypatch.setattr(restore.subprocess, "run", self.run)
        monkeypatch.setattr(restore.subprocess, "Popen", self.popen)
        return self

    def call(self, marker: str) -> dict[str, Any]:
        calls = [call for call in self.calls if marker in call["argv"]]
        assert len(calls) == 1
        return calls[0]

    def list_call(self) -> dict[str, Any]:
        return self.call("-l")

    def sql_call(self) -> dict[str, Any]:
        return self.call("-f")

    def psql_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if restore.PSQL_BINARY in call["argv"]]


@pytest.fixture
def temp_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Carpeta de los archivos temporales del script, vacía al empezar."""
    folder = tmp_path / "tmp"
    folder.mkdir()
    monkeypatch.setattr(restore.tempfile, "tempdir", str(folder))
    return folder


# Guardia de --target-db


@pytest.mark.parametrize(
    "name", ["nexora", "airflow", "superset", "postgres", "template1", "scratch", "_restore_check"]
)
def test_guard_rejects_name(name: str) -> None:
    with pytest.raises(ValueError):
        restore.validate_target_name(name)


def test_guard_accepts_restore_check_name() -> None:
    assert restore.validate_target_name(TARGET) == TARGET


@pytest.mark.parametrize("name", ["nexora", "airflow", "postgres", "nexora_copy"])
def test_main_rejects_target_before_connecting(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_connection(conninfo: str) -> Any:
        raise AssertionError("no debe conectar")

    assert restore.main(["--target-db", name], conn_factory=no_connection) == restore.EXIT_USAGE
    assert "error:" in capsys.readouterr().err


class FakeConnection:
    """Conexión falsa: responde al dueño de la base y a los conteos."""

    def __init__(self, owner: str | None, counts: dict[str, int]) -> None:
        self.owner = owner
        self.counts = counts
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def cursor(self) -> FakeConnection:
        return self

    def execute(self, query: Any, params: Any = None) -> None:
        text = query if isinstance(query, str) else repr(query)
        if "pg_database" in text:
            self._rows = [] if self.owner is None else [(self.owner,)]
        elif "pg_class" in text:
            self._rows = [tuple(table.split(".", 1)) for table in sorted(self.counts)]
        else:
            table = next(t for t in self.counts if all(p in text for p in t.split(".")))
            self._rows = [(self.counts[table],)]

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


@pytest.mark.parametrize(("owner", "code"), [(None, 2), ("nexora", 2)])
def test_main_rejects_missing_or_foreign_target(
    owner: str | None, code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(restore, "load_settings", _settings)
    factory = lambda conninfo: FakeConnection(owner, {})  # noqa: E731
    assert restore.main(["--target-db", TARGET], conn_factory=factory) == code


def test_main_missing_password_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(restore, "load_settings", lambda: _settings(password=None))

    def no_connection(conninfo: str) -> Any:
        raise AssertionError("no debe conectar")

    assert restore.main(["--target-db", TARGET], conn_factory=no_connection) == restore.EXIT_FAILED
    assert "ETL_WRITER_PASSWORD" in capsys.readouterr().err


def test_etl_password_falls_back_to_dsn() -> None:
    assert restore.etl_password(_settings(password=None, dsn_password=SENTINEL)) == SENTINEL
    with pytest.raises(restore.RestoreError, match="falta la contraseña"):
        restore.etl_password(_settings(password=None))


# Ejecución más reciente y destino montado


def test_latest_run_skips_partial_and_foreign_names(tmp_path: Path) -> None:
    for name in (
        "20261213T060000Z",
        "20261220T060005Z",
        "20261221T060000Z.partial",
        "99999999T999999Z-copy",
        "notes",
    ):
        (tmp_path / name).mkdir()
    (tmp_path / "20261230T000000Z").write_text("no es carpeta", "utf-8")
    assert restore.latest_run(tmp_path).name == "20261220T060005Z"


def test_latest_run_without_runs_fails(tmp_path: Path) -> None:
    (tmp_path / "20261221T060000Z.partial").mkdir()
    with pytest.raises(restore.RestoreError, match="no hay ejecuciones"):
        restore.latest_run(tmp_path)
    with pytest.raises(restore.RestoreError, match="no existe"):
        restore.latest_run(tmp_path / "missing")


def test_container_path_maps_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restore, "HOST_BACKUP_DIR", tmp_path / "data" / "backups")
    host = tmp_path / "data" / "backups" / "20261220T060005Z" / "nexora.dump"
    assert restore.container_path(host) == PurePosixPath(
        "/opt/airflow/backups/20261220T060005Z/nexora.dump"
    )
    with pytest.raises(restore.RestoreError, match="destino montado"):
        restore.container_path(tmp_path / "elsewhere" / "nexora.dump")


# Filtro TOC


def test_filter_toc_drops_only_pg_stat_statements() -> None:
    filtered = restore.filter_toc(TOC)
    assert "pg_stat_statements" not in filtered
    assert "EXTENSION - pgcrypto" in filtered
    assert "COMMENT - EXTENSION pgcrypto" in filtered
    assert "TABLE DATA core dim_carrier nexora" in filtered
    assert filtered.startswith(";\n; Archive created at")
    assert len(filtered.splitlines()) == len(TOC.splitlines()) - 2


# Comparación de conteos


def test_compare_counts_equal() -> None:
    rows = restore.compare_counts(ROW_COUNTS, dict(ROW_COUNTS))
    assert [row.table for row in rows] == sorted(ROW_COUNTS)
    assert all(row.matches for row in rows)


def test_compare_counts_different() -> None:
    restored = {**ROW_COUNTS, "core.dim_carrier": 11}
    rows = {row.table: row for row in restore.compare_counts(ROW_COUNTS, restored)}
    assert not rows["core.dim_carrier"].matches
    assert rows["marts.mart_operations"].matches


def test_compare_counts_different_sets() -> None:
    expected = dict(ROW_COUNTS)
    restored = {k: v for k, v in ROW_COUNTS.items() if k != "meta.pipeline_runs"}
    restored["meta.extra"] = 0
    rows = {row.table: row for row in restore.compare_counts(expected, restored)}
    assert rows["meta.pipeline_runs"].restored is None
    assert not rows["meta.pipeline_runs"].matches
    assert rows["meta.extra"].expected is None
    assert not rows["meta.extra"].matches


# Conninfo y argv sin contraseña


def test_restore_conninfo_has_no_password() -> None:
    params = conninfo_to_dict(restore.restore_conninfo(_settings(dsn_password=SENTINEL), TARGET))
    assert params["host"] == "postgres"
    assert params["port"] == "5432"
    assert params["dbname"] == TARGET
    assert params["user"] == "etl_writer"
    assert "password" not in params


def test_restore_argv_has_no_password(monkeypatch: pytest.MonkeyPatch, temp_dir: Path) -> None:
    fake = FakeDocker().install(monkeypatch)
    settings = _settings(password=SENTINEL, dsn_password=SENTINEL)
    dump = PurePosixPath("/opt/airflow/backups/20261220T060005Z/nexora.dump")

    restore.restore_dump(settings, TARGET, dump)

    assert len(fake.calls) == 3
    for call in fake.calls:
        assert not [arg for arg in call["argv"] if SENTINEL in arg]

    for call in (fake.list_call(), fake.sql_call()):
        argv = call["argv"]
        assert argv[:2] == ["docker", "exec"]
        assert "pg_restore" in argv
        assert not [arg for arg in argv if "PGPASSWORD" in arg]
        assert not [arg for arg in argv if arg.startswith("--dbname")]
        assert "PGPASSWORD" not in (call.get("env") or {})

    sql_argv = fake.sql_call()["argv"]
    for option in ("-f", "-", "-L", "/dev/stdin", "--clean", "--if-exists"):
        assert option in sql_argv
    for option in ("--no-owner", "--no-privileges"):
        assert option in sql_argv
    assert sql_argv[sql_argv.index("-f") + 1] == "-"
    assert sql_argv[sql_argv.index("-L") + 1] == "/dev/stdin"
    assert sql_argv[-1] == str(dump)
    for option in ("--exit-on-error", "--no-password"):
        assert option not in sql_argv
    toc_sent = fake.sql_call()["process"].stdin.getvalue().decode()
    assert "pg_stat_statements" not in toc_sent
    assert "TABLE DATA core dim_carrier nexora" in toc_sent

    (psql,) = fake.psql_calls()
    argv = psql["argv"]
    assert argv[:2] == ["docker", "exec"]
    assert "-i" in argv
    assert argv[argv.index("PGPASSWORD") - 1] == "-e"
    assert not [arg for arg in argv if arg.startswith("PGPASSWORD=")]
    assert "/usr/python/bin/psql" in argv
    assert argv[argv.index("-v") + 1] == "ON_ERROR_STOP=1"
    for option in ("--single-transaction", "--no-password", "--no-psqlrc"):
        assert option in argv
    dbname = next(arg for arg in argv if arg.startswith("--dbname="))
    params = conninfo_to_dict(dbname.removeprefix("--dbname="))
    assert params["host"] == "postgres"
    assert params["dbname"] == TARGET
    assert "password" not in params
    assert psql["env"]["PGPASSWORD"] == SENTINEL


# Filtro del SQL de pg_restore


def _filter(sql: bytes) -> bytes:
    sink = io.BytesIO()
    written = restore.filter_sql(io.BytesIO(sql), sink)
    assert written == len(sink.getvalue())
    return sink.getvalue()


def test_transaction_timeout_single_line_is_removed() -> None:
    assert _filter(SQL) == SQL_HEAD + SQL_TAIL


def test_transaction_timeout_absent_leaves_sql_unchanged() -> None:
    sql = SQL_HEAD + SQL_TAIL
    assert _filter(sql) == sql


def test_transaction_timeout_twice_is_an_error() -> None:
    with pytest.raises(restore.RestoreError, match="más de una vez"):
        _filter(SQL_HEAD + SET_LINE + SQL_TAIL + SET_LINE)


@pytest.mark.parametrize(
    "variant",
    [
        b"SET transaction_timeout = 5;\n",
        b"SET transaction_timeout  = 0;\n",
        b" SET transaction_timeout = 0;\n",
        b"SET transaction_timeout = 0; \n",
        b"SET transaction_timeout=0;\n",
        b"SET transaction_timeout = 0;\r\n",
        b"set transaction_timeout = 0;\n",
    ],
)
def test_transaction_timeout_variants_pass_intact(variant: bytes) -> None:
    sql = SQL_HEAD + variant + SQL_TAIL
    assert _filter(sql) == sql
    assert _filter(SQL_HEAD + variant + SET_LINE + SQL_TAIL) == sql


def test_transaction_timeout_last_line_without_newline_is_removed() -> None:
    assert _filter(SQL_TAIL + SET_LINE.rstrip(b"\n")) == SQL_TAIL


def test_transaction_timeout_twice_does_not_run_psql(
    monkeypatch: pytest.MonkeyPatch, temp_dir: Path
) -> None:
    fake = FakeDocker(sql=SET_LINE + SQL + SET_LINE).install(monkeypatch)
    with pytest.raises(restore.RestoreError, match="más de una vez"):
        restore.restore_dump(_settings(), TARGET, PurePosixPath("/opt/airflow/backups/x.dump"))
    assert fake.psql_calls() == []
    assert fake.processes[0].killed
    assert list(temp_dir.iterdir()) == []


# Restauración: SQL aplicado, fallos y archivo temporal


def test_restore_applies_filtered_sql_and_removes_temp_file(
    monkeypatch: pytest.MonkeyPatch, temp_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeDocker().install(monkeypatch)
    size = restore.restore_dump(_settings(), TARGET, PurePosixPath("/opt/airflow/backups/x.dump"))
    (psql,) = fake.psql_calls()
    assert psql["sql"] == SQL_HEAD + SQL_TAIL
    assert size == len(SQL_HEAD + SQL_TAIL)
    assert f"SQL generado: {size} bytes" in capsys.readouterr().out
    assert psql["sql_mode"] == 0o600
    assert Path(psql["sql_path"]).parent == temp_dir
    assert psql["stdout"] == subprocess.DEVNULL
    assert list(temp_dir.iterdir()) == []


def test_pg_restore_failure_does_not_run_psql(
    monkeypatch: pytest.MonkeyPatch, temp_dir: Path
) -> None:
    fake = FakeDocker(restore_code=1).install(monkeypatch)
    with pytest.raises(restore.RestoreError, match="código 1: pg_restore: error: simulado"):
        restore.restore_dump(_settings(), TARGET, PurePosixPath("/opt/airflow/backups/x.dump"))
    assert fake.psql_calls() == []
    assert list(temp_dir.iterdir()) == []


def test_psql_failure_is_reported_and_temp_file_removed(
    monkeypatch: pytest.MonkeyPatch, temp_dir: Path
) -> None:
    fake = FakeDocker(psql_code=3).install(monkeypatch)
    with pytest.raises(restore.RestoreError, match="psql falló con código 3: .*ERROR:  simulado"):
        restore.restore_dump(_settings(), TARGET, PurePosixPath("/opt/airflow/backups/x.dump"))
    assert len(fake.psql_calls()) == 1
    assert list(temp_dir.iterdir()) == []


# Flujo completo con manifiestos sintéticos


def _synthetic_run(root: Path, name: str = "20261220T060005Z") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    entries = []
    for database in backup.DATABASES:
        path = folder / f"{database}{backup.DUMP_SUFFIX}"
        path.write_bytes(f"contenido {database}".encode() * 50)
        snapshot = (
            backup.Snapshot("snap", "2026-12-20T06:00:05+00:00", ROW_COUNTS)
            if database == backup.SNAPSHOT_DATABASE
            else None
        )
        entries.append(backup.manifest_entry(path, database, name, "18.6", snapshot))
    backup.write_manifests(folder, entries)
    return folder


def _full_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restored_counts: dict[str, int],
    nexora_after: dict[str, int] | None = None,
    psql_code: int = 0,
) -> tuple[int, FakeDocker]:
    temp_dir = tmp_path / "tmp"
    temp_dir.mkdir()
    root = tmp_path / "data" / "backups"
    _synthetic_run(root)
    monkeypatch.setattr(restore, "HOST_BACKUP_DIR", root)
    monkeypatch.setattr(restore, "load_settings", _settings)
    monkeypatch.setattr(restore.tempfile, "tempdir", str(temp_dir))
    fake = FakeDocker(psql_code=psql_code).install(monkeypatch)
    nexora_counts = [dict(ROW_COUNTS), nexora_after or dict(ROW_COUNTS)]

    def factory(conninfo: str) -> FakeConnection:
        dbname = conninfo_to_dict(conninfo)["dbname"]
        if dbname == TARGET:
            return FakeConnection("etl_writer", restored_counts)
        if fake.psql_calls():
            return FakeConnection("etl_writer", nexora_counts[1])
        return FakeConnection("etl_writer", nexora_counts[0])

    code = restore.main(["--target-db", TARGET, "--backup-dir", str(root)], conn_factory=factory)
    return code, fake


def test_main_restores_and_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, fake = _full_run(tmp_path, monkeypatch, dict(ROW_COUNTS))
    out = capsys.readouterr().out
    assert code == restore.EXIT_OK
    assert "core.dim_carrier | 12 | 12" in out
    assert "conteos iguales: 3 tablas" in out
    assert f"SQL generado: {len(SQL_HEAD + SQL_TAIL)} bytes" in out
    assert fake.sql_call()["argv"][-1] == "/opt/airflow/backups/20261220T060005Z/nexora.dump"
    assert list((tmp_path / "tmp").iterdir()) == []


def test_main_psql_failure_exits_1_with_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, fake = _full_run(tmp_path, monkeypatch, dict(ROW_COUNTS), psql_code=3)
    err = capsys.readouterr().err
    assert code == restore.EXIT_FAILED
    assert "psql falló con código 3" in err
    assert "ERROR:  simulado" in err
    assert len(fake.psql_calls()) == 1
    assert list((tmp_path / "tmp").iterdir()) == []


def test_main_count_mismatch_exits_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, _ = _full_run(tmp_path, monkeypatch, {**ROW_COUNTS, "core.dim_carrier": 11})
    assert code == restore.EXIT_FAILED


def test_main_source_changed_exits_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    changed = {**ROW_COUNTS, "meta.pipeline_runs": 1}
    code, _ = _full_run(tmp_path, monkeypatch, dict(ROW_COUNTS), nexora_after=changed)
    assert code == restore.EXIT_FAILED


def test_main_altered_dump_exits_1_without_restoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data" / "backups"
    folder = _synthetic_run(root)
    dump = folder / "nexora.dump"
    data = bytearray(dump.read_bytes())
    data[10] ^= 0xFF
    dump.write_bytes(bytes(data))
    monkeypatch.setattr(restore, "HOST_BACKUP_DIR", root)
    monkeypatch.setattr(restore, "load_settings", _settings)
    fake = FakeDocker().install(monkeypatch)
    opened: list[str] = []

    def factory(conninfo: str) -> FakeConnection:
        opened.append(conninfo_to_dict(conninfo)["dbname"])
        return FakeConnection("etl_writer", dict(ROW_COUNTS))

    code = restore.main(["--target-db", TARGET, "--backup-dir", str(root)], conn_factory=factory)
    assert code == restore.EXIT_FAILED
    assert "sha256 no coincide" in capsys.readouterr().err
    assert fake.calls == []
    assert opened == ["nexora"]


def test_main_outside_mount_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "copy"
    _synthetic_run(root)
    monkeypatch.setattr(restore, "HOST_BACKUP_DIR", tmp_path / "data" / "backups")
    monkeypatch.setattr(restore, "load_settings", _settings)
    fake = FakeDocker().install(monkeypatch)
    factory = lambda conninfo: FakeConnection("etl_writer", dict(ROW_COUNTS))  # noqa: E731
    code = restore.main(["--target-db", TARGET, "--backup-dir", str(root)], conn_factory=factory)
    assert code == restore.EXIT_FAILED
    assert "destino montado" in capsys.readouterr().err
    assert fake.calls == []
