#!/usr/bin/env python3
"""Protocolo reproducible de benchmark sobre PostgreSQL, sin dependencias externas.

Los volúmenes del perfil son entradas del generador, no resultados medidos.
El modo ``--check`` usa EXPLAIN (BUFFERS), sin ANALYZE ni tiempos publicados.
El modo completo usa EXPLAIN (ANALYZE, BUFFERS), calentamiento, corridas, mediana y p95.
"""

from __future__ import annotations

import argparse
import math
import re
import shlex
import statistics
import subprocess
import sys
from datetime import date
from pathlib import Path

PROFILES: dict[str, dict[str, int]] = {
    "local": {"shipments": 200_000, "events": 2_000_000},
    "benchmark": {"shipments": 2_000_000, "events": 20_000_000},
}
DEFAULT_RUNS = 5
DEFAULT_WARMUP = 1
DEFAULT_PSQL = "docker exec -i nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 -At"
CHECK_EXPLAIN = "EXPLAIN (BUFFERS)"
FULL_EXPLAIN = "EXPLAIN (ANALYZE, BUFFERS)"
EXEC_TIME_RE = re.compile(r"Execution Time:\s*([0-9]+(?:\.[0-9]+)?)\s*ms")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", choices=sorted(PROFILES), default="local", help="perfil de volúmenes"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="comprobación con EXPLAIN (BUFFERS), sin ANALYZE ni tiempos",
    )
    parser.add_argument(
        "--runs", type=int, default=DEFAULT_RUNS, help="corridas medidas en el modo completo"
    )
    parser.add_argument(
        "--warmup", type=int, default=DEFAULT_WARMUP, help="corridas de calentamiento"
    )
    parser.add_argument("--shipments", type=int, default=None, help="sobrescribe los envíos")
    parser.add_argument("--events", type=int, default=None, help="sobrescribe los eventos")
    parser.add_argument(
        "--queries", type=Path, default=Path("benchmarks/queries"), help="directorio de consultas"
    )
    parser.add_argument(
        "--plans", type=Path, default=Path("benchmarks/plans"), help="directorio de planes"
    )
    parser.add_argument(
        "--results", type=Path, default=Path("benchmarks/results"), help="directorio de resultados"
    )
    parser.add_argument("--psql", default=DEFAULT_PSQL, help="comando psql, sin shell")
    return parser


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.runs < 1:
        parser.error("--runs debe ser al menos 1")
    if args.warmup < 0:
        parser.error("--warmup no puede ser negativo")
    for key in ("shipments", "events"):
        value = getattr(args, key)
        if value is not None and value <= 0:
            parser.error(f"--{key} debe ser positivo")


def volumes_for(args: argparse.Namespace) -> dict[str, int]:
    profile = PROFILES[args.profile]
    return {
        "shipments": args.shipments if args.shipments is not None else profile["shipments"],
        "events": args.events if args.events is not None else profile["events"],
    }


def read_queries(directory: Path) -> list[tuple[str, str]]:
    if not directory.is_dir():
        raise RuntimeError(f"no existe el directorio de consultas: {directory}")
    files = sorted(directory.glob("*.sql"))
    if not files:
        raise RuntimeError(f"no hay consultas .sql en {directory}")
    queries: list[tuple[str, str]] = []
    for path in files:
        sql = path.read_text(encoding="utf-8").strip().rstrip(";").strip()
        if not sql:
            raise RuntimeError(f"consulta vacía: {path}")
        queries.append((path.stem, sql))
    return queries


def explain_sql(sql: str, analyze: bool) -> str:
    clause = FULL_EXPLAIN if analyze else CHECK_EXPLAIN
    return f"{clause}\n{sql};"


def run_sql(psql: list[str], sql: str) -> str:
    result = subprocess.run([*psql, "-c", sql], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"psql terminó con {result.returncode}: {result.stderr.strip()}")
    return result.stdout.strip()


def check_stat_statements(psql: list[str]) -> None:
    installed = run_sql(
        psql, "select count(*) from pg_extension where extname = 'pg_stat_statements'"
    )
    if installed != "1":
        raise RuntimeError("pg_stat_statements no está habilitado en la base")
    rows = run_sql(psql, "select count(*) from pg_stat_statements")
    print(f"pg_stat_statements disponible: {rows} filas")


