"""Pruebas de las reglas DQ, los seis componentes, el DQ Score y las alertas.

Sin base de datos. Las reglas salen de la semilla real ``dbt/seeds/dq_rules.csv``
(lo mismo que carga ``meta.dq_rules``); la evaluación se sustituye por
observaciones simuladas y la conexión registra transacciones, escrituras y
``commit`` para comprobar que resultados y alertas se confirman antes del fallo.
"""

from __future__ import annotations

import csv
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from nexora.governance import quality

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "dbt" / "seeds" / "dq_rules.csv"

PLAN_COMPONENTS: dict[str, str | None] = {
    "DQ-001": "unicidad",
    "DQ-002": "conformidad",
    "DQ-003": "validez",
    "DQ-004": "integridad_referencial",
    "DQ-005": "integridad_referencial",
    "DQ-006a": "frescura",
    "DQ-006b": "frescura",
    "DQ-006c": "frescura",
    "DQ-007": None,
    "DQ-008": None,
    "DQ-009": "unicidad",
    "DQ-010": "validez",
    "DQ-011": "completitud",
    "DQ-012": None,
    "DQ-013": "unicidad",
    "DQ-014": "completitud",
    "DQ-015": "conformidad",
}

UNSCORED: frozenset[str] = frozenset({"DQ-007", "DQ-008", "DQ-012"})

# Lista simulada de information_schema.columns: tablas batch y de API mezcladas.
CORE_TABLES: list[str] = [
    "core_api__shipments",
    "fact_shipments",
    "core_api__carrier_incidents",
    "dim_customer",
    "fact_invoices",
]


def _seed_rows() -> list[dict[str, str]]:
    with SEED.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def rules() -> dict[str, quality.DqRule]:
    return quality.register_rules(_seed_rows())


def _passing(rule: quality.DqRule) -> Decimal:
    # El propio umbral cumple en las dos unidades (>= en %, <= en conteos).
    return rule.threshold_value


def _failing(rule: quality.DqRule) -> Decimal:
    if rule.threshold_unit == quality.UNIT_COUNT:
        return rule.threshold_value + 1
    return rule.threshold_value - Decimal("0.5")


def make_evaluator(failing: set[str] = frozenset(), unevaluated: set[str] = frozenset({"DQ-006c"})):
    def evaluator(conn: Any, rule: quality.DqRule) -> quality.Observation:
        dataset = quality.RULE_CHECKS[rule.rule_id].dataset_name
        if rule.rule_id in unevaluated:
            return quality.Observation(rule.rule_id, dataset, None, 0)
        value = _failing(rule) if rule.rule_id in failing else _passing(rule)
        return quality.Observation(rule.rule_id, dataset, value, 10)

    return evaluator


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.description: list[Any] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: Any, params: Any = None) -> None:
        text = statement.as_string(None)
        self.conn.log.append(("execute", text))
        if "from information_schema.columns" in text and text.startswith("select table_name"):
            self._rows = [(name,) for name in self.conn.core_tables]
        elif text.startswith("select rule_id"):
            names = [
                "rule_id",
                "rule_name",
                "dimension",
                "score_component",
                "threshold_value",
                "threshold_unit",
                "threshold",
                "severity",
                "action",
                "blocks_pipeline",
                "scope",
            ]
            self.description = [type("Column", (), {"name": name}) for name in names]
            self._rows = [tuple(row[name] for name in names) for row in self.conn.rule_rows]
        else:
            self._rows = [self.conn.observation]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def executemany(self, statement: Any, params: Any) -> None:
        self.conn.log.append(("executemany", (statement.as_string(None), list(params))))


class FakeConn:
    def __init__(self, rule_rows: list[dict[str, str]] | None = None) -> None:
        self.log: list[tuple[str, Any]] = []
        self.rule_rows = rule_rows if rule_rows is not None else _seed_rows()
        self.observation: tuple[Any, ...] | None = (Decimal("100"), 5)
        self.core_tables: list[str] = list(CORE_TABLES)
        self.depth = 0

    @contextmanager
    def transaction(self):
        self.depth += 1
        self.log.append(("begin", self.depth))
        try:
            yield
        finally:
            self.log.append(("end", self.depth))
            self.depth -= 1

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.log.append(("commit", None))

    def writes(self, table: str) -> list[list[tuple[Any, ...]]]:
        return [
            entry[1][1]
            for entry in self.log
            if entry[0] == "executemany" and f'"meta"."{table}"' in entry[1][0]
        ]


