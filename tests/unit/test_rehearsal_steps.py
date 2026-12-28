"""Pruebas de ``steps.sh`` con ``docker`` y ``sudo`` falsos que anotan cada llamada."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.rehearsal.checks import DAGS
from scripts.rehearsal.environment import ROOT
from scripts.rehearsal.phase import LIMITS, STEPS

PHASES = re.findall(r"^phase_(\w+)\(\)", STEPS.read_text(encoding="utf-8"), re.M)
FAKE = """#!/bin/sh
echo "$(basename "$0") $*" >> "$CALLS"
if [ -n "${FAIL_ON:-}" ]; then
    case "$*" in *"$FAIL_ON"*) exit 1 ;; esac
fi
exit 0
"""


@pytest.fixture
def fake_env(tmp_path: Path) -> dict[str, str]:
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("docker", "sudo"):
        script = folder / name
        script.write_text(FAKE, encoding="utf-8")
        script.chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    return {
        "PATH": f"{folder}:{Path(sys.executable).parent}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "CALLS": str(calls),
        "DOCKERHUB_USERNAME": "user",
        "DOCKERHUB_TOKEN": "token",
    }


def _run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60, check=False
    )


def _calls(env: dict[str, str]) -> list[str]:
    return Path(env["CALLS"]).read_text(encoding="utf-8").splitlines()


def test_phases_have_a_time_limit() -> None:
    assert PHASES[0] == "images"
    assert set(PHASES) <= set(LIMITS)


@pytest.mark.parametrize("value", [None, "false", ""])
@pytest.mark.parametrize("name", PHASES)
def test_phases_do_nothing_outside_github(
    fake_env: dict[str, str], name: str, value: str | None
) -> None:
    if value is not None:
        fake_env["GITHUB_ACTIONS"] = value

    result = _run(["bash", str(STEPS), name], fake_env)

    assert result.returncode == 2
    assert _calls(fake_env) == []


@pytest.mark.parametrize("arguments", [["verify"], *(["run-dag", dag] for dag in DAGS)])
def test_checks_do_nothing_outside_github(fake_env: dict[str, str], arguments: list[str]) -> None:
    result = _run([sys.executable, "-m", "scripts.rehearsal.checks", *arguments], fake_env)

    assert result.returncode == 2
    assert _calls(fake_env) == []


def test_images_closes_the_session_and_stops_when_the_build_fails(
    fake_env: dict[str, str],
) -> None:
    fake_env |= {"GITHUB_ACTIONS": "true", "FAIL_ON": " build "}

    result = _run(["bash", str(STEPS), "images"], fake_env)

    calls = _calls(fake_env)
    assert result.returncode != 0
    assert any(" build airflow-init mock-api superset" in call for call in calls)
    assert calls[-1] == "docker logout"
    assert not any("builder prune" in call for call in calls)


def test_images_calls_docker_in_order_without_the_token(fake_env: dict[str, str]) -> None:
    fake_env |= {"GITHUB_ACTIONS": "true"}

    result = _run(["bash", str(STEPS), "images"], fake_env)

    files = "-f docker-compose.yml -f docker-compose.bi.yml -f docker-compose.rehearsal.yml"
    assert result.returncode == 0, result.stderr
    assert _calls(fake_env) == [
        "docker login --username user --password-stdin",
        f"docker compose {files} pull --quiet postgres mongo redis",
        f"docker compose {files} build airflow-init mock-api superset",
        "docker builder prune -af",
        "docker system df",
        "docker logout",
    ]


def test_images_fails_without_the_docker_hub_token(fake_env: dict[str, str]) -> None:
    fake_env |= {"GITHUB_ACTIONS": "true"}
    del fake_env["DOCKERHUB_TOKEN"]

    assert _run(["bash", str(STEPS), "images"], fake_env).returncode != 0
    assert not any(" build " in call for call in _calls(fake_env))


def test_unknown_phase_is_rejected(fake_env: dict[str, str]) -> None:
    fake_env |= {"GITHUB_ACTIONS": "true"}

    assert _run(["bash", str(STEPS), "other"], fake_env).returncode == 2
    assert _calls(fake_env) == []


def test_steps_keep_strict_mode() -> None:
    text = STEPS.read_text(encoding="utf-8")
    assert "\nset -euo pipefail\n" in text
    assert text.rstrip().endswith('\n"phase_${phase}"')
    assert os.linesep == "\n"
