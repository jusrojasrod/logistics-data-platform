"""Data quality rules, DQ Score and threshold alerts.

The 17 rules of ``docs/06_quality_rules.md`` §3 are registered from the dbt seed
``meta.dq_rules`` (:func:`fetch_rules`, :func:`register_rules`): thresholds,
severity, action, ``blocks_pipeline`` and score component live there and are
never redefined here. Each rule has one read-only query (:data:`RULE_CHECKS`)
that returns the observed value and the number of evaluated units.

Scope (``CONSTITUTION.md`` §5.6, ``docs/06_quality_rules.md`` §5.1): every rule
that scores reads only ``core`` or ``marts`` (:func:`register_rules` rejects a
scoring rule whose check reads ``raw`` or ``meta``). DQ-007 (``raw.shipments``)
and DQ-008 (``raw.api_items``) are evaluated and leave their result row and
alert, but have no score component, like DQ-012.

Freshness: the ``core`` tables with ``ingested_at`` are read on every run from
``information_schema.columns`` and split by the ``core_api__`` prefix. DQ-006b
checks the ``core.core_api__*`` tables against the API SLO (120 min) and
DQ-006a the rest against the batch SLO (1560 min); each observes the
percentage of its tables with ``now() - max(ingested_at)`` within the SLO, with
``rows_evaluated`` = number of tables.

Scoring (``docs/06_quality_rules.md`` §5):

* A rule is met when the observed value reaches its threshold: ``value >=
  threshold_value`` for percentages and ``value <= threshold_value`` for counts.
  A met rule scores 100 and a failed one 0.
* A rule with ``rows_evaluated = 0`` (today DQ-006c, streaming, without source)
  is recorded with ``value`` null and stays out of the averages.
* Each component is the mean of its evaluated rules; DQ-007, DQ-008 and
  DQ-012 have no component and do not score, and their evaluated rows stay out
  of the scorecard ``rows_evaluated``.
* The DQ Score weights the six components with :data:`SCORE_WEIGHTS`
  (0.25/0.20/0.20/0.15/0.10/0.10). Without an evaluated rule in each of the six
  components the score is not computed (``value`` null).

Persistence: one row per rule and one scorecard row (``rule_id =
'scorecard'``, ``dataset_name = 'core+marts'``) in ``meta.dq_results``, and one
alert per failed rule in ``meta.dq_alerts``. Results and alerts are committed
before :class:`DqBlockingError` is raised for a failed rule with
``blocks_pipeline``, so the failure callback finds the alerts of the run. Failed
rules without ``blocks_pipeline`` leave their alert and do not fail.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from psycopg import sql

from nexora.governance.catalog import FRESHNESS_SLO_MINUTES
from nexora.governance.schema import DQ_ALERTS, DQ_RESULTS, META_SCHEMA, upsert_rows

LOGGER = logging.getLogger(__name__)

ARTIFACT: str = "dag_governance_quality"
SCORECARD_RULE_ID: str = "scorecard"
SCORECARD_DATASET: str = "core+marts"

RULE_IDS: tuple[str, ...] = (
    "DQ-001",
    "DQ-002",
    "DQ-003",
    "DQ-004",
    "DQ-005",
    "DQ-006a",
    "DQ-006b",
    "DQ-006c",
    "DQ-007",
    "DQ-008",
    "DQ-009",
    "DQ-010",
    "DQ-011",
    "DQ-012",
    "DQ-013",
    "DQ-014",
    "DQ-015",
)

# Weights of docs/06_quality_rules.md §5; they add up to 1.00.
SCORE_WEIGHTS: dict[str, Decimal] = {
    "conformidad": Decimal("0.25"),
    "completitud": Decimal("0.20"),
    "unicidad": Decimal("0.20"),
    "validez": Decimal("0.15"),
    "integridad_referencial": Decimal("0.10"),
    "frescura": Decimal("0.10"),
}

POINTS_MET: Decimal = Decimal("100")
POINTS_FAILED: Decimal = Decimal("0")
SCORE_QUANTUM: Decimal = Decimal("0.0001")

UNIT_PERCENT: str = "%"
UNIT_COUNT: str = "count"

# Allowed currency set of DQ-010, as validated in staging (COP).
ALLOWED_CURRENCIES: tuple[str, ...] = ("COP",)

# Freshness of DQ-006a and DQ-006b over the core tables with ingested_at.
CORE_SCHEMA: str = "core"
INGESTED_AT_COLUMN: str = "ingested_at"
CORE_API_PREFIX: str = "core_api__"
BATCH_FRESHNESS_SLO_MINUTES: int = FRESHNESS_SLO_MINUTES  # docs/06 §2, T2 < 26 h
API_FRESHNESS_SLO_MINUTES: int = 120  # docs/06 §3, API < 2 h
FRESHNESS_TABLES_QUERY: str = (
    "select table_name from information_schema.columns "
    f"where table_schema = '{CORE_SCHEMA}' and column_name = '{INGESTED_AT_COLUMN}' "
    "order by table_name"
)

# Layers that a scoring rule must not read (CONSTITUTION.md §5.6).
UNSCORED_LAYERS: tuple[str, ...] = ("raw", "meta")

# Published tables of DQ-010: the core tables built from the staging models
# that validate currency_code (stg_*__*_validated). marts.mart_commercial is
# derived from them and uses the documented 'UNKNOWN' marker for shipments
# without financial facts, so it is not evaluated again.
CURRENCY_TABLES: tuple[tuple[str, str], ...] = (
    ("core", "dim_tariff"),
    ("core", "fact_carrier_incidents"),
    ("core", "fact_carrier_settlements"),
    ("core", "fact_carrier_tenders"),
    ("core", "fact_fuel_transactions"),
    ("core", "fact_invoices"),
    ("core", "fact_shipment_costs"),
)

RULES_QUERY: str = (
    "select rule_id, rule_name, dimension, score_component, threshold_value, "
    "threshold_unit, threshold, severity, action, blocks_pipeline, scope "
    "from {table} order by rule_id"
)


class DqBlockingError(RuntimeError):
    """A rule with ``blocks_pipeline`` failed; results and alerts are already committed."""

    def __init__(self, run_id: str, rule_ids: Sequence[str]) -> None:
        self.run_id = run_id
        self.rule_ids = tuple(rule_ids)
        super().__init__(f"{run_id}: reglas bloqueantes incumplidas: {', '.join(self.rule_ids)}")


@dataclass(frozen=True)
class DqRule:
    """A rule of ``meta.dq_rules``."""

    rule_id: str
    rule_name: str
    dimension: str
    score_component: str | None
    threshold_value: Decimal | None
    threshold_unit: str
    threshold: str
    severity: str
    action: str
    blocks_pipeline: bool
    scope: str


@dataclass(frozen=True)
class Observation:
    """Observed value of a rule over its dataset and the number of evaluated units."""

    rule_id: str
    dataset_name: str
    value: Decimal | None
    rows_evaluated: int


@dataclass(frozen=True)
class RuleOutcome:
    """A rule with its observation; ``met`` is ``None`` when nothing was evaluated."""

    rule: DqRule
    observation: Observation
    met: bool | None

    @property
    def evaluated(self) -> bool:
        return self.met is not None

    @property
    def points(self) -> Decimal | None:
        if self.met is None:
            return None
        return POINTS_MET if self.met else POINTS_FAILED

    @property
    def is_blocking_failure(self) -> bool:
        return self.met is False and self.rule.blocks_pipeline


@dataclass(frozen=True)
class QualityReport:
    """Outcome of one quality run."""

    run_id: str
    measured_on: date
    outcomes: tuple[RuleOutcome, ...]
    components: dict[str, Decimal | None]
    score: Decimal | None
    rows_evaluated: int
    alerts: tuple[dict[str, Any], ...]

    @property
    def blocking_rule_ids(self) -> tuple[str, ...]:
        return tuple(o.rule.rule_id for o in self.outcomes if o.is_blocking_failure)


# --- Rule registry --------------------------------------------------------------------


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    text = str(value).strip()
    if not text:
        return None
    return Decimal(text)


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "t", "1"):
        return True
    if text in ("false", "f", "0"):
        return False
    raise ValueError(f"blocks_pipeline no booleano: {value!r}")


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def rule_from_row(row: Mapping[str, Any]) -> DqRule:
    """Build a :class:`DqRule` from a row of ``meta.dq_rules`` (or of the seed CSV)."""
    return DqRule(
        rule_id=str(row["rule_id"]).strip(),
        rule_name=str(row["rule_name"]),
        dimension=str(row["dimension"]),
        score_component=_text(row["score_component"]),
        threshold_value=_decimal(row["threshold_value"]),
        threshold_unit=str(row["threshold_unit"]).strip(),
        threshold=str(row["threshold"]),
        severity=str(row["severity"]),
        action=str(row["action"]),
        blocks_pipeline=_bool(row["blocks_pipeline"]),
        scope=str(row["scope"]),
    )


def register_rules(rows: Iterable[Mapping[str, Any]]) -> dict[str, DqRule]:
    """Register the rules of ``meta.dq_rules``: exactly the 17 of :data:`RULE_IDS`.

    Fails on a duplicated, missing or unknown rule, on an unknown score
    component or threshold unit, on a scoring rule whose check reads ``raw`` or
    ``meta`` and on a rule without threshold, severity or action
    (``docs/06_quality_rules.md`` §6).
    """
    rules: dict[str, DqRule] = {}
    for row in rows:
        rule = rule_from_row(row)
        if rule.rule_id in rules:
            raise ValueError(f"regla repetida en meta.dq_rules: {rule.rule_id}")
        if rule.score_component is not None and rule.score_component not in SCORE_WEIGHTS:
            raise ValueError(f"{rule.rule_id}: componente desconocido {rule.score_component!r}")
        if (
            rule.score_component is not None
            and rule.rule_id in RULE_CHECKS
            and check_reads_layers(RULE_CHECKS[rule.rule_id], UNSCORED_LAYERS)
        ):
            raise ValueError(
                f"{rule.rule_id}: una regla que puntúa no puede leer raw ni meta "
                f"({RULE_CHECKS[rule.rule_id].dataset_name})"
            )
        if rule.threshold_unit not in (UNIT_PERCENT, UNIT_COUNT):
            raise ValueError(
                f"{rule.rule_id}: unidad de umbral desconocida {rule.threshold_unit!r}"
            )
        if not rule.threshold.strip() or not rule.severity.strip() or not rule.action.strip():
            raise ValueError(f"{rule.rule_id}: umbral, severidad o acción vacíos")
        rules[rule.rule_id] = rule
    missing = sorted(set(RULE_IDS) - set(rules))
    unknown = sorted(set(rules) - set(RULE_IDS))
    if missing or unknown:
        raise ValueError(
            f"meta.dq_rules no coincide con las 17 reglas: faltan {missing}, sobran {unknown}"
        )
    return {rule_id: rules[rule_id] for rule_id in RULE_IDS}


def fetch_rules(conn: Any, schema: str = META_SCHEMA) -> dict[str, DqRule]:
    """Read and register the rules of ``meta.dq_rules``."""
    query = sql.SQL(RULES_QUERY).format(table=sql.Identifier(schema, "dq_rules"))
    with conn.cursor() as cur:
        cur.execute(query)
        names = [column.name for column in cur.description]
        rows = [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
    return register_rules(rows)


# --- Rule checks ----------------------------------------------------------------------


@dataclass(frozen=True)
class FreshnessScope:
    """Which ``core`` tables with ``ingested_at`` a freshness rule checks, and its SLO."""

    api: bool
    slo_minutes: int

    def selects(self, table_name: str) -> bool:
        return table_name.startswith(CORE_API_PREFIX) is self.api


@dataclass(frozen=True)
class RuleCheck:
    """Dataset and read-only query of a rule; ``query`` is ``None`` without source.

    The query returns one row ``(value, rows_evaluated)``. With ``freshness``
    the query lists the ``core`` tables with ``ingested_at`` and the observation
    comes from :func:`freshness_query` over the tables of its scope.
    """

    dataset_name: str
    query: sql.Composable | None
    freshness: FreshnessScope | None = None


def check_reads_layers(check: RuleCheck, layers: Iterable[str]) -> bool:
    """Whether the dataset or the query of ``check`` reads any of ``layers``."""
    texts = [check.dataset_name.lower()]
    if check.query is not None:
        texts.append(check.query.as_string(None).lower())
    return any(
        text == layer or marker in text
        for text in texts
        for layer in layers
        for marker in (f"{layer}.", f'"{layer}".')
    )


def _percent(condition: str) -> str:
    return f"100.0 * count(*) filter (where {condition}) / nullif(count(*), 0)"


def _unique_key_query(table: str, key: str) -> sql.SQL:
    return sql.SQL(
        f"select {_percent('key_value is not null and key_rows = 1')}, count(*) "
        f"from (select {key} as key_value, count(*) over (partition by {key}) as key_rows "
        f"from {table}) as keyed"
    )


def split_freshness_tables(table_names: Iterable[str], scope: FreshnessScope) -> tuple[str, ...]:
    """Tables of ``scope``: the ``core_api__*`` ones for the API, the rest for batch."""
    return tuple(sorted(name for name in table_names if scope.selects(name)))


def freshness_query(table_names: Sequence[str], slo_minutes: int) -> sql.Composed:
    """Percentage of ``core`` tables whose last ``ingested_at`` is within the SLO."""
    latest = sql.SQL(" union all ").join(
        sql.SQL("select max({column}) as last_ingested_at from {table}").format(
            column=sql.Identifier(INGESTED_AT_COLUMN),
            table=sql.Identifier(CORE_SCHEMA, table),
        )
        for table in table_names
    )
    return sql.SQL("select {percent}, count(*) from ({latest}) as tables_latest").format(
        percent=sql.SQL(
            _percent(
                "last_ingested_at is not null and now() - last_ingested_at "
                f"< interval '{int(slo_minutes)} minutes'"
            )
        ),
        latest=latest,
    )


def _currency_query() -> sql.Composed:
    allowed = ", ".join(f"'{code}'" for code in ALLOWED_CURRENCIES)
    rows = sql.SQL(" union all ").join(
        sql.SQL("select currency_code from {table}").format(table=sql.Identifier(*table))
        for table in CURRENCY_TABLES
    )
    return sql.SQL("select {percent}, count(*) from ({rows}) as currencies").format(
        percent=sql.SQL(_percent(f"currency_code in ({allowed})")),
        rows=rows,
    )


_DQ_002 = sql.SQL(
    f"select {_percent('delivered_at >= picked_up_at')}, count(*) "
    "from core.fact_shipments where delivered_at is not null and picked_up_at is not null"
)
_DQ_003 = sql.SQL(
    f"select {_percent('delivered_weight_kg between 0.1 and 40000')}, count(*) "
    "from core.fact_shipments where delivered_weight_kg is not null"
)
_DQ_004 = sql.SQL(
    "select "
    + _percent(
        "exists (select 1 from core.dim_carrier as carriers "
        "where carriers.carrier_id = shipments.carrier_id)"
    )
    + ", count(*) from core.fact_shipments as shipments"
)
_DQ_005 = sql.SQL(
    "select "
    + _percent(
        "exists (select 1 from core.dim_customer as customers "
        "where customers.customer_id = shipments.customer_id)"
    )
    + ", count(*) from core.fact_shipments as shipments"
)
_FRESHNESS_TABLES = sql.SQL(FRESHNESS_TABLES_QUERY)
_DQ_007 = sql.SQL(
    "with daily as ("
    "select pickup_date as day, count(*)::numeric as volume from raw.shipments "
    "where pickup_date is not null group by pickup_date"
    "), windowed as ("
    "select daily.day, daily.volume, "
    "(select percentile_cont(0.5) within group (order by previous.volume) from daily as previous "
    "where previous.day >= daily.day - 7 and previous.day < daily.day) as median_7d, "
    "(select count(*) from daily as previous "
    "where previous.day >= daily.day - 7 and previous.day < daily.day) as days_7d "
    "from daily"
    ") select "
    + _percent("volume between 0.7 * median_7d and 1.3 * median_7d")
    + ", count(*) from windowed where days_7d = 7"
)
_DQ_008 = sql.SQL(f"select {_percent('has_drift_flag is false')}, count(*) from raw.api_items")
_DQ_011 = sql.SQL(
    f"select {_percent('promised_delivery_ts is not null')}, count(*) from core.fact_shipments"
)
_DQ_012 = sql.SQL(
    "with drivers as ("
    "select count(*) as total, count(*) filter (where "
    "coalesce(driver_name, '') not like '%***%' "
    "or coalesce(driver_document, '') not like '%***%' "
    "or coalesce(driver_phone, '') not like '%***%' "
    "or coalesce(driver_email, '') not like '%***%') as unmasked "
    "from core.dim_driver"
    "), marts_columns as ("
    "select count(*) as total, count(*) filter (where "
    "column_name ~* '(^|_)(phone|email|document|contact)(_|$)' "
    "or column_name in ('driver_name', 'customer_name', 'customer_contact_name')) as pii "
    "from information_schema.columns where table_schema = 'marts'"
    ") select case when drivers.total > 0 and marts_columns.total > 0 "
    "and drivers.unmasked = 0 and marts_columns.pii = 0 then 100 else 0 end, "
    "drivers.total + marts_columns.total from drivers, marts_columns"
)
_DQ_014 = sql.SQL(
    "select "
    + _percent(
        "tender_id is not null and tender_rows = 1 "
        "and (responded_ts is not null or response_status = 'expired')"
    )
    + ", count(*) from (select tender_id, responded_ts, response_status, "
    "count(*) over (partition by tender_id) as tender_rows "
    "from core.fact_carrier_tenders) as tenders"
)
_DQ_015 = sql.SQL(
    "with members as ("
    "select is_inferred, valid_from from core.dim_vehicle "
    "union all select is_inferred, valid_from from core.dim_driver"
    ") select count(*) filter (where is_inferred and valid_from < now() - interval '7 days'), "
    "count(*) from members"
)

RULE_CHECKS: dict[str, RuleCheck] = {
    "DQ-001": RuleCheck(
        "core.fact_shipments", _unique_key_query("core.fact_shipments", "shipment_id")
    ),
    "DQ-002": RuleCheck("core.fact_shipments", _DQ_002),
    "DQ-003": RuleCheck("core.fact_shipments", _DQ_003),
    "DQ-004": RuleCheck("core.fact_shipments", _DQ_004),
    "DQ-005": RuleCheck("core.fact_shipments", _DQ_005),
    "DQ-006a": RuleCheck(
        "core",
        _FRESHNESS_TABLES,
        FreshnessScope(api=False, slo_minutes=BATCH_FRESHNESS_SLO_MINUTES),
    ),
    "DQ-006b": RuleCheck(
        f"core.{CORE_API_PREFIX}*",
        _FRESHNESS_TABLES,
        FreshnessScope(api=True, slo_minutes=API_FRESHNESS_SLO_MINUTES),
    ),
    "DQ-006c": RuleCheck("streaming", None),
    "DQ-007": RuleCheck("raw.shipments", _DQ_007),
    "DQ-008": RuleCheck("raw.api_items", _DQ_008),
    "DQ-009": RuleCheck(
        "core.fact_invoices", _unique_key_query("core.fact_invoices", "invoice_line_id")
    ),
    "DQ-010": RuleCheck(
        ", ".join(f"{schema}.{table}" for schema, table in CURRENCY_TABLES), _currency_query()
    ),
    "DQ-011": RuleCheck("core.fact_shipments", _DQ_011),
    "DQ-012": RuleCheck("core.dim_driver, marts", _DQ_012),
    "DQ-013": RuleCheck(
        "core.fact_carrier_settlements",
        _unique_key_query("core.fact_carrier_settlements", "settlement_line_id"),
    ),
    "DQ-014": RuleCheck("core.fact_carrier_tenders", _DQ_014),
    "DQ-015": RuleCheck("core.dim_vehicle, core.dim_driver", _DQ_015),
}


def evaluate_rule(conn: Any, rule: DqRule) -> Observation:
    """Run the query of ``rule`` and return its observation.

    A rule without source (DQ-006c) is not queried: ``value`` null and
    ``rows_evaluated = 0``. A freshness rule first lists the ``core`` tables with
    ``ingested_at`` and then checks those of its scope; without tables it is not
    evaluated either.
    """
    check = RULE_CHECKS[rule.rule_id]
    if check.query is None:
        return Observation(rule.rule_id, check.dataset_name, None, 0)
    query: sql.Composable = check.query
    with conn.cursor() as cur:
        if check.freshness is not None:
            cur.execute(check.query)
            names = [str(row[0]) for row in cur.fetchall()]
            tables = split_freshness_tables(names, check.freshness)
            if not tables:
                return Observation(rule.rule_id, check.dataset_name, None, 0)
            query = freshness_query(tables, check.freshness.slo_minutes)
        cur.execute(query)
        row = cur.fetchone()
    value, rows = row if row is not None else (None, 0)
    rows_evaluated = int(rows or 0)
    observed = _decimal(value) if rows_evaluated > 0 else None
    return Observation(rule.rule_id, check.dataset_name, observed, rows_evaluated)


# --- Scoring --------------------------------------------------------------------------


def rule_met(rule: DqRule, observation: Observation) -> bool | None:
    """Whether the observation meets the threshold; ``None`` if not evaluated.

    Percentages are met with ``value >= threshold_value`` and counts with
    ``value <= threshold_value``. A rule without threshold is not evaluated.
    """
    if rule.threshold_value is None or observation.rows_evaluated <= 0 or observation.value is None:
        return None
    if rule.threshold_unit == UNIT_COUNT:
        return observation.value <= rule.threshold_value
    return observation.value >= rule.threshold_value


def evaluate_rules(
    conn: Any,
    rules: Mapping[str, DqRule],
    evaluator: Callable[[Any, DqRule], Observation] = evaluate_rule,
) -> list[RuleOutcome]:
    """Evaluate every registered rule, in :data:`RULE_IDS` order."""
    outcomes = []
    for rule_id in RULE_IDS:
        rule = rules[rule_id]
        observation = evaluator(conn, rule)
        outcomes.append(RuleOutcome(rule, observation, rule_met(rule, observation)))
    return outcomes


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(SCORE_QUANTUM, rounding=ROUND_HALF_UP)


def component_scores(outcomes: Iterable[RuleOutcome]) -> dict[str, Decimal | None]:
    """Mean points of the evaluated rules of each component; ``None`` without rules."""
    points: dict[str, list[Decimal]] = {component: [] for component in SCORE_WEIGHTS}
    for outcome in outcomes:
        component = outcome.rule.score_component
        if component is None or outcome.points is None:
            continue
        points[component].append(outcome.points)
    return {
        component: _quantize(sum(values, Decimal(0)) / len(values)) if values else None
        for component, values in points.items()
    }


def dq_score(components: Mapping[str, Decimal | None]) -> Decimal | None:
    """Weighted DQ Score of ``docs/06_quality_rules.md`` §5; ``None`` if a component is missing."""
    if any(components.get(component) is None for component in SCORE_WEIGHTS):
        return None
    total = sum(
        (weight * components[component] for component, weight in SCORE_WEIGHTS.items()),
        Decimal(0),
    )
    return _quantize(total)


def scored_rows(outcomes: Iterable[RuleOutcome]) -> int:
    """Units evaluated by the rules that enter the score."""
    return sum(
        o.observation.rows_evaluated
        for o in outcomes
        if o.rule.score_component is not None and o.evaluated
    )


# --- Rows -----------------------------------------------------------------------------


def result_rows(
    run_id: str,
    outcomes: Iterable[RuleOutcome],
    measured_on: date,
    created_at: datetime,
) -> list[dict[str, Any]]:
    """One ``meta.dq_results`` row per rule, with its component and observed value."""
    return [
        {
            "run_id": run_id,
            "rule_id": o.rule.rule_id,
            "dataset_name": o.observation.dataset_name,
            "component": o.rule.score_component,
            "value": o.observation.value,
            "rows_evaluated": o.observation.rows_evaluated,
            "measured_on": measured_on,
            "artifact": ARTIFACT,
            "created_at": created_at,
        }
        for o in outcomes
    ]


def scorecard_row(
    run_id: str,
    score: Decimal | None,
    rows_evaluated: int,
    measured_on: date,
    created_at: datetime,
) -> dict[str, Any]:
    """The scorecard row of ``meta.dq_results`` (``rule_id = 'scorecard'``)."""
    return {
        "run_id": run_id,
        "rule_id": SCORECARD_RULE_ID,
        "dataset_name": SCORECARD_DATASET,
        "component": None,
        "value": score,
        "rows_evaluated": rows_evaluated,
        "measured_on": measured_on,
        "artifact": ARTIFACT,
        "created_at": created_at,
    }


def _display(value: Decimal | None) -> str:
    """Observed value with four decimals for messages; the stored value is not rounded."""
    return "nulo" if value is None else format(_quantize(value), "f")


def alert_id(run_id: str, rule_id: str, dataset_name: str) -> str:
    """Deterministic alert key: rerunning the same run updates its alerts."""
    return f"{run_id}:{rule_id}:{dataset_name}"


def alert_rows(
    run_id: str, outcomes: Iterable[RuleOutcome], created_at: datetime
) -> list[dict[str, Any]]:
    """One ``meta.dq_alerts`` row per failed rule; ``notified_at`` is left for the callback."""
    rows = []
    for o in outcomes:
        if o.met is not False:
            continue
        rule, observation = o.rule, o.observation
        rows.append(
            {
                "alert_id": alert_id(run_id, rule.rule_id, observation.dataset_name),
                "run_id": run_id,
                "rule_id": rule.rule_id,
                "dataset_name": observation.dataset_name,
                "observed_value": observation.value,
                "threshold": rule.threshold,
                "severity": rule.severity,
                "action": rule.action,
                "message": (
                    f"{rule.rule_id} incumple el umbral {rule.threshold} en "
                    f"{observation.dataset_name}: valor observado {_display(observation.value)} "
                    f"({observation.rows_evaluated} evaluadas); acción {rule.action}"
                ),
                "created_at": created_at,
                "notified_at": None,
            }
        )
    return rows


def blocking_failures(outcomes: Iterable[RuleOutcome]) -> list[str]:
    """Rule ids that failed and have ``blocks_pipeline``."""
    return [o.rule.rule_id for o in outcomes if o.is_blocking_failure]


# --- Run ------------------------------------------------------------------------------


def run_quality(
    conn: Any,
    run_id: str,
    measured_on: date | None = None,
    schema: str = META_SCHEMA,
    evaluator: Callable[[Any, DqRule], Observation] = evaluate_rule,
    commit: bool = True,
) -> QualityReport:
    """Register, evaluate and persist the 17 rules, the scorecard and the alerts.

    Results and alerts are written in one transaction and, with ``commit``,
    committed before raising :class:`DqBlockingError` when a rule with
    ``blocks_pipeline`` failed. The tables must exist
    (:func:`nexora.governance.schema.ensure_tables`). ``commit=False`` leaves
    the commit to the caller (for example, inside an outer transaction).
    """
    now = datetime.now(UTC)
    day = measured_on or now.date()
    rules = fetch_rules(conn, schema)
    outcomes = evaluate_rules(conn, rules, evaluator)
    components = component_scores(outcomes)
    score = dq_score(components)
    rows_evaluated = scored_rows(outcomes)
    results = result_rows(run_id, outcomes, day, now)
    results.append(scorecard_row(run_id, score, rows_evaluated, day, now))
    alerts = alert_rows(run_id, outcomes, now)

    with conn.transaction():
        upsert_rows(conn, DQ_RESULTS, results, schema)
        upsert_rows(conn, DQ_ALERTS, alerts, schema)
    if commit:
        conn.commit()

    for alert in alerts:
        LOGGER.warning("DQ_ALERT %s", alert["message"])
    LOGGER.info(
        "DQ Score %s (%s filas evaluadas, %s) en %s; componentes %s",
        score,
        rows_evaluated,
        day.isoformat(),
        run_id,
        {component: str(value) for component, value in components.items()},
    )
    report = QualityReport(
        run_id=run_id,
        measured_on=day,
        outcomes=tuple(outcomes),
        components=components,
        score=score,
        rows_evaluated=rows_evaluated,
        alerts=tuple(alerts),
    )
    blocking = report.blocking_rule_ids
    if blocking:
        raise DqBlockingError(run_id, blocking)
    return report