# --- Registry -------------------------------------------------------------------------


def test_registers_the_17_rules_from_the_seed(rules) -> None:
    assert len(rules) == 17
    assert tuple(rules) == quality.RULE_IDS
    for rule in rules.values():
        assert rule.threshold.strip() and rule.severity.strip() and rule.action.strip()
        assert rule.threshold_value is not None


def test_components_and_blocks_pipeline_follow_the_plan(rules) -> None:
    assert {rule_id: rule.score_component for rule_id, rule in rules.items()} == PLAN_COMPONENTS
    assert {rule_id for rule_id, rule in rules.items() if rule.blocks_pipeline} == {
        "DQ-008",
        "DQ-012",
    }
    assert rules["DQ-012"].action == "Bloqueo + alerta"
    assert rules["DQ-015"].threshold_unit == quality.UNIT_COUNT


def test_register_rejects_missing_duplicated_or_unknown_rules() -> None:
    rows = _seed_rows()
    with pytest.raises(ValueError, match="faltan"):
        quality.register_rules(rows[:-1])
    with pytest.raises(ValueError, match="repetida"):
        quality.register_rules([*rows, rows[0]])
    with pytest.raises(ValueError, match="sobran"):
        quality.register_rules([*rows, {**rows[0], "rule_id": "DQ-099"}])
    with pytest.raises(ValueError, match="componente"):
        quality.register_rules([{**rows[0], "score_component": "exactitud"}, *rows[1:]])
    with pytest.raises(ValueError, match="vacíos"):
        quality.register_rules([{**rows[0], "action": " "}, *rows[1:]])


def test_fetch_rules_reads_meta_dq_rules() -> None:
    conn = FakeConn()
    rules = quality.fetch_rules(conn)
    assert len(rules) == 17
    assert conn.log[0][1].startswith("select rule_id")
    assert 'from "meta"."dq_rules"' in conn.log[0][1]


def test_every_rule_has_a_read_only_check() -> None:
    assert set(quality.RULE_CHECKS) == set(quality.RULE_IDS)
    for rule_id, check in quality.RULE_CHECKS.items():
        if rule_id == "DQ-006c":
            assert check.query is None
            continue
        text = check.query.as_string(None).lower()
        assert text.startswith(("select", "with")), rule_id
        for verb in ("insert ", "update ", "delete ", "drop ", "truncate "):
            assert verb not in text, rule_id
        assert any(
            marker in text
            for layer in ("core", "marts", "raw", "information_schema")
            for marker in (f"{layer}.", f'"{layer}".')
        ), rule_id


def test_no_scoring_rule_reads_raw_or_meta(rules) -> None:
    scoring = {rule_id for rule_id, rule in rules.items() if rule.score_component is not None}
    assert scoring == set(quality.RULE_IDS) - UNSCORED
    for rule_id in scoring:
        check = quality.RULE_CHECKS[rule_id]
        assert not quality.check_reads_layers(check, ("raw", "meta")), rule_id
        text = check.query.as_string(None).lower() if check.query is not None else ""
        assert "raw." not in text and "meta." not in text, rule_id
        assert not check.dataset_name.startswith(("raw", "meta")), rule_id
    # DQ-007 y DQ-008 siguen leyendo raw, pero no puntúan.
    for rule_id in ("DQ-007", "DQ-008"):
        assert quality.check_reads_layers(quality.RULE_CHECKS[rule_id], ("raw",)), rule_id


def test_register_rejects_a_scoring_rule_that_reads_raw() -> None:
    rows = [
        {**row, "score_component": "conformidad"} if row["rule_id"] == "DQ-007" else row
        for row in _seed_rows()
    ]
    with pytest.raises(ValueError, match="raw ni meta"):
        quality.register_rules(rows)


