"""Pruebas del volcado y de los manifiestos de respaldo, sin base de datos.

``subprocess.run`` de ``backup.py`` se sustituye por un ``pg_dump`` falso que
escribe bytes sintéticos en el archivo de ``--file`` y la instantánea exportada
por una falsa con conteos fijos. ``sha256sum -c`` sí es el real.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from psycopg.conninfo import conninfo_to_dict

from nexora.common.config import Settings
from nexora.governance import backup

REAL_RUN = subprocess.run
NOW = datetime(2026, 12, 20, 6, 0, 5, tzinfo=UTC)
RUN = "20261220T060005Z"
SENTINEL = "s3ntinel-Pa55"
ROW_COUNTS = {"core.dim_carrier": 12, "marts.mart_operations": 7, "meta.pipeline_runs": 0}


def _settings(password: str = SENTINEL) -> Settings:
    return Settings(
        _env_file=None,
        backup_pg_dsn=f"postgresql://backup_reader:{password}@postgres:5432/nexora",
        BACKUP_READER_PASSWORD=password,
    )


class FakePgDump:
    """``subprocess.run`` falso: registra cada llamada y simula ``pg_dump``."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[tuple[list[str], dict[str, str] | None]] = []
        self.fail_on = fail_on

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), kwargs.get("env")))
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "pg_dump (PostgreSQL) 18.6\n", "")
        options = dict(arg.split("=", 1) for arg in argv[1:] if "=" in arg)
        dbname = conninfo_to_dict(options["--dbname"])["dbname"]
        if dbname == self.fail_on:
            raise subprocess.CalledProcessError(1, argv, "", "pg_dump: error: simulado")
        Path(options["--file"]).write_bytes(f"PGDMP {dbname}".encode() * 100)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def dump_calls(self) -> list[tuple[list[str], dict[str, str] | None]]:
        return [call for call in self.calls if call[0][1:] != ["--version"]]


@pytest.fixture
def fake_snapshot(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []

    @contextmanager
    def fake(settings: Settings, dbname: str = backup.SNAPSHOT_DATABASE) -> Iterator[Any]:
        opened.append(dbname)
        yield backup.Snapshot("00000003-0000001B-1", "2026-12-20T06:00:05+00:00", ROW_COUNTS)
        opened.append(f"closed:{dbname}")

    monkeypatch.setattr(backup, "exported_snapshot", fake)
    return opened


def _synthetic_run(folder: Path) -> list[dict[str, Any]]:
    folder.mkdir()
    entries = []
    for database in backup.DATABASES:
        path = folder / f"{database}{backup.DUMP_SUFFIX}"
        path.write_bytes(f"contenido {database}".encode() * 50)
        snapshot = (
            backup.Snapshot("id", "2026-12-20T06:00:05+00:00", ROW_COUNTS)
            if database == backup.SNAPSHOT_DATABASE
            else None
        )
        entries.append(backup.manifest_entry(path, database, folder.name, "18.6", snapshot))
    backup.write_manifests(folder, entries)
    return entries


def test_run_name_is_utc() -> None:
    from datetime import timedelta, timezone

    bogota = datetime(2026, 12, 20, 1, 0, 5, tzinfo=timezone(timedelta(hours=-5)))
    assert backup.run_name(bogota) == RUN
    assert backup.RUN_NAME_PATTERN.fullmatch(backup.run_name(NOW))
    with pytest.raises(ValueError):
        backup.run_name(datetime(2026, 12, 20))


def test_sha256_manifest_is_accepted_by_sha256sum(tmp_path: Path) -> None:
    folder = tmp_path / RUN
    _synthetic_run(folder)

    result = REAL_RUN(
        ["sha256sum", "-c", backup.MANIFEST_SHA256],
        cwd=folder,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "airflow.dump: OK",
        "nexora.dump: OK",
        "superset.dump: OK",
    ]
    lines = (folder / backup.MANIFEST_SHA256).read_text().splitlines()
    assert [line.split("  ")[1] for line in lines] == [
        "airflow.dump",
        "nexora.dump",
        "superset.dump",
    ]
    assert all(len(line.split("  ")[0]) == 64 for line in lines)


def test_jsonl_has_one_line_per_dump_and_row_counts_only_in_nexora(tmp_path: Path) -> None:
    folder = tmp_path / RUN
    _synthetic_run(folder)

    lines = (folder / backup.MANIFEST_JSONL).read_text().splitlines()
    entries = [json.loads(line) for line in lines]

    assert len(lines) == 3
    assert [e["database"] for e in entries] == ["airflow", "nexora", "superset"]
    for entry in entries:
        assert entry["file"] == f"{entry['database']}.dump"
        assert entry["format"] == "custom"
        assert entry["run_name"] == RUN
        assert entry["pg_dump_version"] == "18.6"
        assert entry["size_bytes"] == (folder / entry["file"]).stat().st_size
        assert datetime.fromisoformat(entry["created_ts"]).utcoffset().total_seconds() == 0
        has_counts = entry["database"] == "nexora"
        assert ("row_counts" in entry) is has_counts
        assert ("snapshot_ts" in entry) is has_counts
    assert entries[1]["row_counts"] == ROW_COUNTS
    assert backup.verify_manifest(folder) == []


def test_verify_manifest_detects_altered_byte(tmp_path: Path) -> None:
    folder = tmp_path / RUN
    _synthetic_run(folder)
    dump = folder / "nexora.dump"
    data = bytearray(dump.read_bytes())
    data[10] ^= 0xFF
    dump.write_bytes(bytes(data))

    problems = backup.verify_manifest(folder)

    assert any("nexora.dump: sha256" in p for p in problems)
    assert not any("tamaño" in p for p in problems)


def test_verify_manifest_detects_different_size(tmp_path: Path) -> None:
    folder = tmp_path / RUN
    _synthetic_run(folder)
    with (folder / "superset.dump").open("ab") as handle:
        handle.write(b"x")

    problems = backup.verify_manifest(folder)

    assert any("superset.dump: tamaño" in p for p in problems)


def test_verify_manifest_detects_missing_dump_and_manifest(tmp_path: Path) -> None:
    folder = tmp_path / RUN
    _synthetic_run(folder)
    (folder / "airflow.dump").unlink()
    assert any("airflow.dump: el volcado no existe" in p for p in backup.verify_manifest(folder))

    (folder / backup.MANIFEST_JSONL).unlink()
    assert backup.verify_manifest(folder)[0].startswith("manifiesto ilegible")


def test_run_backup_renames_partial_to_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_snapshot: list[str]
) -> None:
    fake = FakePgDump()
    monkeypatch.setattr(backup.subprocess, "run", fake)

    final = backup.run_backup(tmp_path, now=NOW, settings=_settings())

    assert final == tmp_path / RUN
    assert sorted(p.name for p in tmp_path.iterdir()) == [RUN]
    assert sorted(p.name for p in final.iterdir()) == [
        "airflow.dump",
        "manifest.jsonl",
        "manifest.sha256",
        "nexora.dump",
        "superset.dump",
    ]
    dbnames = [
        conninfo_to_dict(_option(argv, "--dbname"))["dbname"] for argv, _ in fake.dump_calls()
    ]
    assert dbnames == ["airflow", "nexora", "superset"]
    snapshots = [_option(argv, "--snapshot") for argv, _ in fake.dump_calls()]
    assert snapshots == [None, "00000003-0000001B-1", None]
    assert all(_option(argv, "--format") == "custom" for argv, _ in fake.dump_calls())
    assert fake_snapshot == ["nexora", "closed:nexora"]
    assert backup.verify_manifest(final) == []
    result = REAL_RUN(
        ["sha256sum", "-c", backup.MANIFEST_SHA256], cwd=final, capture_output=True, check=False
    )
    assert result.returncode == 0


