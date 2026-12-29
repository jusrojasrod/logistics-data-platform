"""Pruebas de las comprobaciones del ensayo, sin Docker ni base de datos."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.rehearsal import checks, story
from scripts.rehearsal.checks import CheckError

RUN = "rehearsal_7_1"
STORY_ROWS = Path(__file__).resolve().parents[1] / "fixtures" / "story_rows.json"
Handler = Callable[[str, str], list[dict[str, Any]]]


def _dag_runs(**states: str) -> list[dict[str, Any]]:
    return [
        {
            "dag_id": dag,
            "run_id": RUN,
            "run_type": "manual",
            "state": states.get(dag, "success"),
            "seconds": 1.0,
        }
        for dag in checks.DAGS
    ]


def _dbt(*statuses: str) -> dict[str, Any]:
    return {
        "metadata": {"generated_at": "2026-12-28T00:00:00Z", "dbt_version": "1.12.8"},
        "elapsed_time": 12.34,
        "results": [
            {"unique_id": f"model.nexora.m{number}", "status": status, "failures": 4}
            for number, status in enumerate(statuses)
        ],
    }


def _quality(score: str | None = "97.5") -> list[dict[str, Any]]:
    return [
        {
            "rule_id": rule,
            "dataset_name": "core.fact_shipments",
            "value": value,
            "rows_evaluated": 10,
            "measured_on": "2026-12-28",
            "alerted": False,
        }
        for rule, value in (("DQ-001", "100"), ("DQ-006c", None), ("scorecard", score))
    ]


def _view(rule: str = "", **changes: Any) -> list[dict[str, Any]]:
    """La vista que corresponde a ``_quality``, con los cambios de una regla."""
    results = {"DQ-001": "Cumple", "DQ-006c": "Sin dato", "scorecard": None}
    rows = [
        {key: value for key, value in row.items() if key != "alerted"}
        | {"run_id": RUN, "result": results[row["rule_id"]]}
        for row in _quality()
    ]
    return [row | changes if row["rule_id"] == rule else row for row in rows]


def _container(name: str, **changes: Any) -> dict[str, Any]:
    init = name == checks.INIT_CONTAINER
    state = {"Status": "exited" if init else "running", "ExitCode": 0, "OOMKilled": False}
    restarts = changes.pop("RestartCount", 0)
    return {"Name": f"/{name}", "RestartCount": restarts, "State": {**state, **changes}}


def test_dags_pass_only_when_both_records_are_successful() -> None:
    assert checks.dag_problems(_dag_runs(), _dag_runs(), RUN) == []

    failed = _dag_runs(dag_build_marts="failed")
    assert checks.dag_problems(failed, failed, RUN) == [
        "dag_build_marts: failed en dag_run",
        "dag_build_marts: failed en meta.pipeline_runs",
    ]
    assert checks.dag_problems(_dag_runs(), _dag_runs()[1:], RUN) == [
        "dag_ingest_batch: sin fila en meta.pipeline_runs"
    ]


def test_scheduled_run_is_a_problem() -> None:
    extra = {
        "dag_id": "dag_ingest_apis",
        "run_id": "scheduled__x",
        "run_type": "scheduled",
        "state": "success",
    }
    problems = checks.dag_problems([*_dag_runs(), extra], _dag_runs(), RUN)
    assert len(problems) == 1
    assert "ejecución scheduled" in problems[0]


@pytest.mark.parametrize("status", ["error", "fail", "skipped"])
def test_dbt_failures_are_problems(status: str) -> None:
    summary, problems = checks.dbt_summary(_dbt("success", "warn", status))
    assert summary["statuses"][status] == 1
    assert problems == [f"dbt: model.nexora.m2 en {status}"]


def test_dbt_warnings_pass_and_empty_results_do_not() -> None:
    summary, problems = checks.dbt_summary(_dbt("success", "pass", "warn"))
    assert problems == []
    assert (summary["total"], summary["seconds"]) == (3, 12.3)
    assert summary["warnings"] == [{"name": "m2", "failures": 4}]
    assert checks.dbt_summary(_dbt())[1] == ["dbt: run_results.json no tiene resultados"]


def test_empty_table_is_a_problem() -> None:
    counts = {"core.fact_shipments": 5, "marts.mart_operations": 0}
    assert checks.count_problems(counts) == ["marts.mart_operations: 0 filas"]


def test_null_dq_score_is_reported_as_no_data() -> None:
    summary, problems = checks.quality_summary(_quality(score=None), 2)
    assert problems == []
    assert summary["score"] == {
        "value": "sin dato",
        "measured_on": "2026-12-28",
        "rows_evaluated": 10,
    }
    assert [rule["value"] for rule in summary["rules"]] == ["100", "sin dato"]


def test_quality_needs_the_score_and_every_rule() -> None:
    assert checks.quality_summary(_quality()[:2], 2)[1] == [
        "meta.dq_results: 0 filas de DQ Score; se espera 1"
    ]
    assert checks.quality_summary(_quality(), 17)[1] == ["meta.dq_results: 2 reglas; se esperan 17"]


def test_containers_must_be_running_healthy_and_never_restarted() -> None:
    items = [_container(name) for name in checks.CONTAINERS]
    assert checks.container_problems(items) == []

    items[0] = _container("nexora-postgres", OOMKilled=True, Health={"Status": "unhealthy"})
    items[1] = _container("nexora-mongo", RestartCount=2)
    assert checks.container_problems(items[:-1]) == [
        "nexora-superset-beat: no existe",
        "nexora-postgres: unhealthy",
        "nexora-postgres: detenido por falta de memoria",
        "nexora-mongo: 2 reinicios",
    ]


def test_oom_kill_in_any_phase_is_a_problem() -> None:
    phases = [{"phase": "up", "containers": {"nexora-mongo": {"anon_peak": 1, "oom_kill": 1}}}]
    assert checks.memory_problems(phases) == ["nexora-mongo: oom_kill 1"]
    assert checks.memory_problems([]) == ["no hay medidas de las fases"]


def _airflow_queries(states: list[str], errors: list[dict[str, Any]] | None = None) -> Handler:
    def run_query(database: str, statement: str) -> list[dict[str, Any]]:
        if "import_error" in statement:
            return errors or []
        if "from task_instance" in statement:
            return [{"task_id": "dbt_build", "try_number": 2, "state": "failed"}]
        if "from dag_run" in statement:
            return [{"state": states.pop(0)}]
        return [{"dag_id": dag} for dag in checks.DAGS]

    return run_query


def test_run_dag_triggers_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(checks, "docker", lambda *args: calls.append(args) or "")
    waits: list[float] = []

    checks.run_dag(
        "dag_build_marts",
        RUN,
        _airflow_queries(["queued", "running", "success"]),
        waits.append,
    )

    prefix = ("exec", "nexora-airflow-api", "airflow", "dags")
    assert calls == [
        (*prefix, "unpause", "dag_build_marts"),
        (*prefix, "trigger", "dag_build_marts", "-r", RUN),
    ]
    assert waits == [10, 10]


def test_run_dag_shows_the_log_of_the_failed_task(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(checks, "docker", lambda *args: calls.append(args) or "última línea")

    with pytest.raises(CheckError, match="terminó en failed"):
        checks.run_dag("dag_build_marts", RUN, _airflow_queries(["failed"]), lambda _: None)

    assert calls[-1] == (
        "exec",
        "nexora-airflow-scheduler",
        "tail",
        "-n",
        "60",
        f"/opt/airflow/logs/dag_id=dag_build_marts/run_id={RUN}/task_id=dbt_build/attempt=2.log",
    )
    assert "última línea" in capsys.readouterr().out


def test_import_error_stops_before_triggering(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "docker", lambda *args: pytest.fail("no se debe lanzar"))
    errors = [{"filename": "dag_x.py", "stacktrace": "ImportError"}]
    with pytest.raises(CheckError, match="ImportError"):
        checks.run_dag("dag_ingest_batch", RUN, _airflow_queries([], errors), lambda _: None)


def _story_rows() -> dict[str, list[dict[str, Any]]]:
    return json.loads(STORY_ROWS.read_text(encoding="utf-8"))


def _verify(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    rows: int = 5,
    statuses: str = "success",
    view: list[dict[str, Any]] | None = None,
    stored: list[dict[str, Any]] | None = None,
    reads_view: bool = True,
    reads_rules: bool = False,
    told: dict[str, list[dict[str, Any]]] | None = None,
) -> list[str]:
    told = told or _story_rows()

    def run_story(database: str, statement: str) -> list[dict[str, Any]]:
        assert database == "nexora"
        return told[next(name for name, text in story.QUERIES.items() if text == statement)]

    def run_query(database: str, statement: str) -> list[dict[str, Any]]:
        if "from dag_run" in statement or "meta.pipeline_runs" in statement:
            return _dag_runs()
        if "has_table_privilege" in statement:
            return [{"reads_view": reads_view, "reads_rules": reads_rules}]
        if "marts.mart_data_quality" in statement:
            return _view() if view is None else view
        if "meta.dq_results" in statement:
            return stored or _quality()
        return [{"total": 2 if "meta.dq_rules" in statement else rows}]

    monkeypatch.setattr(
        checks, "fetch_containers", lambda: [_container(name) for name in checks.CONTAINERS]
    )
    monkeypatch.setenv("GITHUB_SHA", "abc")
    monkeypatch.setenv("GITHUB_RUN_ID", "7")
    phase = {"phase": "up", "containers": {"nexora-mongo": {"anon_peak": 1, "oom_kill": 0}}}
    (tmp_path / "phases.jsonl").write_text(json.dumps(phase) + "\n", encoding="utf-8")
    run_results = tmp_path / "run_results.json"
    run_results.write_text(json.dumps(_dbt(statuses)), encoding="utf-8")
    return checks.verify(
        RUN,
        run_query=run_query,
        run_story=run_story,
        sleep=lambda _: None,
        run_results=run_results,
        work_dir=tmp_path,
    )


def test_verify_writes_the_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _verify(monkeypatch, tmp_path) == []

    results = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert (results["commit"], results["run_id"]) == ("abc", "7")
    assert [row["dag_id"] for row in results["dags"]] == list(checks.DAGS)
    assert results["counts"]["core.fact_shipments"] == 5
    assert results["quality"]["score"]["value"] == "97.5"
    assert results["story"] == story.build(_story_rows())[0]
    assert story.verdict(results["story"]) == []
    assert [
        line for line in capsys.readouterr().out.splitlines() if line.startswith("story: ")
    ] == [
        "story: OP-01 OTIF 71.01 % (35104 de 49432 envíos cerrados)",
        "story: FI-07 costo por envío 2114614.04 COP (42214 envíos, 2025-01 a 2026-09)",
    ]


def test_verify_leaves_no_results_when_something_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "results.json").write_text("{}", encoding="utf-8")

    problems = _verify(monkeypatch, tmp_path, rows=0, statuses="error")

    assert len(problems) == len(checks.TABLES) + 1
    assert not (tmp_path / "results.json").exists()


def _broken_story(name: str) -> dict[str, list[dict[str, Any]]]:
    rows = _story_rows()
    if name == "incumplida":
        rows["cost_months"][7]["with_cost"] = 1
    else:
        rows["january_settled"] = []
    return rows


@pytest.mark.parametrize(
    ("name", "expected"),
    [("incumplida", "M4 coverage: "), ("sin datos", "M4 january_settled: sin filas")],
)
def test_verify_leaves_no_results_when_a_headline_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    expected: str,
) -> None:
    (tmp_path / "results.json").write_text("{}", encoding="utf-8")

    problems = _verify(monkeypatch, tmp_path, told=_broken_story(name))

    assert len(problems) == 1
    assert problems[0].startswith(expected)
    assert not (tmp_path / "results.json").exists()
    assert "story: " not in capsys.readouterr().out


def test_only_the_story_reads_with_the_quality_role(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def docker(*args: str) -> str:
        calls.append(args)
        return '[{"n": 1}]'

    monkeypatch.setattr(checks, "docker", docker)
    assert checks.query("nexora", "select 1 as n") == [{"n": 1}]
    assert checks.story_query("nexora", "select 1 as n") == [{"n": 1}]

    wrapped = "select coalesce(json_agg(row_to_json(q)), '[]') from (select 1 as n) q"
    options = ("-d", "nexora", "-v", "ON_ERROR_STOP=1", "-qAt", "-c", wrapped)
    read_only = ("-e", "PGOPTIONS=-c default_transaction_read_only=on")
    assert calls == [
        ("exec", "nexora-postgres", "psql", "-U", "nexora", *options),
        ("exec", *read_only, "nexora-postgres", "psql", "-U", "dq_runner", *options),
    ]


VIEW = "marts.mart_data_quality"
ALERTED = [row | {"alerted": row["rule_id"] == "DQ-001"} for row in _quality()]


@pytest.mark.parametrize(
    ("changes", "problems"),
    [
        ({}, []),
        (
            {"view": [row | {"run_id": "manual__x"} for row in _view()]},
            [f"{VIEW}: la última medición es manual__x; se espera {RUN}"],
        ),
        (
            {"view": _view("scorecard", value="80")},
            [f"{VIEW}: scorecard en core.fact_shipments, value 80; se espera 97.5"],
        ),
        ({"view": _view()[1:]}, [f"{VIEW}: falta DQ-001 en core.fact_shipments"]),
        (
            {"stored": ALERTED},
            [f"{VIEW}: DQ-001 en core.fact_shipments, result Cumple; se espera No cumple"],
        ),
        ({"reads_view": False}, [f"bi_reader no puede leer {VIEW}"]),
        ({"reads_rules": True}, ["bi_reader puede leer meta.dq_rules"]),
    ],
    ids=[
        "coincide",
        "otra-ejecucion",
        "otro-valor",
        "falta-una-regla",
        "resultado-sin-su-alerta",
        "sin-permiso-en-la-vista",
        "con-permiso-en-las-reglas",
    ],
)
def test_quality_view_matches_the_stored_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, changes: dict[str, Any], problems: list[str]
) -> None:
    assert _verify(monkeypatch, tmp_path, **changes) == problems
    assert (tmp_path / "results.json").exists() is not bool(problems)


def test_quality_view_differences_are_all_listed() -> None:
    stored = _quality()
    assert checks.quality_view_problems(stored, [], RUN) == [
        f"{VIEW}: la última medición es ninguna; se espera {RUN}"
    ]
    changed = _view("DQ-001", measured_on="2026-12-27", rows_evaluated=9)
    extra = changed[0] | {"rule_id": "DQ-099"}
    assert checks.quality_view_problems(stored, [*changed, extra, extra], RUN) == [
        f"{VIEW}: DQ-099 en core.fact_shipments aparece 2 veces",
        f"{VIEW}: DQ-001 en core.fact_shipments, measured_on 2026-12-27; se espera 2026-12-28",
        f"{VIEW}: DQ-001 en core.fact_shipments, rows_evaluated 9; se espera 10",
        f"{VIEW}: sobra DQ-099 en core.fact_shipments",
    ]


def test_containers_are_read_without_their_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_docker(*args: str) -> str:
        calls.append(args)
        return "a\nb\n" if args[0] == "ps" else '{"Name": "/a"}\n{"Name": "/b"}\n'

    monkeypatch.setattr(checks, "docker", fake_docker)

    assert checks.fetch_containers() == [{"Name": "/a"}, {"Name": "/b"}]
    assert calls[1] == (
        "inspect",
        "-f",
        '{"Name": {{json .Name}}, "RestartCount": {{json .RestartCount}}, '
        '"State": {{json .State}}}',
        "a",
        "b",
    )


@pytest.mark.parametrize("run", ["", "1; drop table x"])
def test_run_id_needs_the_github_run(monkeypatch: pytest.MonkeyPatch, run: str) -> None:
    monkeypatch.setenv("GITHUB_RUN_ID", run)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    with pytest.raises(CheckError):
        checks.rehearsal_run_id()