def test_freshness_tables_come_from_information_schema_split_by_prefix() -> None:
    batch = quality.RULE_CHECKS["DQ-006a"]
    api = quality.RULE_CHECKS["DQ-006b"]
    for check in (batch, api):
        text = check.query.as_string(None)
        assert "information_schema.columns" in text
        assert "table_schema = 'core'" in text and "column_name = 'ingested_at'" in text
    assert batch.freshness == quality.FreshnessScope(api=False, slo_minutes=1560)
    assert api.freshness == quality.FreshnessScope(api=True, slo_minutes=120)
    assert quality.split_freshness_tables(CORE_TABLES, batch.freshness) == (
        "dim_customer",
        "fact_invoices",
        "fact_shipments",
    )
    assert quality.split_freshness_tables(CORE_TABLES, api.freshness) == (
        "core_api__carrier_incidents",
        "core_api__shipments",
    )


def test_freshness_rules_query_only_core_tables_of_their_scope(rules) -> None:
    conn = FakeConn()
    conn.observation = (Decimal("100"), 3)
    batch = quality.evaluate_rule(conn, rules["DQ-006a"])
    listing, query = (entry[1] for entry in conn.log)
    assert listing.startswith("select table_name from information_schema.columns")
    for table in ("dim_customer", "fact_invoices", "fact_shipments"):
        assert f'"core"."{table}"' in query
    assert "core_api__" not in query
    assert "interval '1560 minutes'" in query
    assert "raw" not in query and "meta" not in query
    assert batch == quality.Observation("DQ-006a", "core", Decimal("100"), 3)

    conn = FakeConn()
    conn.observation = (Decimal("50"), 2)
    api = quality.evaluate_rule(conn, rules["DQ-006b"])
    query = conn.log[-1][1]
    assert '"core"."core_api__shipments"' in query
    assert '"core"."core_api__carrier_incidents"' in query
    assert '"fact_shipments"' not in query and '"dim_customer"' not in query
    assert "interval '120 minutes'" in query
    assert "raw" not in query and "meta" not in query
    assert api == quality.Observation("DQ-006b", "core.core_api__*", Decimal("50"), 2)


def test_freshness_rule_without_tables_is_not_evaluated(rules) -> None:
    conn = FakeConn()
    conn.core_tables = ["fact_shipments"]
    observation = quality.evaluate_rule(conn, rules["DQ-006b"])
    assert observation.rows_evaluated == 0 and observation.value is None
    assert len(conn.log) == 1  # solo la lista de information_schema.columns


def test_dq_012_reads_dim_driver_and_marts_through_information_schema() -> None:
    check = quality.RULE_CHECKS["DQ-012"]
    text = check.query.as_string(None)
    assert "from core.dim_driver" in text
    assert "from information_schema.columns where table_schema = 'marts'" in text
    assert check.dataset_name == "core.dim_driver, marts"


# --- Weights and scoring --------------------------------------------------------------


def test_six_components_with_docs_weights() -> None:
    assert {
        "conformidad": Decimal("0.25"),
        "completitud": Decimal("0.20"),
        "unicidad": Decimal("0.20"),
        "validez": Decimal("0.15"),
        "integridad_referencial": Decimal("0.10"),
        "frescura": Decimal("0.10"),
    } == quality.SCORE_WEIGHTS
    assert sum(quality.SCORE_WEIGHTS.values()) == Decimal("1.00")


def test_rule_scores_100_when_met_and_0_when_failed(rules) -> None:
    rule = rules["DQ-003"]  # 99.5 %
    met = quality.Observation("DQ-003", "core.fact_shipments", Decimal("99.5"), 10)
    failed = quality.Observation("DQ-003", "core.fact_shipments", Decimal("99.4"), 10)
    assert quality.RuleOutcome(rule, met, quality.rule_met(rule, met)).points == Decimal(100)
    assert quality.RuleOutcome(rule, failed, quality.rule_met(rule, failed)).points == Decimal(0)


