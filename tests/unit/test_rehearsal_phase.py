"""Pruebas del envoltorio que mide, oculta y corta las fases del ensayo.

Todas las lecturas son simuladas: ninguna prueba consulta Docker ni los cgroups reales.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.rehearsal import phase
from scripts.rehearsal.phase import ContainerMemory, Disk

GIB = 1024**3
SECRET = "0123456789abcdef0123456789abcdef"


class FakeProbe:
    """Lecturas fijas; la última de ``disks`` se repite."""

    def __init__(self, *disks: Disk, oom_kill: int = 0) -> None:
        self._disks = list(disks) or [Disk("docker", 20 * GIB, 50 * GIB)]
        self._oom_kill = oom_kill

    def disks(self) -> list[Disk]:
        return [self._disks.pop(0) if len(self._disks) > 1 else self._disks[0]]

    def host_memory(self) -> int:
        return 3 * GIB

    def containers(self) -> list[ContainerMemory]:
        return [ContainerMemory("scheduler", 500 * 1024**2, self._oom_kill)]


@pytest.fixture(autouse=True)
def no_docker(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Cualquier llamada a Docker de estas pruebas es un error."""

    def fail(*args: str) -> str:
        raise AssertionError(f"llamada a docker: {args}")

    monkeypatch.setattr(phase, "_docker_output", fail)
    yield


def _run(work_dir: Path, code: str, name: str = "seed", **options: object) -> int:
    settings: dict[str, object] = {
        "limit_seconds": 30,
        "probe": FakeProbe(),
        "values": [SECRET],
        "work_dir": work_dir,
        "interval": 0.05,
        "grace": 5,
        **options,
    }
    return phase.run_phase(name, [sys.executable, "-c", code], **settings)  # type: ignore[arg-type]


def test_each_phase_adds_one_row_with_its_measures(tmp_path: Path) -> None:
    probe = FakeProbe(Disk("docker", 20 * GIB, 50 * GIB), Disk("docker", 26 * GIB, 44 * GIB))

    assert _run(tmp_path, "pass", "images", probe=probe) == 0
    assert _run(tmp_path, "pass", "up") == 0

    first, second = phase.read_phases(tmp_path)
    assert (first["phase"], second["phase"]) == ("images", "up")
    assert first["seconds"] >= 0
    assert first["disks"]["docker"] == {
        "used_start": 20 * GIB,
        "used_peak": 26 * GIB,
        "free_min": 44 * GIB,
    }
    assert first["host_memory_peak"] == 3 * GIB
    assert first["containers"] == {"scheduler": {"anon_peak": 500 * 1024**2, "oom_kill": 0}}


def test_exit_code_is_kept(tmp_path: Path) -> None:
    assert _run(tmp_path, "raise SystemExit(7)") == 7
    assert phase.read_phases(tmp_path)[0]["exit_code"] == 7


def test_secret_is_hidden_in_the_console_and_kept_in_the_log(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    code = f"import sys; print('clave {SECRET}'); print('error {SECRET}', file=sys.stderr)"

    assert _run(tmp_path, code) == 0

    captured = capfd.readouterr()
    assert SECRET not in captured.out + captured.err
    assert "clave ***" in captured.out
    assert "error ***" in captured.out
    assert (tmp_path / "logs" / "seed.log").read_text().count(SECRET) == 2


def test_low_disk_stops_the_process(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    marker = tmp_path / "finished"
    code = f"import time; time.sleep(20); open({str(marker)!r}, 'w')"
    probe = FakeProbe(Disk("docker", 20 * GIB, 50 * GIB), Disk("docker", 69 * GIB, GIB - 1))

    assert _run(tmp_path, code, "images", probe=probe) == phase.EXIT_NO_SPACE == 75

    assert not marker.exists()
    row = phase.read_phases(tmp_path)[0]
    assert row["exit_code"] == 75
    assert row["seconds"] < 15
    output = capsys.readouterr().out
    assert f"SIN ESPACIO fase=images disco=docker libre={GIB - 1} usado={69 * GIB}" in output


def test_time_limit_stops_the_process_and_its_children(tmp_path: Path) -> None:
    marker = tmp_path / "child"
    child = f"import time; time.sleep(3); open({str(marker)!r}, 'w')"
    code = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"

    assert _run(tmp_path, code, limit_seconds=0.5) == phase.EXIT_TIMEOUT == 124

    row = phase.read_phases(tmp_path)[0]
    assert row["exit_code"] == 124
    assert row["seconds"] < 3
    assert not marker.exists()


def test_summary_is_written_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(target))
    assert _run(tmp_path, "pass", "images") == 0
    assert _run(tmp_path, "raise SystemExit(3)", "up", probe=FakeProbe(oom_kill=2)) == 3

    assert phase.main(["summary"], env_file=tmp_path / "missing", work_dir=tmp_path) == 0

    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert target.read_text(encoding="utf-8") == text
    assert "| `images` | correcta |" in text
    assert "| `up` | error 3 |" in text
    assert "| 21.47 GB | 53.69 GB | 3072 MiB |" in text
    assert "`oom_kill 2`" in text
    assert "| `scheduler` | 500 MiB | `images` | 2 |" in text


def test_summary_names_the_browser_of_the_captures(tmp_path: Path) -> None:
    (tmp_path / "captures.json").write_text('{"chrome": "146.0.1.2"}', encoding="utf-8")
    assert "Capturas tomadas con Chrome 146.0.1.2." in phase.write_summary([], tmp_path)


def test_summary_without_phases_does_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert phase.main(["summary"], env_file=tmp_path / "missing", work_dir=tmp_path) == 0
    assert "Ninguna fase llegó a empezar" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_run_does_nothing_outside_github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    env = tmp_path / "env"
    env.write_text("", encoding="utf-8")

    assert phase.main(["run", "images"], env_file=env, work_dir=tmp_path) == 2
    assert phase.read_phases(tmp_path) == []


def test_system_probe_reads_cgroups_and_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identifier = "ab" * 32
    scope = tmp_path / "cgroup" / "system.slice" / f"docker-{identifier}.scope"
    scope.mkdir(parents=True)
    (scope / "memory.stat").write_text("anon 4096\nfile 99\n", encoding="ascii")
    (scope / "memory.events").write_text("low 0\noom 1\noom_kill 3\n", encoding="ascii")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 1000 kB\nMemAvailable: 400 kB\n", encoding="ascii")
    calls: list[tuple[str, ...]] = []

    def fake_docker(*args: str) -> str:
        calls.append(args)
        return "/nexora-mongo"

    monkeypatch.setattr(phase, "_docker_output", fake_docker)
    probe = phase.SystemProbe(
        work_dir=tmp_path,
        docker_dir=tmp_path / "missing" / "docker",
        cgroup_root=tmp_path / "cgroup",
        meminfo=meminfo,
    )

    assert probe.containers() == [ContainerMemory("nexora-mongo", 4096, 3)]
    assert probe.containers()[0].name == "nexora-mongo"
    assert calls == [("inspect", "-f", "{{.Name}}", identifier)]
    assert probe.host_memory() == 600 * 1024
    assert [disk.label for disk in probe.disks()] == ["docker"]
    assert probe.disks()[0].free > 0


def test_records_are_valid_json_lines(tmp_path: Path) -> None:
    assert _run(tmp_path, "pass") == 0
    lines = (tmp_path / "phases.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["phase"] for line in lines] == ["seed"]
