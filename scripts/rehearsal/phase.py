"""Ejecuta una fase del ensayo, la mide y la detiene si se queda sin disco o sin tiempo.

Uso:
    python -m scripts.rehearsal.phase run <fase>    # lanza steps.sh <fase>
    python -m scripts.rehearsal.phase summary       # tabla de medidas en Markdown

Mientras la fase corre, toma una muestra por segundo del disco, de la memoria del
equipo y de la memoria anónima de cada contenedor. Cada fase añade una línea a
``phases.jsonl``, también si falla.

La salida original se guarda en ``logs/``. A la consola solo llega con los secretos del
``.env`` sustituidos por ``***``.

Códigos de salida: el de la fase; 75 si quedaba menos de 1 GiB libre; 124 si venció su
límite de tiempo.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Protocol

from scripts.rehearsal.environment import DEFAULT_ENV, ROOT, secret_values

# Minutos por fase. Son topes, no estimaciones.
LIMITS: dict[str, int] = {
    "images": 40,
    "up": 15,
    "seed": 15,
    "ingest_batch": 15,
    "ingest_apis": 60,
    "build_marts": 45,
    "governance": 25,
    "superset": 10,
    "checks": 5,
    "capture": 15,
    "page": 2,
}

WORK_DIR = ROOT / "data" / "tmp" / "rehearsal"
STEPS = ROOT / "scripts" / "rehearsal" / "steps.sh"
MIN_FREE_BYTES = 1024**3
EXIT_NOT_RUNNER = 2
EXIT_NO_SPACE = 75
EXIT_TIMEOUT = 124
SAMPLE_SECONDS = 1.0
GRACE_SECONDS = 20.0
MASK = "***"


@dataclass(frozen=True)
class Disk:
    """Espacio de un sistema de archivos, en bytes."""

    label: str
    used: int
    free: int


@dataclass(frozen=True)
class ContainerMemory:
    """Memoria anónima y procesos cortados por falta de memoria de un contenedor."""

    name: str
    anon: int
    oom_kill: int


class Probe(Protocol):
    """Lecturas que necesita una fase. Las pruebas usan un doble."""

    def disks(self) -> list[Disk]: ...

    def host_memory(self) -> int: ...

    def containers(self) -> list[ContainerMemory]: ...


def _docker_output(*args: str) -> str:
    try:
        result = subprocess.run(
            ["docker", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _existing(path: Path) -> Path:
    while not path.exists():
        path = path.parent
    return path


def _field(text: str, name: str) -> int:
    for line in text.splitlines():
        parts = line.replace(":", " ").split()
        if len(parts) >= 2 and parts[0] == name:
            return int(parts[1])
    return 0


class SystemProbe:
    """Lee el disco, ``/proc/meminfo`` y los cgroups v2 de los contenedores."""

    PATTERNS = ("system.slice/docker-*.scope", "docker/[0-9a-f]*")

    def __init__(
        self,
        *,
        work_dir: Path = ROOT,
        docker_dir: Path | None = None,
        cgroup_root: Path = Path("/sys/fs/cgroup"),
        meminfo: Path = Path("/proc/meminfo"),
    ) -> None:
        if docker_dir is None:
            docker_dir = Path(
                _docker_output("info", "-f", "{{.DockerRootDir}}") or "/var/lib/docker"
            )
        targets = {"docker": _existing(docker_dir), "trabajo": _existing(work_dir)}
        if targets["docker"].stat().st_dev == targets["trabajo"].stat().st_dev:
            del targets["trabajo"]
        self._targets = targets
        self._cgroup_root = cgroup_root
        self._meminfo = meminfo
        self._names: dict[str, str] = {}

    def disks(self) -> list[Disk]:
        result = []
        for label, path in self._targets.items():
            stats = os.statvfs(path)
            used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
            result.append(Disk(label, used, stats.f_bavail * stats.f_frsize))
        return result

    def host_memory(self) -> int:
        text = self._meminfo.read_text(encoding="ascii")
        return (_field(text, "MemTotal") - _field(text, "MemAvailable")) * 1024

    def _name(self, identifier: str) -> str:
        if identifier not in self._names:
            name = _docker_output("inspect", "-f", "{{.Name}}", identifier).lstrip("/")
            self._names[identifier] = name or identifier[:12]
        return self._names[identifier]

    def containers(self) -> list[ContainerMemory]:
        result = []
        for pattern in self.PATTERNS:
            for folder in self._cgroup_root.glob(pattern):
                # El contenedor puede terminar entre la búsqueda y la lectura.
                with suppress(OSError):
                    anon = _field((folder / "memory.stat").read_text(encoding="ascii"), "anon")
                    events = (folder / "memory.events").read_text(encoding="ascii")
                    identifier = folder.name.removeprefix("docker-").removesuffix(".scope")
                    result.append(
                        ContainerMemory(self._name(identifier), anon, _field(events, "oom_kill"))
                    )
        return result


class Recorder:
    """Acumula los picos de las muestras de una fase."""

    def __init__(self) -> None:
        self.disks: dict[str, dict[str, int]] = {}
        self.host_memory_peak = 0
        self.containers: dict[str, dict[str, int]] = {}

    def add(self, probe: Probe) -> list[Disk]:
        disks = probe.disks()
        for disk in disks:
            entry = self.disks.setdefault(
                disk.label,
                {"used_start": disk.used, "used_peak": disk.used, "free_min": disk.free},
            )
            entry["used_peak"] = max(entry["used_peak"], disk.used)
            entry["free_min"] = min(entry["free_min"], disk.free)
        self.host_memory_peak = max(self.host_memory_peak, probe.host_memory())
        for item in probe.containers():
            peak = self.containers.setdefault(item.name, {"anon_peak": 0, "oom_kill": 0})
            peak["anon_peak"] = max(peak["anon_peak"], item.anon)
            peak["oom_kill"] = max(peak["oom_kill"], item.oom_kill)
        return disks


def redact(text: str, values: Iterable[str]) -> str:
    """Sustituye cada secreto por ``***``, primero los más largos."""
    for value in sorted(filter(None, values), key=len, reverse=True):
        text = text.replace(value, MASK)
    return text


def _forward(source: IO[bytes], log: IO[bytes], values: Sequence[str]) -> None:
    for line in source:
        log.write(line)
        log.flush()
        sys.stdout.write(redact(line.decode("utf-8", errors="replace"), values))
        sys.stdout.flush()


def _stop(process: subprocess.Popen[bytes], grace: float) -> None:
    """Termina la fase y todos sus procesos hijos."""
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=grace)
    # Aunque el proceso principal ya haya terminado, puede quedar algún hijo.
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run_phase(
    name: str,
    command: Sequence[str],
    *,
    limit_seconds: float,
    probe: Probe,
    values: Sequence[str],
    work_dir: Path = WORK_DIR,
    interval: float = SAMPLE_SECONDS,
    grace: float = GRACE_SECONDS,
) -> int:
    """Ejecuta la fase, escribe su línea en ``phases.jsonl`` y devuelve su código."""
    logs = work_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    recorder = Recorder()
    started_at = datetime.now(UTC)
    started = time.monotonic()
    code = 1
    try:
        with (logs / f"{name}.log").open("wb") as log:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            assert process.stdout is not None
            reader = threading.Thread(target=_forward, args=(process.stdout, log, values))
            reader.start()
            forced: int | None = None
            try:
                while True:
                    disks = recorder.add(probe)
                    low = next((disk for disk in disks if disk.free < MIN_FREE_BYTES), None)
                    if low is not None:
                        forced = EXIT_NO_SPACE
                        print(
                            f"SIN ESPACIO fase={name} disco={low.label} "
                            f"libre={low.free} usado={low.used}",
                            flush=True,
                        )
                    elif time.monotonic() - started > limit_seconds:
                        forced = EXIT_TIMEOUT
                        print(f"TIEMPO AGOTADO fase={name} limite_s={limit_seconds:g}", flush=True)
                    if forced is not None:
                        break
                    try:
                        process.wait(timeout=interval)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    _stop(process, grace)
                reader.join(timeout=grace)
                recorder.add(probe)
        returned = process.returncode if process.returncode is not None else 1
        code = forced if forced is not None else returned if returned >= 0 else 128 - returned
    finally:
        record = {
            "phase": name,
            "started_at": started_at.isoformat(timespec="seconds"),
            "seconds": round(time.monotonic() - started, 1),
            "exit_code": code,
            "disks": recorder.disks,
            "host_memory_peak": recorder.host_memory_peak,
            "containers": recorder.containers,
        }
        with (work_dir / "phases.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    print(f"fase={name} rc={code} segundos={record['seconds']}", flush=True)
    return code


def read_phases(work_dir: Path = WORK_DIR) -> list[dict[str, Any]]:
    """Líneas de ``phases.jsonl``; lista vacía si ninguna fase llegó a empezar."""
    path = work_dir / "phases.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def container_peaks(phases: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Pico de cada contenedor en todo el ensayo, con la fase en la que se dio."""
    peaks: dict[str, dict[str, Any]] = {}
    for phase in phases:
        for name, item in phase["containers"].items():
            peak = peaks.setdefault(name, {"anon_peak": -1, "phase": "", "oom_kill": 0})
            if item["anon_peak"] > peak["anon_peak"]:
                peak.update(anon_peak=item["anon_peak"], phase=phase["phase"])
            peak["oom_kill"] = max(peak["oom_kill"], item["oom_kill"])
    return dict(sorted(peaks.items()))