def test_count_rule_is_met_at_or_below_threshold(rules) -> None:
    rule = rules["DQ-015"]  # 0 miembros inferidos antiguos
    ok = quality.Observation("DQ-015", "x", Decimal(0), 10)
    ko = quality.Observation("DQ-015", "x", Decimal(1), 10)
    assert quality.rule_met(rule, ok) is True
    assert quality.rule_met(rule, ko) is False


def test_forced_threshold_above_observed_fails(rules) -> None:
    rule = replace(rules["DQ-012"], threshold_value=Decimal(101), threshold="101 %")
    observation = quality.Observation("DQ-012", "core.dim_driver, marts", Decimal(100), 10)
    assert quality.rule_met(rule, observation) is False


def test_dq_006c_without_rows_stays_out_of_the_mean(rules) -> None:
    outcomes = quality.evaluate_rules(None, rules, make_evaluator(failing={"DQ-006b"}))
    by_id = {o.rule.rule_id: o for o in outcomes}
    assert by_id["DQ-006c"].observation.rows_evaluated == 0
    assert by_id["DQ-006c"].observation.value is None
    assert by_id["DQ-006c"].met is None and by_id["DQ-006c"].points is None
    # frescura = media de DQ-006a (100) y DQ-006b (0); DQ-006c no cuenta.
    assert quality.component_scores(outcomes)["frescura"] == Decimal("50.0000")


def test_dq_012_does_not_score(rules) -> None:
    outcomes = quality.evaluate_rules(None, rules, make_evaluator(failing={"DQ-012"}))
    components = quality.component_scores(outcomes)
    assert all(value == Decimal("100.0000") for value in components.values())
    assert quality.dq_score(components) == Decimal("100.0000")
    by_id = {o.rule.rule_id: o for o in outcomes}
    assert by_id["DQ-012"].rule.score_component is None
    assert quality.scored_rows(outcomes) == 10 * 13  # 17 - DQ-007/008/012 - DQ-006c


def test_dq_007_and_dq_008_do_not_score(rules) -> None:
    outcomes = quality.evaluate_rules(None, rules, make_evaluator(failing={"DQ-007", "DQ-008"}))
    by_id = {o.rule.rule_id: o for o in outcomes}
    for rule_id in UNSCORED:
        assert by_id[rule_id].rule.score_component is None
    assert by_id["DQ-007"].met is False and by_id["DQ-008"].met is False
    components = quality.component_scores(outcomes)
    assert all(value == Decimal("100.0000") for value in components.values())
    assert quality.dq_score(components) == Decimal("100.0000")
    assert quality.scored_rows(outcomes) == 10 * 13
    assert {o.rule.rule_id for o in outcomes if o.met is False} == {"DQ-007", "DQ-008"}


def test_conformidad_is_dq_002_and_dq_015(rules) -> None:
    assert {
        rule_id for rule_id, rule in rules.items() if rule.score_component == "conformidad"
    } == {"DQ-002", "DQ-015"}
    outcomes = quality.evaluate_rules(None, rules, make_evaluator(failing={"DQ-015"}))
    assert quality.component_scores(outcomes)["conformidad"] == Decimal("50.0000")


def test_dq_score_weights_component_means(rules) -> None:
    # conformidad: DQ-002, DQ-015 → una de dos falla = 50 (DQ-007 falla y no cuenta).
    # validez: DQ-003, DQ-010 → una de dos falla = 50.
    outcomes = quality.evaluate_rules(
        None, rules, make_evaluator(failing={"DQ-002", "DQ-007", "DQ-010"})
    )
    components = quality.component_scores(outcomes)
    assert components["conformidad"] == Decimal("50.0000")
    assert components["validez"] == Decimal("50.0000")
    expected = (
        Decimal("0.25") * 50
        + Decimal("0.20") * 100
        + Decimal("0.20") * 100
        + Decimal("0.15") * 50
        + Decimal("0.10") * 100
        + Decimal("0.10") * 100
    )
    assert quality.dq_score(components) == expected.quantize(Decimal("0.0001"))