def stat_snapshot(psql: list[str]) -> str:
    return run_sql(
        psql,
        "select queryid, calls, mean_exec_time from pg_stat_statements "
        "order by calls desc limit 10",
    )


def write_plan(
    directory: Path, stamp: str, profile: str, query: str, output: str, suffix: str = ""
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stamp}_{profile}_{query}{suffix}.txt"
    path.write_text(output + "\n", encoding="utf-8")
    return path


def percentile95(samples: list[float]) -> float:
    ordered = sorted(samples)
    rank = max(math.ceil(0.95 * len(ordered)), 1)
    return ordered[rank - 1]


def run_check(
    args: argparse.Namespace, psql: list[str], queries: list[tuple[str, str]], stamp: str
) -> None:
    check_stat_statements(psql)
    for name, sql in queries:
        output = run_sql(psql, explain_sql(sql, analyze=False))
        plan = write_plan(args.plans, stamp, args.profile, name, output)
        print(f"{name}: plan guardado en {plan.as_posix()}")
    print("EXPLAIN (BUFFERS) sin ANALYZE: sin tiempos publicados")


def run_full(
    args: argparse.Namespace, psql: list[str], queries: list[tuple[str, str]], stamp: str
) -> None:
    before = stat_snapshot(psql)
    results: list[dict[str, object]] = []
    for name, sql in queries:
        for _ in range(args.warmup):
            run_sql(psql, explain_sql(sql, analyze=True))
        samples: list[float] = []
        plan = args.plans / f"{stamp}_{args.profile}_{name}_run01.txt"
        for index in range(1, args.runs + 1):
            output = run_sql(psql, explain_sql(sql, analyze=True))
            match = EXEC_TIME_RE.search(output)
            if match is None:
                raise RuntimeError(f"{name}: sin Execution Time en EXPLAIN (ANALYZE, BUFFERS)")
            samples.append(float(match.group(1)))
            plan = write_plan(
                args.plans, stamp, args.profile, name, output, suffix=f"_run{index:02d}"
            )
        results.append(
            {
                "query": name,
                "median": statistics.median(samples),
                "p95": percentile95(samples),
                "plan": plan.as_posix(),
            }
        )
    after = stat_snapshot(psql)
    write_results(args, results, before, after, stamp)


def write_results(
    args: argparse.Namespace,
    results: list[dict[str, object]],
    before: str,
    after: str,
    stamp: str,
) -> None:
    volumes = volumes_for(args)
    lines = [
        f"# Resultados del benchmark {args.profile} — {stamp}",
        "",
        "Volúmenes de entrada (parámetros, no resultados): "
        f"{volumes['shipments']} envíos y {volumes['events']} eventos.",
        "",
        "Duraciones leídas de `Execution Time` de EXPLAIN (ANALYZE, BUFFERS); "
        "la mediana y el p95 se calculan sobre las corridas guardadas.",
        "",
        "| Métrica | Valor | Fecha | Artefacto |",
        "|---|---|---|---|",
    ]
    for item in results:
        query = str(item["query"])
        plan = str(item["plan"])
        lines.append(
            f"| mediana de {query} (ms) | {float(item['median']):.3f} | {stamp} | {plan} |"
        )
        lines.append(f"| p95 de {query} (ms) | {float(item['p95']):.3f} | {stamp} | {plan} |")
    lines += [
        "",
        "## pg_stat_statements",
        "",
        "Antes de las corridas:",
        "```text",
        before,
        "```",
        "",
        "Después de las corridas:",
        "```text",
        after,
        "```",
        "",
    ]
    args.results.mkdir(parents=True, exist_ok=True)
    path = args.results / f"{stamp}_{args.profile}_benchmark.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"resultados guardados en {path.as_posix()}")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    validate_args(parser, args)
    try:
        psql = shlex.split(args.psql)
        if not psql:
            raise RuntimeError("el comando psql está vacío")
        queries = read_queries(args.queries)
        stamp = date.today().isoformat()
        volumes = volumes_for(args)
        print(
            f"Perfil {args.profile}: {volumes['shipments']} envíos, "
            f"{volumes['events']} eventos (entradas, no resultados)"
        )
        if args.check:
            run_check(args, psql, queries, stamp)
        else:
            run_full(args, psql, queries, stamp)
        print(f"consultas procesadas: {len(queries)}")
    except (OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