def _gb(value: int) -> str:
    return f"{value / 1e9:.2f} GB"


def _mib(value: int) -> str:
    return f"{value / 1024**2:.0f} MiB"


def _result(code: int) -> str:
    known = {0: "correcta", EXIT_NO_SPACE: "sin espacio", EXIT_TIMEOUT: "tiempo agotado"}
    return known.get(code, f"error {code}")


def render_summary(phases: Sequence[Mapping[str, Any]]) -> str:
    """Resumen en Markdown: una fila por fase y otra por contenedor."""
    if not phases:
        return "## Medidas del ensayo\n\nNinguna fase llegó a empezar.\n"
    lines = [
        "## Medidas del ensayo",
        "",
        "| Fase | Resultado | Duración | Disco | Pico usado | Mínimo libre | Memoria del equipo |",
        "|---|---|---|---|---|---|---|",
    ]
    for phase in phases:
        for label, disk in phase["disks"].items():
            lines.append(
                f"| `{phase['phase']}` | {_result(phase['exit_code'])} | {phase['seconds']:g} s "
                f"| {label} | {_gb(disk['used_peak'])} | {_gb(disk['free_min'])} "
                f"| {_mib(phase['host_memory_peak'])} |"
            )
    lines.append("")
    for label, first in phases[0]["disks"].items():
        peak = max(phase["disks"][label]["used_peak"] for phase in phases)
        lines.append(
            f"- Aumento máximo del disco «{label}» desde el inicio: "
            f"{_gb(peak - first['used_start'])}."
        )
    peaks = container_peaks(phases)
    total = sum(peak["oom_kill"] for peak in peaks.values())
    lines += [
        f"- Procesos cortados por falta de memoria: `oom_kill {total}`.",
        "- Una muestra por segundo. La memoria de cada contenedor es la anónima (`anon`).",
        "",
        "| Contenedor | Pico de memoria | Fase | `oom_kill` |",
        "|---|---|---|---|",
    ]
    for name, peak in peaks.items():
        lines.append(
            f"| `{name}` | {_mib(peak['anon_peak'])} | `{peak['phase']}` | {peak['oom_kill']} |"
        )
    return "\n".join(lines) + "\n"