def test_dq_score_is_null_without_six_components(rules) -> None:
    unevaluated = {"DQ-006a", "DQ-006b", "DQ-006c"}
    outcomes = quality.evaluate_rules(None, rules, make_evaluator(unevaluated=unevaluated))
    components = quality.component_scores(outcomes)
    assert components["frescura"] is None
    assert quality.dq_score(components) is None


def test_evaluate_rule_converts_query_row(rules) -> None:
    conn = FakeConn()
    conn.observation = (Decimal("99.75"), 400)
    observation = quality.evaluate_rule(conn, rules["DQ-011"])
    assert observation == quality.Observation(
        "DQ-011", "core.fact_shipments", Decimal("99.75"), 400
    )
    conn.observation = (None, 0)
    empty = quality.evaluate_rule(conn, rules["DQ-001"])
    assert empty.value is None and empty.rows_evaluated == 0
    assert quality.rule_met(rules["DQ-001"], empty) is None
    log_size = len(conn.log)
    assert quality.evaluate_rule(conn, rules["DQ-006c"]).rows_evaluated == 0
    assert len(conn.log) == log_size  # DQ-006c no consulta nada


# --- Rows, alerts and blocking --------------------------------------------------------


def test_run_writes_one_row_per_rule_and_a_scorecard() -> None:
    conn = FakeConn()
    day = date(2026, 12, 21)
    report = quality.run_quality(
        conn, "run-1", measured_on=day, evaluator=make_evaluator(failing={"DQ-002", "DQ-007"})
    )
    (results,) = conn.writes("dq_results")
    assert len(results) == 18
    columns = quality.DQ_RESULTS.columns
    rows = [dict(zip(columns, row, strict=True)) for row in results]
    assert {row["rule_id"] for row in rows} == {*quality.RULE_IDS, "scorecard"}
    assert len({row["component"] for row in rows if row["component"]}) == 6
    scorecard = next(row for row in rows if row["rule_id"] == "scorecard")
    assert scorecard["component"] is None
    assert scorecard["dataset_name"] == "core+marts"
    # conformidad = 50 (DQ-002 falla; DQ-007 falla pero no puntúa) → 100 - 0.25 * 50.
    assert scorecard["value"] == report.score == Decimal("87.5000")
    # Solo suman las reglas que puntúan: 13 evaluadas × 10 (sin DQ-007/008/012 ni DQ-006c).
    assert scorecard["rows_evaluated"] == report.rows_evaluated == 10 * 13
    dq_007 = next(row for row in rows if row["rule_id"] == "DQ-007")
    assert dq_007["component"] is None and dq_007["dataset_name"] == "raw.shipments"
    (alerts,) = conn.writes("dq_alerts")
    assert sorted(row[2] for row in alerts) == ["DQ-002", "DQ-007"]
    assert scorecard["measured_on"] == day
    assert scorecard["artifact"] == "dag_governance_quality"
    assert report.blocking_rule_ids == ()


def test_failed_rule_leaves_an_alert_with_dataset_rule_value_threshold_and_run() -> None:
    conn = FakeConn()
    report = quality.run_quality(conn, "run-2", evaluator=make_evaluator(failing={"DQ-014"}))
    (alerts,) = conn.writes("dq_alerts")
    assert len(alerts) == 1 == len(report.alerts)
    alert = dict(zip(quality.DQ_ALERTS.columns, alerts[0], strict=True))
    assert alert["alert_id"] == "run-2:DQ-014:core.fact_carrier_tenders"
    assert alert["run_id"] == "run-2"
    assert alert["rule_id"] == "DQ-014"
    assert alert["dataset_name"] == "core.fact_carrier_tenders"
    assert alert["observed_value"] == Decimal("99.5")
    assert alert["threshold"] == "100 %"
    assert alert["severity"] and alert["action"] == "Alerta"
    assert alert["notified_at"] is None
    assert "DQ-014" in alert["message"]


