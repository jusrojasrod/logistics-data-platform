"""Pruebas de la retención de respaldos por la fecha UTC del nombre de la carpeta.

Sin base de datos ni reloj real: las carpetas sintéticas se crean en ``tmp_path``
y ``now`` es fijo, así que el resultado no depende de ``mtime`` ni del día en que
se ejecutan las pruebas.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from nexora.governance import backup

NOW = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)


def _name(days_ago: int, partial: bool = False, hour: int = 1) -> str:
    stamp = (NOW - timedelta(days=days_ago)).replace(hour=hour, minute=0, second=0)
    return stamp.strftime(backup.RUN_NAME_FORMAT) + (backup.PARTIAL_SUFFIX if partial else "")


def _make_run(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir(parents=True)
    (path / "nexora.dump").write_bytes(b"dump")
    return path


def test_29_and_30_days_are_kept_and_31_is_deleted(tmp_path: Path) -> None:
    for days in (29, 30, 31):
        _make_run(tmp_path, _name(days))

    removed = backup.apply_retention(tmp_path, now=NOW)

    assert removed == [_name(31)]
    assert sorted(p.name for p in tmp_path.iterdir()) == [_name(30), _name(29)]


def test_age_uses_utc_dates_not_elapsed_hours(tmp_path: Path) -> None:
    # 30 días de calendario aunque hayan pasado más de 30 × 24 horas: se conserva.
    late = _make_run(tmp_path, _name(30, hour=0))
    # Fecha local del 2026-12-21 que en UTC ya es el 2026-12-22: 31 días para la de hace 30.
    now_local = datetime(2026, 12, 21, 20, 0, tzinfo=timezone(timedelta(hours=-5)))

    assert backup.expired_runs(tmp_path, NOW) == []
    assert backup.expired_runs(tmp_path, now_local) == [late]


def test_orphan_partial_follows_the_same_rule(tmp_path: Path) -> None:
    _make_run(tmp_path, _name(31, partial=True))
    _make_run(tmp_path, _name(1, partial=True))

    removed = backup.apply_retention(tmp_path, now=NOW)

    assert removed == [_name(31, partial=True)]
    assert [p.name for p in tmp_path.iterdir()] == [_name(1, partial=True)]


def test_names_outside_the_pattern_are_never_touched(tmp_path: Path) -> None:
    old = _name(400)
    foreign = [
        f"{old}.old",
        f"x{old}",
        old.removesuffix("Z"),
        "2025-01-01",
        "20261399T000000Z",
        "notes",
    ]
    for name in foreign:
        _make_run(tmp_path, name)
    (tmp_path / _name(90)).write_text("a file, not a run folder")
    os.symlink(_make_run(tmp_path / "elsewhere", _name(90)), tmp_path / _name(91))

    assert backup.apply_retention(tmp_path, now=NOW) == []
    for name in [*foreign, _name(90), _name(91), "elsewhere"]:
        assert (tmp_path / name).exists()
    assert (tmp_path / "elsewhere" / _name(90) / "nexora.dump").exists()


@pytest.mark.parametrize("keep_partial", [False, True])
def test_current_run_is_never_deleted(tmp_path: Path, keep_partial: bool) -> None:
    current = _name(45)
    _make_run(tmp_path, current)
    _make_run(tmp_path, current + backup.PARTIAL_SUFFIX)
    _make_run(tmp_path, _name(31))
    keep = current + backup.PARTIAL_SUFFIX if keep_partial else current

    removed = backup.apply_retention(tmp_path, now=NOW, keep=keep)

    assert removed == [_name(31)]
    assert (tmp_path / current).is_dir()
    assert (tmp_path / (current + backup.PARTIAL_SUFFIX)).is_dir()


def test_recently_created_run_is_kept_with_real_clock(tmp_path: Path) -> None:
    current = datetime.now(UTC).strftime(backup.RUN_NAME_FORMAT)
    _make_run(tmp_path, current)

    assert backup.apply_retention(tmp_path) == []
    assert (tmp_path / current).is_dir()


def test_expired_runs_does_not_delete_and_is_sorted(tmp_path: Path) -> None:
    for days in (60, 31, 45):
        _make_run(tmp_path, _name(days))

    expired = backup.expired_runs(tmp_path, NOW)

    assert [p.name for p in expired] == sorted([_name(60), _name(31), _name(45)])
    assert all(p.is_dir() for p in expired)


def test_missing_root_yields_nothing(tmp_path: Path) -> None:
    assert backup.expired_runs(tmp_path / "missing", NOW) == []
    assert backup.apply_retention(tmp_path / "missing", now=NOW) == []


def test_naive_now_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        backup.expired_runs(tmp_path, datetime(2026, 12, 21, 1, 0))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("20261220T060000Z", (2026, 12, 20)),
        ("20261220T060000Z.partial", (2026, 12, 20)),
        ("20261399T000000Z", None),
        ("20261220T060000Z.tmp", None),
        ("20261220T060000", None),
    ],
)
def test_run_date(name: str, expected: tuple[int, int, int] | None) -> None:
    result = backup.run_date(name)
    assert (result.timetuple()[:3] if result else None) == expected