def write_summary(values: Sequence[str], work_dir: Path = WORK_DIR) -> str:
    """Escribe ``summary.md`` y lo añade al resumen del run si GitHub indica dónde."""
    text = render_summary(read_phases(work_dir))
    captures = work_dir / "captures.json"
    if captures.is_file():
        version = json.loads(captures.read_text(encoding="utf-8"))["chrome"]
        text += f"\nCapturas tomadas con Chrome {version}.\n"
    text = redact(text, values)
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "summary.md").write_text(text, encoding="utf-8")
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text)
    return text


def main(
    argv: Sequence[str] | None = None,
    *,
    probe: Probe | None = None,
    env_file: Path = DEFAULT_ENV,
    work_dir: Path = WORK_DIR,
) -> int:
    parser = argparse.ArgumentParser(description="Ejecuta y mide las fases del ensayo")
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run", help="ejecuta una fase")
    run.add_argument("phase", choices=tuple(LIMITS))
    commands.add_parser("summary", help="escribe el resumen de las medidas")
    args = parser.parse_args(argv)

    if args.action == "summary":
        values = list(secret_values(env_file).values()) if env_file.is_file() else []
        print(write_summary(values, work_dir))
        return 0

    if os.environ.get("GITHUB_ACTIONS") != "true":
        print("phase: solo se ejecuta en GitHub Actions", file=sys.stderr)
        return EXIT_NOT_RUNNER
    if not env_file.is_file():
        print(f"phase: falta {env_file.name}; créalo con environment", file=sys.stderr)
        return 1
    return run_phase(
        args.phase,
        ["bash", str(STEPS), args.phase],
        limit_seconds=LIMITS[args.phase] * 60,
        probe=probe if probe is not None else SystemProbe(),
        values=list(secret_values(env_file).values()),
        work_dir=work_dir,
    )


if __name__ == "__main__":
    raise SystemExit(main())
