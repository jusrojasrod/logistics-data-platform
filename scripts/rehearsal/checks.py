"""Lanza los DAGs del ensayo por el scheduler y comprueba los resultados.

Uso, solo en GitHub Actions:
    python -m scripts.rehearsal.checks run-dag <dag_id>
    python -m scripts.rehearsal.checks verify

``run-dag`` espera a que Airflow registre los DAGs del ensayo, despausa el indicado, lo
lanza a mano y espera a que termine. No tiene límite propio: lo pone la fase.

``verify`` comprueba las ejecuciones, dbt, los conteos, la calidad y los contenedores. También
que ``marts.mart_data_quality`` muestre lo guardado en ``meta`` y que BI solo lea la vista, y que
se cumplan las condiciones de los titulares de la página, con un rol que solo lee.
Solo escribe ``results.json`` si todo está bien. Los valores se copian tal como están
en la base, con su fecha; uno nulo figura como «sin dato».
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from scripts.rehearsal import story
from scripts.rehearsal.environment import ROOT
from scripts.rehearsal.phase import WORK_DIR, container_peaks, read_phases

DAGS: tuple[str, ...] = (
    "dag_ingest_batch",
    "dag_ingest_apis",
    "dag_build_marts",
    "dag_governance_quality",
)
QUALITY_DAG = "dag_governance_quality"
TABLES: tuple[str, ...] = (
    "core.fact_shipments",
    "core.fact_shipment_events",
    "core.fact_trips",
    "core.fact_invoices",
    "core.fact_shipment_costs",
    "marts.mart_operations",
    "marts.mart_commercial",
    "marts.mart_governance",
)
INIT_CONTAINER = "nexora-airflow-init"
CONTAINERS: tuple[str, ...] = (
    "nexora-postgres",
    "nexora-mongo",
    "nexora-redis",
    "nexora-mock-api",
    INIT_CONTAINER,
    "nexora-airflow-api",
    "nexora-airflow-scheduler",
    "nexora-airflow-dag-processor",
    "nexora-airflow-triggerer",
    "nexora-superset",
    "nexora-superset-worker",
    "nexora-superset-beat",
)
AIRFLOW_CLI_CONTAINER = "nexora-airflow-api"
RUN_RESULTS = ROOT / "dbt" / "target" / "run_results.json"
DBT_FAILURES = frozenset({"error", "fail", "skipped", "runtime error", "partial success"})
SCORECARD = "scorecard"
NO_DATA = "sin dato"
QUALITY_VIEW = "marts.mart_data_quality"
POLL_SECONDS = 10
CALLBACK_SECONDS = 120
LOG_LINES = 60

Row = dict[str, Any]
Query = Callable[[str, str], list[Row]]


class CheckError(RuntimeError):
    """El ensayo no ha dado el resultado esperado."""


# --- Docker ---------------------------------------------------------------------------


def docker(*args: str) -> str:
    """Salida de ``docker``; su error se muestra solo si el comando falla."""
    result = subprocess.run(
        ["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        detail = (result.stderr.strip() or result.stdout.strip())[-2000:]
        raise CheckError(f"docker {' '.join(args[:3])} terminó con {result.returncode}: {detail}")
    return result.stdout


def query(
    database: str, statement: str, *, user: str = "nexora", read_only: bool = False
) -> list[Row]:
    """Filas de una consulta, como diccionarios. ``read_only`` impide escribir en esa sesión."""
    options = ("-e", "PGOPTIONS=-c default_transaction_read_only=on") if read_only else ()
    wrapped = f"select coalesce(json_agg(row_to_json(q)), '[]') from ({statement}) q"
    return json.loads(
        docker(
            "exec",
            *options,
            "nexora-postgres",
            "psql",
            "-U",
            user,
            "-d",
            database,
            "-v",
            "ON_ERROR_STOP=1",
            "-qAt",
            "-c",
            wrapped,
        )
    )


def story_query(database: str, statement: str) -> list[Row]:
    """Consulta de la historia: con el rol de calidad, que lee ``core`` y ``marts``."""
    return query(database, statement, user="dq_runner", read_only=True)


def airflow(*args: str) -> str:
    """CLI de Airflow desde la API, para no gastar memoria del scheduler."""
    return docker("exec", AIRFLOW_CLI_CONTAINER, "airflow", *args)


# --- Lanzar un DAG --------------------------------------------------------------------


def rehearsal_run_id() -> str:
    """Identificador común de las ejecuciones de este ensayo."""
    parts = [os.environ.get(name, "") for name in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")]
    if not all(re.fullmatch(r"[0-9]+", part) for part in parts):
        raise CheckError("faltan GITHUB_RUN_ID o GITHUB_RUN_ATTEMPT")
    return f"rehearsal_{parts[0]}_{parts[1]}"


def wait_for_dags(run_query: Query = query, sleep: Callable[[float], None] = time.sleep) -> None:
    """Espera a que Airflow registre los cuatro DAGs, sin errores de importación."""
    names = ", ".join(f"'{dag}'" for dag in DAGS)
    while True:
        rows = run_query("airflow", f"select dag_id from dag where dag_id in ({names})")
        if {row["dag_id"] for row in rows} == set(DAGS):
            break
        errors = run_query("airflow", "select filename, stacktrace from import_error")
        if errors:
            raise CheckError(_import_errors(errors))
        print(f"DAGs registrados: {len(rows)} de {len(DAGS)}", flush=True)
        sleep(POLL_SECONDS)
    errors = run_query("airflow", "select filename, stacktrace from import_error")
    if errors:
        raise CheckError(_import_errors(errors))


def _import_errors(rows: Iterable[Row]) -> str:
    return "errores de importación:\n" + "\n".join(
        f"{row['filename']}\n{row['stacktrace']}" for row in rows
    )


def print_failed_logs(dag_id: str, run_id: str, run_query: Query = query) -> None:
    """Muestra el final del registro de cada tarea fallida."""
    tasks = run_query(
        "airflow",
        "select task_id, try_number, state from task_instance "
        f"where dag_id = '{dag_id}' and run_id = '{run_id}' "
        "and state in ('failed', 'upstream_failed') order by task_id",
    )
    for task in tasks:
        print(f"--- {dag_id}.{task['task_id']}: {task['state']}")
        if task["state"] != "failed":
            continue
        path = (
            f"/opt/airflow/logs/dag_id={dag_id}/run_id={run_id}/task_id={task['task_id']}/"
            f"attempt={task['try_number']}.log"
        )
        try:
            print(docker("exec", "nexora-airflow-scheduler", "tail", "-n", str(LOG_LINES), path))
        except CheckError as error:
            print(f"sin registro: {error}")


def run_dag(
    dag_id: str,
    run_id: str,
    run_query: Query = query,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Lanza un DAG a mano y espera a que termine en ``success``."""
    wait_for_dags(run_query, sleep)
    airflow("dags", "unpause", dag_id)
    airflow("dags", "trigger", dag_id, "-r", run_id)
    print(f"{dag_id}: lanzado con {run_id}", flush=True)
    previous = ""
    while True:
        rows = run_query(
            "airflow",
            f"select state from dag_run where dag_id = '{dag_id}' and run_id = '{run_id}'",
        )
        state = rows[0]["state"] if rows else "sin registrar"
        if state != previous:
            print(f"{dag_id}: {state}", flush=True)
            previous = state
        if state == "success":
            return
        if state == "failed":
            print_failed_logs(dag_id, run_id, run_query)
            raise CheckError(f"{dag_id} terminó en failed")
        sleep(POLL_SECONDS)