def test_partial_is_removed_when_pg_dump_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_snapshot: list[str]
) -> None:
    monkeypatch.setattr(backup.subprocess, "run", FakePgDump(fail_on="nexora"))

    with pytest.raises(subprocess.CalledProcessError):
        backup.run_backup(tmp_path, now=NOW, settings=_settings())

    assert list(tmp_path.iterdir()) == []
    assert fake_snapshot == ["nexora"]


def test_run_backup_requires_existing_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_snapshot: list[str]
) -> None:
    monkeypatch.setattr(backup.subprocess, "run", FakePgDump())

    with pytest.raises(FileNotFoundError):
        backup.run_backup(tmp_path / "missing", now=NOW, settings=_settings())

    assert not (tmp_path / "missing").exists()


def test_run_backup_refuses_existing_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_snapshot: list[str]
) -> None:
    monkeypatch.setattr(backup.subprocess, "run", FakePgDump())
    (tmp_path / RUN).mkdir()

    with pytest.raises(FileExistsError):
        backup.run_backup(tmp_path, now=NOW, settings=_settings())

    assert [p.name for p in tmp_path.iterdir()] == [RUN]


def test_dump_argv_has_no_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakePgDump()
    monkeypatch.setattr(backup.subprocess, "run", fake)
    settings = _settings(SENTINEL)
    assert SENTINEL in settings.backup_pg_dsn

    backup.dump_database(settings, "nexora", tmp_path / "nexora.dump", snapshot="snap-1")

    [(argv, env)] = fake.calls
    assert argv[0] == "pg_dump"
    assert not [arg for arg in argv if SENTINEL in arg]
    dbname = conninfo_to_dict(_option(argv, "--dbname"))
    assert "password" not in dbname
    assert dbname["dbname"] == "nexora"
    assert dbname["user"] == "backup_reader"
    assert "--no-password" in argv
    assert env is not None
    assert env["PGPASSWORD"] == SENTINEL


def test_pg_dump_version_parses_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup.subprocess, "run", FakePgDump())
    assert backup.pg_dump_version() == "18.6"


def test_count_tables_uses_identifiers() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[Any] = []
            self._rows: list[Any] = []

        def execute(self, statement: Any, params: Any = None) -> None:
            self.statements.append((statement, params))
            if params is not None:
                self._rows = [("core", "dim_carrier"), ("meta", "odd name")]
            else:
                self._rows = [(len(self.statements) * 10,)]

        def fetchall(self) -> list[Any]:
            return self._rows

        def fetchone(self) -> Any:
            return self._rows[0]

    cursor = Cursor()
    counts = backup.count_tables(cursor)

    assert counts == {"core.dim_carrier": 20, "meta.odd name": 30}
    assert cursor.statements[0] == (backup.COUNTED_TABLES_SQL, (["core", "marts", "meta"],))
    assert "relkind in ('r', 'p')" in backup.COUNTED_TABLES_SQL


def _option(argv: list[str], name: str) -> str | None:
    for arg in argv:
        if arg.startswith(f"{name}="):
            return arg.split("=", 1)[1]
    return None
