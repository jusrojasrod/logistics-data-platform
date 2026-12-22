"""Pruebas de ``scripts/restore_backup.py`` sin base de datos ni Docker.

``subprocess.run`` del script se sustituye por uno falso que responde a
``pg_restore -l`` con una lista TOC sintética y registra el ``argv``, la entrada
y el entorno del ``docker exec`` de la restauración. Las conexiones se sustituyen
por una fábrica falsa; los volcados y manifiestos se escriben en ``tmp_path``.
"""

from __future__ import annotations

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


class FakeDocker:
    """``subprocess.run`` falso para ``pg_restore -l`` y la restauración."""

    def __init__(self, fail_restore: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_restore = fail_restore

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append({"argv": list(argv), **kwargs})
        if "-l" in argv:
            return subprocess.CompletedProcess(argv, 0, TOC, "")
        if self.fail_restore:
            raise subprocess.CalledProcessError(1, argv, "", "pg_restore: error: simulado")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def restore_call(self) -> dict[str, Any]:
        calls = [call for call in self.calls if "-L" in call["argv"]]
        assert len(calls) == 1
        return calls[0]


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


def test_restore_argv_has_no_password(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDocker()
    monkeypatch.setattr(restore.subprocess, "run", fake)
    settings = _settings(password=SENTINEL, dsn_password=SENTINEL)
    dump = PurePosixPath("/opt/airflow/backups/20261220T060005Z/nexora.dump")

    restore.restore_dump(settings, TARGET, dump)

    assert len(fake.calls) == 2
    for call in fake.calls:
        assert not [arg for arg in call["argv"] if SENTINEL in arg]
    call = fake.restore_call()
    argv = call["argv"]
    assert argv[:2] == ["docker", "exec"]
    assert "PGPASSWORD" in argv
    assert argv[argv.index("PGPASSWORD") - 1] == "-e"
    assert not [arg for arg in argv if arg.startswith("PGPASSWORD=")]
    for option in (
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "--no-password",
    ):
        assert option in argv
    assert argv[argv.index("-L") + 1] == "/dev/stdin"
    assert argv[-1] == str(dump)
    dbname = next(arg for arg in argv if arg.startswith("--dbname="))
    params = conninfo_to_dict(dbname.removeprefix("--dbname="))
    assert params["host"] == "postgres"
    assert params["dbname"] == TARGET
    assert "password" not in params
    assert call["env"]["PGPASSWORD"] == SENTINEL
    assert "pg_stat_statements" not in call["input"]
    assert "TABLE DATA core dim_carrier nexora" in call["input"]


def test_restore_failure_raises_restore_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restore.subprocess, "run", FakeDocker(fail_restore=True))
    with pytest.raises(restore.RestoreError, match="simulado"):
        restore.restore_dump(_settings(), TARGET, PurePosixPath("/opt/airflow/backups/x.dump"))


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
) -> tuple[int, FakeDocker]:
    root = tmp_path / "data" / "backups"
    _synthetic_run(root)
    monkeypatch.setattr(restore, "HOST_BACKUP_DIR", root)
    monkeypatch.setattr(restore, "load_settings", _settings)
    fake = FakeDocker()
    monkeypatch.setattr(restore.subprocess, "run", fake)
    nexora_counts = [dict(ROW_COUNTS), nexora_after or dict(ROW_COUNTS)]

    def factory(conninfo: str) -> FakeConnection:
        dbname = conninfo_to_dict(conninfo)["dbname"]
        if dbname == TARGET:
            return FakeConnection("etl_writer", restored_counts)
        if fake.calls:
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
    assert fake.restore_call()["argv"][-1] == "/opt/airflow/backups/20261220T060005Z/nexora.dump"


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
    fake = FakeDocker()
    monkeypatch.setattr(restore.subprocess, "run", fake)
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
    fake = FakeDocker()
    monkeypatch.setattr(restore.subprocess, "run", fake)
    factory = lambda conninfo: FakeConnection("etl_writer", dict(ROW_COUNTS))  # noqa: E731
    code = restore.main(["--target-db", TARGET, "--backup-dir", str(root)], conn_factory=factory)
    assert code == restore.EXIT_FAILED
    assert "destino montado" in capsys.readouterr().err
    assert fake.calls == []