# --- Comprobaciones -------------------------------------------------------------------


def dag_problems(
    dag_runs: Sequence[Row], pipeline_runs: Sequence[Row], run_id: str, dags: Sequence[str] = DAGS
) -> list[str]:
    """Los DAGs terminan bien en los dos registros y no hay ejecuciones por horario."""
    problems = [
        f"{row['dag_id']}: ejecución {row['run_type']} ({row['run_id']}); solo se espera manual"
        for row in dag_runs
        if row["run_type"] != "manual"
    ]
    for label, rows in (("dag_run", dag_runs), ("meta.pipeline_runs", pipeline_runs)):
        states = {row["dag_id"]: row["state"] for row in rows if row["run_id"] == run_id}
        for dag in dags:
            state = states.get(dag, "sin fila")
            if state != "success":
                problems.append(f"{dag}: {state} en {label}")
    return problems


def dbt_summary(data: Mapping[str, Any]) -> tuple[Row, list[str]]:
    """Recuento de ``run_results.json`` y sus problemas."""
    results = data.get("results") or []
    counts = Counter(str(item["status"]) for item in results)
    failed = [
        f"dbt: {item['unique_id']} en {item['status']}"
        for item in results
        if item["status"] in DBT_FAILURES
    ]
    summary = {
        "generated_at": data["metadata"]["generated_at"],
        "dbt_version": data["metadata"]["dbt_version"],
        "seconds": round(float(data["elapsed_time"]), 1),
        "total": len(results),
        "statuses": dict(sorted(counts.items())),
        "warnings": [
            {"name": str(item["unique_id"]).split(".")[2], "failures": item.get("failures")}
            for item in results
            if item["status"] == "warn"
        ],
    }
    return summary, failed if results else ["dbt: run_results.json no tiene resultados"]