def test_no_alert_and_no_failure_when_every_rule_is_met() -> None:
    conn = FakeConn()
    report = quality.run_quality(conn, "run-3", evaluator=make_evaluator())
    assert conn.writes("dq_alerts") == []
    assert report.alerts == ()
    assert report.score == Decimal("100.0000")


def test_only_a_blocking_rule_fails_the_run() -> None:
    non_blocking = {
        rule_id for rule_id in quality.RULE_IDS if rule_id not in ("DQ-008", "DQ-012", "DQ-006c")
    }
    conn = FakeConn()
    report = quality.run_quality(conn, "run-4", evaluator=make_evaluator(failing=non_blocking))
    assert len(report.alerts) == len(non_blocking)
    assert report.blocking_rule_ids == ()

    for blocking in ("DQ-008", "DQ-012"):
        with pytest.raises(quality.DqBlockingError) as error:
            quality.run_quality(FakeConn(), "run-5", evaluator=make_evaluator(failing={blocking}))
        assert error.value.rule_ids == (blocking,)
        assert error.value.run_id == "run-5"


def test_dq_008_leaves_result_and_alert_and_blocks_without_scoring() -> None:
    conn = FakeConn()
    with pytest.raises(quality.DqBlockingError) as error:
        quality.run_quality(conn, "run-9", evaluator=make_evaluator(failing={"DQ-008"}))
    assert error.value.rule_ids == ("DQ-008",)
    (results,) = conn.writes("dq_results")
    rows = [dict(zip(quality.DQ_RESULTS.columns, row, strict=True)) for row in results]
    dq_008 = next(row for row in rows if row["rule_id"] == "DQ-008")
    assert dq_008["component"] is None and dq_008["dataset_name"] == "raw.api_items"
    scorecard = next(row for row in rows if row["rule_id"] == "scorecard")
    assert scorecard["value"] == Decimal("100.0000")
    assert scorecard["rows_evaluated"] == 10 * 13
    (alerts,) = conn.writes("dq_alerts")
    assert [row[2] for row in alerts] == ["DQ-008"]


def test_alerts_are_committed_before_the_blocking_failure() -> None:
    conn = FakeConn()
    with pytest.raises(quality.DqBlockingError):
        quality.run_quality(conn, "run-6", evaluator=make_evaluator(failing={"DQ-012", "DQ-003"}))
    kinds = [entry[0] for entry in conn.log]
    commit_at = kinds.index("commit")
    writes = [i for i, entry in enumerate(conn.log) if entry[0] == "executemany"]
    assert len(writes) == 2 and max(writes) < commit_at
    assert conn.depth == 0  # la transacción se cerró antes del commit
    (alerts,) = conn.writes("dq_alerts")
    assert sorted(row[2] for row in alerts) == ["DQ-003", "DQ-012"]
    assert conn.log[-1] == ("commit", None)


def test_commit_can_be_left_to_the_caller() -> None:
    conn = FakeConn()
    quality.run_quality(conn, "run-7", evaluator=make_evaluator(), commit=False)
    assert "commit" not in [entry[0] for entry in conn.log]


def test_upserts_by_plan_keys() -> None:
    conn = FakeConn()
    quality.run_quality(conn, "run-8", evaluator=make_evaluator(failing={"DQ-001"}))
    statements = [entry[1][0] for entry in conn.log if entry[0] == "executemany"]
    assert 'on conflict ("run_id", "rule_id", "dataset_name")' in statements[0]
    assert 'on conflict ("alert_id")' in statements[1]


def test_dq_010_checks_the_core_tables_of_the_validated_staging_models() -> None:
    assert quality.ALLOWED_CURRENCIES == ("COP",)
    assert all(schema_name == "core" for schema_name, _ in quality.CURRENCY_TABLES)
    assert len(quality.CURRENCY_TABLES) == 7
    assert "mart_commercial" not in quality.RULE_CHECKS["DQ-010"].query.as_string(None)


def test_alert_message_shows_four_decimals() -> None:
    assert quality._display(Decimal("0E-20")) == "0.0000"
    assert quality._display(Decimal("99.66532258")) == "99.6653"
    assert quality._display(None) == "nulo"
