"""Pruebas de los permisos de las carpetas y archivos de respaldo, sin base de datos.

``subprocess.run`` de ``backup.py`` se sustituye por un ``pg_dump`` falso que
escribe bytes sintéticos y la instantánea exportada por una falsa. La umask del
proceso se pone en 000 para comprobar que los modos no dependen de ella.
"""

from __future__ import annotations

import os
import stat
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

NOW = datetime(2026, 12, 20, 6, 0, 5, tzinfo=UTC)
RUN = "20261220T060005Z"
FILES = ["airflow.dump", "manifest.jsonl", "manifest.sha256", "nexora.dump", "superset.dump"]


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        backup_pg_dsn="postgresql://backup_reader:secret-Pa55@postgres:5432/nexora",
        BACKUP_READER_PASSWORD="secret-Pa55",
    )


def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    if argv[1:] == ["--version"]:
        return subprocess.CompletedProcess(argv, 0, "pg_dump (PostgreSQL) 18.6\n", "")
    options = dict(arg.split("=", 1) for arg in argv[1:] if "=" in arg)
    dbname = conninfo_to_dict(options["--dbname"])["dbname"]
    Path(options["--file"]).write_bytes(f"PGDMP {dbname}".encode() * 100)
    return subprocess.CompletedProcess(argv, 0, "", "")


@contextmanager
def _fake_snapshot(settings: Settings, dbname: str = backup.SNAPSHOT_DATABASE) -> Iterator[Any]:
    yield backup.Snapshot("00000003-0000001B-1", "2026-12-20T06:00:05+00:00", {"core.t": 1})


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup.subprocess, "run", _fake_run)
    monkeypatch.setattr(backup, "exported_snapshot", _fake_snapshot)


@pytest.fixture
def open_umask() -> Iterator[None]:
    previous = os.umask(0)
    try:
        yield
    finally:
        os.umask(previous)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_modes_constants() -> None:
    assert backup.RUN_DIR_MODE == 0o700
    assert backup.RUN_FILE_MODE == 0o600


def test_run_backup_restricts_modes_with_open_umask(
    tmp_path: Path, fakes: None, open_umask: None
) -> None:
    final = backup.run_backup(tmp_path, now=NOW, settings=_settings())

    assert final == tmp_path / RUN
    assert _mode(final) == 0o700
    assert sorted(p.name for p in final.iterdir()) == FILES
    assert {name: _mode(final / name) for name in FILES} == dict.fromkeys(FILES, 0o600)
    assert backup.verify_manifest(final) == []


def test_modes_are_set_before_verification(
    tmp_path: Path, fakes: None, open_umask: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, int] = {}
    real_verify = backup.verify_manifest

    def spy(folder: Path, databases: Any = backup.DATABASES) -> list[str]:
        assert folder.name == RUN + backup.PARTIAL_SUFFIX
        seen[folder.name] = _mode(folder)
        seen.update({p.name: _mode(p) for p in folder.iterdir()})
        return real_verify(folder, databases)

    monkeypatch.setattr(backup, "verify_manifest", spy)

    backup.run_backup(tmp_path, now=NOW, settings=_settings())

    assert seen == {RUN + backup.PARTIAL_SUFFIX: 0o700, **dict.fromkeys(FILES, 0o600)}


@pytest.mark.parametrize("failing", ["partial", "nexora.dump", "manifest.jsonl"])
def test_chmod_failure_deletes_partial(
    tmp_path: Path, fakes: None, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    real_chmod = os.chmod

    def chmod(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        name = Path(path).name
        if (failing == "partial" and name.endswith(backup.PARTIAL_SUFFIX)) or name == failing:
            raise PermissionError(1, "Operation not permitted", str(path))
        real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(backup.os, "chmod", chmod)

    with pytest.raises(PermissionError):
        backup.run_backup(tmp_path, now=NOW, settings=_settings())

    assert list(tmp_path.iterdir()) == []