def count_problems(counts: Mapping[str, int]) -> list[str]:
    """Toda tabla comprobada tiene filas."""
    return [f"{table}: {rows} filas" for table, rows in counts.items() if rows <= 0]


def quality_summary(rows: Sequence[Row], expected_rules: int) -> tuple[Row, list[str]]:
    """Reglas y DQ Score con su fecha y sus filas evaluadas. Un valor nulo no es un fallo."""
    items = [{**row, "value": NO_DATA if row["value"] is None else row["value"]} for row in rows]
    scores = [item for item in items if item["rule_id"] == SCORECARD]
    rules = [item for item in items if item["rule_id"] != SCORECARD]
    problems = []
    if len(scores) != 1:
        problems.append(f"meta.dq_results: {len(scores)} filas de DQ Score; se espera 1")
    found = len({rule["rule_id"] for rule in rules})
    if expected_rules <= 0 or found != expected_rules:
        problems.append(f"meta.dq_results: {found} reglas; se esperan {expected_rules}")
    score = (
        {key: scores[0][key] for key in ("value", "measured_on", "rows_evaluated")}
        if scores
        else None
    )
    return {"score": score, "rules": rules}, problems


def expected_result(row: Row) -> str | None:
    """Resultado que debe mostrar la vista, deducido de ``meta``. El DQ Score no tiene."""
    if row["rule_id"] == SCORECARD:
        return None
    if row["alerted"]:
        return "No cumple"
    return "Sin dato" if row["value"] is None else "Cumple"


def quality_view_problems(stored: Sequence[Row], shown: Sequence[Row], run_id: str) -> list[str]:
    """La última medición de la vista es la de este ensayo y coincide con ``meta``."""
    runs = {row["run_id"] for row in shown}
    if runs != {run_id}:
        found = ", ".join(sorted(runs)) or "ninguna"
        return [f"{QUALITY_VIEW}: la última medición es {found}; se espera {run_id}"]

    def key(row: Row) -> tuple[str, str]:
        return row["rule_id"], row["dataset_name"]

    problems = [
        f"{QUALITY_VIEW}: {' en '.join(item)} aparece {times} veces"
        for item, times in Counter(map(key, shown)).items()
        if times > 1
    ]
    expected = {key(row): {**row, "result": expected_result(row)} for row in stored}
    visible = {key(row): row for row in shown}
    for item in sorted(expected.keys() | visible.keys()):
        name = " en ".join(item)
        if item not in visible:
            problems.append(f"{QUALITY_VIEW}: falta {name}")
        elif item not in expected:
            problems.append(f"{QUALITY_VIEW}: sobra {name}")
        else:
            problems += [
                f"{QUALITY_VIEW}: {name}, {field} {visible[item][field]}; "
                f"se espera {expected[item][field]}"
                for field in ("value", "measured_on", "rows_evaluated", "result")
                if visible[item][field] != expected[item][field]
            ]
    return problems


