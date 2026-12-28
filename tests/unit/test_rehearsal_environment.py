"""Pruebas del ``.env`` del ensayo y de la búsqueda de sus contraseñas."""

from __future__ import annotations

import base64
import re
import stat
from pathlib import Path

import pytest

from scripts.rehearsal import environment, secret_scan

TEMPLATE = environment.TEMPLATE.read_text(encoding="utf-8")
SECRET_WORDS = ("PASSWORD", "SECRET", "TOKEN", "KEY")


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / "env"
    assert environment.main(["--output", str(path)]) == 0
    return path


def test_env_file_is_private(env_file: Path) -> None:
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_existing_env_file_is_never_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "env"
    path.write_text("POSTGRES_PASSWORD=propia\n", encoding="utf-8")

    assert environment.main(["--output", str(path), "--mask"]) == 1

    assert path.read_text(encoding="utf-8") == "POSTGRES_PASSWORD=propia\n"
    assert "::add-mask::" not in capsys.readouterr().out


def test_every_secret_of_the_template_is_replaced(env_file: Path) -> None:
    before = environment.parse(TEMPLATE)
    after = environment.parse(env_file.read_text(encoding="utf-8"))
    names = {
        name
        for name in before
        if any(word in name for word in SECRET_WORDS) and name != "SMTP_PASSWORD"
    }

    assert len(names) == 17
    assert set(environment.secret_values(env_file)) == names
    assert all(after[name] != before[name] and len(after[name]) >= 43 for name in names)
    assert len({after[name] for name in names}) == len(names)
    assert after["SMTP_PASSWORD"] == ""


def test_other_variables_keep_their_value(env_file: Path) -> None:
    before = environment.parse(TEMPLATE)
    after = environment.parse(env_file.read_text(encoding="utf-8"))
    changed = {name for name in before if before[name] != after[name]}

    assert set(before) == set(after)
    assert changed - set(environment.secret_values(env_file)) <= {
        "AIRFLOW_UID",
        "NEXORA_MONGO_APP_DSN",
    }


def test_uid_fernet_key_and_mongo_dsn_have_their_format() -> None:
    values = environment.parse(environment.render(TEMPLATE, 1001))

    assert values["AIRFLOW_UID"] == "1001"
    assert len(base64.urlsafe_b64decode(values["AIRFLOW_FERNET_KEY"])) == 32
    assert values["NEXORA_MONGO_APP_DSN"] == (
        f"mongodb://nexora_app:{values['MONGO_APP_PASSWORD']}@mongo:27017/?authSource=admin"
    )


def test_values_are_only_printed_as_masks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert environment.main(["--output", str(tmp_path / "a")]) == 0
    output = capsys.readouterr().out
    assert not any(value in output for value in environment.secret_values(tmp_path / "a").values())

    assert environment.main(["--output", str(tmp_path / "b"), "--mask"]) == 0
    masks = re.findall(r"^::add-mask::(.+)$", capsys.readouterr().out, re.M)
    assert masks == list(environment.secret_values(tmp_path / "b").values())


@pytest.mark.parametrize("name", ["logs/up.log", "site/dashboard.png"])
def test_planted_password_is_found_without_printing_it(
    env_file: Path, tmp_path: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    value = environment.secret_values(env_file)["POSTGRES_PASSWORD"]
    folder = tmp_path / "output"
    planted = folder / name
    planted.parent.mkdir(parents=True)
    (folder / "clean.txt").write_text("sin secretos", encoding="utf-8")
    planted.write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff" + value.encode() + b"\x00\xfe")

    assert secret_scan.main(["--env", str(env_file), str(folder)]) == 1

    captured = capsys.readouterr()
    assert "1 coincidencias en 2 archivos (17 valores)" in captured.out
    assert value not in captured.out + captured.err


def test_clean_files_pass(
    env_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "clean.log"
    log.write_text("contraseña: ***", encoding="utf-8")

    assert secret_scan.main(["--env", str(env_file), str(log)]) == 0
    assert "0 coincidencias en 1 archivos" in capsys.readouterr().out


def test_scan_fails_when_a_path_has_no_files(env_file: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    log = tmp_path / "clean.log"
    log.write_text("x", encoding="utf-8")

    assert secret_scan.main(["--env", str(env_file), str(log), str(empty)]) == 1
    assert secret_scan.main(["--env", str(env_file), str(tmp_path / "missing")]) == 1


@pytest.mark.parametrize("content", ["POSTGRES_PASSWORD=corta\n", "POSTGRES_DB=nexora\n"])
def test_scan_fails_with_a_short_value_or_without_values(
    tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    env = tmp_path / "env"
    env.write_text(content, encoding="utf-8")
    log = tmp_path / "clean.log"
    log.write_text("x", encoding="utf-8")

    assert secret_scan.main(["--env", str(env), str(log)]) == 1
    captured = capsys.readouterr()
    assert "corta" not in captured.out + captured.err