def grant_problems(grants: Row) -> list[str]:
    """BI lee la vista, pero no las reglas de ``meta``."""
    problems = []
    if not grants["reads_view"]:
        problems.append(f"bi_reader no puede leer {QUALITY_VIEW}")
    if grants["reads_rules"]:
        problems.append("bi_reader puede leer meta.dq_rules")
    return problems


def container_problems(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """Contenedores en marcha, sanos, sin reinicios y sin cortes por memoria."""
    problems = []
    missing = set(CONTAINERS) - {item["Name"].lstrip("/") for item in items}
    problems += [f"{name}: no existe" for name in sorted(missing)]
    for item in items:
        name, state = item["Name"].lstrip("/"), item["State"]
        expected = ("exited", 0) if name == INIT_CONTAINER else ("running", 0)
        if (state["Status"], state["ExitCode"]) != expected:
            problems.append(f"{name}: {state['Status']} con código {state['ExitCode']}")
        health = (state.get("Health") or {}).get("Status")
        if health not in (None, "healthy"):
            problems.append(f"{name}: {health}")
        if state["OOMKilled"]:
            problems.append(f"{name}: detenido por falta de memoria")
        if item["RestartCount"]:
            problems.append(f"{name}: {item['RestartCount']} reinicios")
    return problems


def memory_problems(phases: Sequence[Mapping[str, Any]]) -> list[str]:
    """Ninguna fase medida registró procesos cortados por falta de memoria."""
    if not phases:
        return ["no hay medidas de las fases"]
    return [
        f"{name}: oom_kill {peak['oom_kill']}"
        for name, peak in container_peaks(phases).items()
        if peak["oom_kill"]
    ]


# --- Lecturas -------------------------------------------------------------------------


def fetch_dag_runs(run_query: Query = query) -> list[Row]:
    return run_query(
        "airflow",
        "select dag_id, run_id, run_type, state, start_date, end_date, "
        "round(extract(epoch from end_date - start_date)::numeric, 1) as seconds "
        "from dag_run order by start_date",
    )


def fetch_pipeline_runs(
    run_id: str, run_query: Query = query, sleep: Callable[[float], None] = time.sleep
) -> list[Row]:
    """Filas de los callbacks, que se escriben poco después de terminar cada DAG."""
    rows: list[Row] = []
    for _ in range(CALLBACK_SECONDS // POLL_SECONDS):
        rows = run_query(
            "nexora",
            f"select dag_id, run_id, state from meta.pipeline_runs where run_id = '{run_id}'",
        )
        if {row["dag_id"] for row in rows} >= set(DAGS):
            break
        sleep(POLL_SECONDS)
    return rows


def fetch_quality(run_id: str, run_query: Query = query) -> tuple[list[Row], int]:
    """Medición guardada en ``meta``. Las alertas de un intento anterior tienen otra hora."""
    rows = run_query(
        "nexora",
        "select r.rule_id, q.rule_name, r.dataset_name, r.value::text as value, "
        "r.rows_evaluated, r.measured_on, q.threshold, exists (select 1 from meta.dq_alerts a "
        "where a.run_id = r.run_id and a.rule_id = r.rule_id "
        "and a.dataset_name = r.dataset_name and a.created_at = r.created_at) as alerted "
        "from meta.dq_results r left join meta.dq_rules q on q.rule_id = r.rule_id "
        f"where r.run_id = '{run_id}' order by r.rule_id",
    )
    expected = run_query("nexora", "select count(*) as total from meta.dq_rules")
    return rows, int(expected[0]["total"])


def fetch_quality_view(run_query: Query = query) -> list[Row]:
    """Lo que ve BI: la última medición, según la vista."""
    return run_query(
        "nexora",
        "select run_id, rule_id, dataset_name, value::text as value, rows_evaluated, "
        f"measured_on, result from {QUALITY_VIEW} where is_latest_measurement order by rule_id",
    )


def fetch_grants(run_query: Query = query) -> Row:
    return run_query(
        "nexora",
        f"select has_table_privilege('bi_reader', '{QUALITY_VIEW}', 'select') as reads_view, "
        "has_table_privilege('bi_reader', 'meta.dq_rules', 'select') as reads_rules",
    )[0]


def fetch_containers() -> list[Row]:
    """Estado de los contenedores, sin su configuración, que lleva contraseñas."""
    names = docker("ps", "-a", "--format", "{{.Names}}").split()
    if not names:
        return []
    fields = ", ".join(f'"{key}": {{{{json .{key}}}}}' for key in ("Name", "RestartCount", "State"))
    output = docker("inspect", "-f", f"{{{fields}}}", *names)
    return [json.loads(line) for line in output.splitlines() if line]


def story_lines(block: Mapping[str, Any]) -> list[str]:
    """Los dos KPI de la historia con su valor exacto, para copiarlos del registro."""

    def plain(value: Fraction) -> str:
        return story.figure(value, 2).replace("\u00a0", "").replace(",", ".")

    facts, period = story.facts(block), block["period"]
    first, last = block["messages"]["M4"]["period"]
    return [
        f"story: OP-01 OTIF {plain(100 * facts.otif)} % "
        f"({period['otif']} de {period['closed']} envíos cerrados)",
        f"story: FI-07 costo por envío {plain(facts.cost_per_shipment)} COP "
        f"({facts.cost_shipments} envíos, {first} a {last})",
    ]


def verify(
    run_id: str,
    *,
    run_query: Query = query,
    run_story: Query = story_query,
    sleep: Callable[[float], None] = time.sleep,
    run_results: Path = RUN_RESULTS,
    work_dir: Path = WORK_DIR,
) -> list[str]:
    """Comprueba todo, escribe ``results.json`` si está bien y devuelve los problemas."""
    target = work_dir / "results.json"
    target.unlink(missing_ok=True)

    dag_runs = fetch_dag_runs(run_query)
    problems = dag_problems(dag_runs, fetch_pipeline_runs(run_id, run_query, sleep), run_id)

    dbt: Row = {}
    if run_results.is_file():
        dbt, failed = dbt_summary(json.loads(run_results.read_text(encoding="utf-8")))
        problems += failed
    else:
        problems.append("dbt: falta run_results.json")

    counts = {
        table: int(run_query("nexora", f"select count(*) as total from {table}")[0]["total"])
        for table in TABLES
    }
    problems += count_problems(counts)

    stored, expected_rules = fetch_quality(run_id, run_query)
    quality, failed = quality_summary(stored, expected_rules)
    problems += failed
    problems += quality_view_problems(stored, fetch_quality_view(run_query), run_id)
    problems += grant_problems(fetch_grants(run_query))

    told, failed = story.build(story.fetch(run_story))
    problems += failed

    problems += container_problems(fetch_containers())
    problems += memory_problems(read_phases(work_dir))

    if problems:
        return problems
    results = {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": os.environ.get("GITHUB_SHA", ""),
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "dags": [row for row in dag_runs if row["run_id"] == run_id],
        "dbt": dbt,
        "counts": counts,
        "quality": quality,
        "story": told,
    }
    work_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"dbt: {dbt['total']} resultados, {dbt['statuses']}")
    for table, rows in counts.items():
        print(f"{table}: {rows} filas")
    score = quality["score"]
    print(
        f"DQ Score: {score['value']} ({score['rows_evaluated']} filas evaluadas, "
        f"{score['measured_on']})"
    )
    for line in story_lines(told):
        print(line)
    return []


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lanza y comprueba el ensayo")
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run-dag", help="lanza un DAG y espera a que termine")
    run.add_argument("dag_id", choices=DAGS)
    commands.add_parser("verify", help="comprueba los resultados y escribe results.json")
    args = parser.parse_args(argv)

    # Usa los nombres de contenedor del entorno local, así que fuera de GitHub no hace nada.
    if os.environ.get("GITHUB_ACTIONS") != "true":
        print("checks: solo se ejecuta en GitHub Actions", file=sys.stderr)
        return 2
    try:
        run_id = rehearsal_run_id()
        if args.action == "run-dag":
            run_dag(args.dag_id, run_id)
            return 0
        problems = verify(run_id)
    except CheckError as error:
        print(f"checks: {error}", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"checks: {problem}", file=sys.stderr)
    print(f"checks: {len(problems)} problemas")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
