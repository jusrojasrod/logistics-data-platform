"""Pruebas de los datos de la historia, con el resultado real de las consultas y sin base."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Iterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from scripts.rehearsal import story

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "story_rows.json"
SERVICE_MONTHS = 24
COST_MONTHS = 21

Rows = dict[str, list[dict[str, Any]]]


@pytest.fixture
def rows() -> Rows:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _label(query: str) -> str:
    message = story.MESSAGES[query]
    return f"{message} y titular principal" if message in ("M1", "M3") else message


def _values(item: Any) -> Iterator[Any]:
    if isinstance(item, dict):
        for value in item.values():
            yield from _values(value)
    elif isinstance(item, list):
        for value in item:
            yield from _values(value)
    else:
        yield item


def test_queries_read_only_core_and_marts() -> None:
    assert len(story.QUERIES) == 7
    for name, statement in story.QUERIES.items():
        text = re.sub(r"extract\(\w+ from", "", statement)
        sources = re.findall(r"\b(?:from|join)\s+([\w.]+)", text)
        steps = set(re.findall(r"(\w+) as \(\n", text))
        tables = [source for source in sources if source not in steps]
        assert tables, name
        assert all(re.fullmatch(r"(core|marts)\.\w+", table) for table in tables), name
        assert not re.search(r"\b(insert|update|delete|create|drop|grant)\b|;", text), name


def test_fetch_runs_every_query_in_the_warehouse(rows: Rows) -> None:
    calls = []

    def run_query(database: str, statement: str) -> list[dict[str, Any]]:
        calls.append(database)
        return rows[next(name for name, text in story.QUERIES.items() if text == statement)]

    assert story.fetch(run_query) == rows
    assert calls == ["nexora"] * 7


@pytest.mark.parametrize(
    ("value", "digits", "expected"),
    [
        ("5.4487", 1, "5,4"),
        ("-5.4487", 1, "−5,4"),
        ("0.05", 1, "0,1"),
        ("-0.05", 1, "−0,1"),
        ("-0.001", 1, "0,0"),
        ("99.9", 0, "100"),
        ("2114614.04", 0, "2\u00a0114\u00a0614"),
        ("2114614.04", 2, "2\u00a0114\u00a0614,04"),
        ("0", 2, "0,00"),
    ],
)
def test_figure_rounds_once(value: str, digits: int, expected: str) -> None:
    assert story.figure(Fraction(value), digits) == expected


def test_facts_match_the_known_figures(rows: Rows) -> None:
    block, problems = story.build(rows)
    assert problems == []
    facts = story.facts(block)
    assert story.figure(100 * facts.otif, 2) == "71,01"
    assert facts.unmet == 14328
    assert story.figure(100 * facts.late_share, 2) == "55,79"
    assert story.figure(facts.late_median_hours, 1) == "12,0"
    assert story.figure(100 * facts.service_drop, 2) == "5,45"
    assert story.figure(100 * facts.service_drop, 1) == "5,4"
    assert story.figure(100 * facts.cost_gap, 2) == "38,79"
    assert story.figure(100 * facts.service_gap, 1) == "0,6"
    assert story.figure(facts.cost_per_shipment, 2) == "2\u00a0114\u00a0614,04"
    assert facts.cost_shipments == 42214
    januaries = [
        [story.figure(100 * value, 2) for value in (item.jump, item.jump_by_pickup)]
        for item in facts.januaries.values()
    ]
    assert januaries == [["22,23", "0,43"], ["25,07", "−2,07"]]
    assert [story.figure(100 * item.from_december, 2) for item in facts.januaries.values()] == [
        "65,57",
        "69,11",
    ]


def test_block_keeps_what_the_checks_need(rows: Rows) -> None:
    block, _ = story.build(rows)
    assert len(block["sources"]) == SERVICE_MONTHS
    assert block["sources"][-1] == {
        "month": "2026-11-01",
        "closed": 503,
        "otif": 368,
        "mart_closed": 503,
        "mart_otif": 368,
    }
    messages = block["messages"]
    assert list(messages) == ["M1", "M2", "M3", "M4"]
    assert messages["M2"]["period"] == ["2024-12", "2026-10"]
    assert messages["M2"]["rows"] == {"closed": 48929}
    assert [row["tariff"] for row in messages["M3"]["series"]] == ["low", "middle", "high"]
    assert messages["M3"]["rows"] == {"closed": 24588, "settled": 22311}
    assert messages["M4"]["rows"] == {"shipments": 42214, "without_cost": 1606}
    series = messages["M4"]["series"]
    assert len(series) == COST_MONTHS
    assert all(
        {"picked_up", "with_cost", "mart_cost", "cost_by_date"} <= set(row) for row in series
    )


def test_block_is_exact_and_survives_json(rows: Rows) -> None:
    block, _ = story.build(rows)
    assert not [value for value in _values(block) if isinstance(value, float)]
    saved = json.loads(json.dumps(block))
    assert saved == block
    assert story.facts(saved) == story.facts(block)


def test_facts_follow_the_data(rows: Rows) -> None:
    before = story.facts(story.build(rows)[0])
    rows["period"][0]["otif"] -= 1000
    rows["cost_months"][0]["mart_cost"] = "1.10"
    after = story.facts(story.build(rows)[0])
    assert after.unmet == before.unmet + 1000
    assert after.cost_per_shipment < before.cost_per_shipment


@pytest.mark.parametrize("name", list(story.QUERIES))
def test_build_reports_a_query_without_rows(rows: Rows, name: str) -> None:
    rows[name] = []
    block, problems = story.build(rows)
    assert block == {}
    assert problems == [f"{_label(name)} {name}: sin filas"]


@pytest.mark.parametrize("name", list(story.QUERIES))
def test_build_reports_any_null(rows: Rows, name: str) -> None:
    for column in rows[name][0]:
        changed = copy.deepcopy(rows)
        changed[name][0][column] = None
        block, problems = story.build(changed)
        assert block == {}
        assert problems == [f"{_label(name)} {name}: {column} sin dato"]


def _drop_month(rows: Rows) -> None:
    del rows["cost_months"][5]


def _drop_mart_month(rows: Rows) -> None:
    del rows["service_mart"][0]


def _repeat_tariff(rows: Rows) -> None:
    rows["tariff_groups"].append(dict(rows["tariff_groups"][0]))


def _drop_january(rows: Rows) -> None:
    del rows["january_settled"][1]


def _no_kilometres(rows: Rows) -> None:
    rows["tariff_groups"][0]["settled_km"] = "0"


def _all_met(rows: Rows) -> None:
    rows["period"][0]["otif"] = rows["period"][0]["closed"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_drop_month, "M4 cost_months: no cuadra 2025-06-01"),
        (_drop_mart_month, "M2 service_mart: no cuadra 2024-12-01"),
        (_repeat_tariff, "M3 y titular principal tariff_groups: no cuadra filas repetidas"),
        (_drop_january, "M4 january_settled: no cuadra 2026-01-01"),
        (
            _no_kilometres,
            "M3 y titular principal tariff_groups: settled_km es 0; se espera más de 0",
        ),
        (_all_met, "M1 y titular principal period: sin incumplimientos que explicar"),
    ],
)
def test_build_reports_incomplete_data(
    rows: Rows, change: Callable[[Rows], None], expected: str
) -> None:
    change(rows)
    assert story.build(rows) == ({}, [expected])


# --- Condiciones ----------------------------------------------------------------------

Block = dict[str, Any]
Change = Callable[[Block], None]
IDS = (
    "period",
    "sources",
    "unmet_share",
    "late_share",
    "reasons_total",
    "low_months",
    "gap",
    "december_peak",
    "cost_gap",
    "service_interval",
    "similar_distance",
    "january_jump",
    "january_by_pickup",
    "from_december",
    "fewer_pickups",
    "coverage",
)


@pytest.fixture
def block(rows: Rows) -> Block:
    built, problems = story.build(rows)
    assert problems == []
    return built


def _failed(problems: list[str]) -> list[str]:
    """Identificadores de las condiciones que fallan."""
    return [
        re.match(r"(?:Todos los mensajes|M\d(?: y titular principal)?) (\w+): ", p)[1]
        for p in problems
    ]


def _run(block: Block, name: str) -> tuple[str, str, bool]:
    return story.CONDITIONS[name][1](block)


def _series(block: Block, message: str, month: str) -> dict[str, Any]:
    return next(row for row in block["messages"][message]["series"] if row["month"] == month)


def _set_period(first: str, last: str) -> Change:
    def change(block: Block) -> None:
        block["period"].update(first_day=first, last_day=last)

    return change


def _set_unmet(unmet: int, closed: int = 10000) -> Change:
    def change(block: Block) -> None:
        block["period"].update(closed=closed, otif=closed - unmet)

    return change


def _set_late(late: int) -> Change:
    def change(block: Block) -> None:
        block["period"].update(closed=20000, otif=10000)
        block["messages"]["M1"]["values"]["late"] = late

    return change


def _add_reason(number: int) -> Change:
    def change(block: Block) -> None:
        block["messages"]["M1"]["values"]["no_promise"] += number

    return change


def _set_low_month(otif: int) -> Change:
    """Abril de 2025 frente a un mínimo del resto de exactamente 70 %."""

    def change(block: Block) -> None:
        _series(block, "M2", "2026-01-01").update(closed=1000, otif=700)
        _series(block, "M2", "2025-04-01").update(closed=1000, otif=otif)

    return change


def _set_gap(points: str) -> Change:
    def change(block: Block) -> None:
        for row in block["messages"]["M2"]["series"]:
            low = int(row["month"][5:7]) in (4, 5, 10, 11)
            row.update(closed=10000, otif=7000 - int(Fraction(points) * 100) * low)

    return change


def _set_december(month: str, shipments: int) -> Change:
    def change(block: Block) -> None:
        _series(block, "M2", month)["shipments"] = shipments

    return change


def _drop_december(block: Block) -> None:
    del block["messages"]["M2"]["series"][0]


def _tariff(block: Block, name: str) -> dict[str, Any]:
    return next(row for row in block["messages"]["M3"]["series"] if row["tariff"] == name)


def _set_cost_gap(cost: str) -> Change:
    def change(block: Block) -> None:
        _tariff(block, "low").update(cost="1000", settled_km="1")
        _tariff(block, "high").update(cost=cost, settled_km="1")

    return change


def _set_service(low: int, high: int, closed: int) -> Change:
    def change(block: Block) -> None:
        _tariff(block, "low").update(closed=closed, otif=low)
        _tariff(block, "high").update(closed=closed, otif=high)

    return change


def _set_distance(kilometres: str) -> Change:
    def change(block: Block) -> None:
        for row in block["messages"]["M3"]["series"]:
            row.update(closed=100, closed_km="10000")
        _tariff(block, "middle")["closed_km"] = kilometres

    return change


def _set_january(year: int, column: str, value: str) -> Change:
    """Todos los meses cuestan 1000 por envío, salvo el enero indicado."""

    def change(block: Block) -> None:
        for row in block["messages"]["M4"]["series"]:
            row.update(shipments=1, with_cost=1, mart_cost="1000", cost_by_pickup="1000")
            if row["month"][5:7] == "01":
                row["mart_cost"] = "1200"
        _series(block, "M4", f"{year}-01-01")[column] = value

    return change


def _set_from_december(index: int, value: str) -> Change:
    def change(block: Block) -> None:
        block["messages"]["M4"]["values"]["january"][index].update(
            amount="1000", from_december=value
        )

    return change


def _set_pickups(year: int, difference: int) -> Change:
    def change(block: Block) -> None:
        december = _series(block, "M2", f"{year - 1}-12-01")["shipments"]
        _series(block, "M4", f"{year}-01-01")["picked_up"] = december + difference

    return change


def _set_coverage(with_cost: int) -> Change:
    def change(block: Block) -> None:
        # ``shipments`` no cambia: cuenta también envíos que solo tienen factura.
        _series(block, "M4", "2025-08-01").update(picked_up=1000, with_cost=with_cost)

    return change


def _change_source(name: str) -> Change:
    def change(block: Block) -> None:
        block["sources"][3][name] += 1

    return change


def _change_cost(block: Block) -> None:
    block["messages"]["M4"]["series"][4]["cost_by_date"] += "1"


def _change_series(block: Block) -> None:
    block["messages"]["M2"]["series"][4]["otif"] -= 1


def _drop_source(block: Block) -> None:
    del block["sources"][-1]


def _drop_cost(block: Block) -> None:
    del block["messages"]["M4"]["series"][-1]


def _same(block: Block) -> None:
    return None


# Identificador, cambio y si se cumple. En cada límite, el último valor que vale y el primero
# que no.
CASES: tuple[tuple[str, Change, bool], ...] = (
    ("period", _same, True),
    ("period", _set_period("2024-12-01", "2026-09-30"), True),
    ("period", _set_period("2024-12-01", "2026-09-29"), False),
    ("period", _set_period("2024-12-01", "2026-11-29"), True),
    ("period", _set_period("2024-12-01", "2026-11-30"), False),
    ("period", _set_period("2024-11-15", "2026-10-31"), False),
    ("sources", _same, True),
    ("sources", _change_source("closed"), False),
    ("sources", _change_source("mart_closed"), False),
    ("sources", _change_source("otif"), False),
    ("sources", _change_source("mart_otif"), False),
    ("sources", _change_cost, False),
    ("sources", _change_series, False),
    ("sources", _drop_source, False),
    ("sources", _drop_cost, False),
    ("unmet_share", _set_unmet(2500), True),
    ("unmet_share", _set_unmet(2499), False),
    ("unmet_share", _set_unmet(3499), True),
    ("unmet_share", _set_unmet(3500), False),
    ("late_share", _set_late(5001), True),
    ("late_share", _set_late(5000), False),
    ("reasons_total", _same, True),
    ("reasons_total", _add_reason(1), False),
    ("reasons_total", _add_reason(-1), False),
    ("low_months", _set_low_month(699), True),
    ("low_months", _set_low_month(700), False),
    ("gap", _set_gap("3"), True),
    ("gap", _set_gap("2.99"), False),
    ("december_peak", _set_december("2024-12-01", 2397), True),
    ("december_peak", _set_december("2024-12-01", 2396), False),
    ("december_peak", _set_december("2025-12-01", 2267), True),
    ("december_peak", _set_december("2025-12-01", 2266), False),
    ("december_peak", _drop_december, False),
    ("cost_gap", _set_cost_gap("1200"), True),
    ("cost_gap", _set_cost_gap("1199.99"), False),
    # Con 7300 envíos y un 70 % de cumplimiento, la mitad del intervalo son unos 1,49 puntos.
    ("service_interval", _set_service(5110, 5110, 7300), True),
    ("service_interval", _set_service(5110 + 54, 5110 - 54, 7300), True),
    ("service_interval", _set_service(5110 + 55, 5110 - 55, 7300), False),
    ("service_interval", _set_service(5110 - 54, 5110 + 54, 7300), True),
    ("service_interval", _set_service(5110 - 55, 5110 + 55, 7300), False),
    # Con 2400 y 1700 envíos, pasa del límite por arriba o por abajo sin dejar de incluir el 0.
    ("service_interval", _set_service(1680 + 4, 1680 - 4, 2400), True),
    ("service_interval", _set_service(1680 + 12, 1680 - 12, 2400), False),
    ("service_interval", _set_service(1680 - 12, 1680 + 12, 2400), False),
    ("service_interval", _set_service(1190, 1190, 1700), False),
    ("similar_distance", _set_distance("10499"), True),
    ("similar_distance", _set_distance("10500"), False),
    ("similar_distance", _set_distance("9500"), False),
    ("january_jump", _set_january(2025, "mart_cost", "1150"), True),
    ("january_jump", _set_january(2025, "mart_cost", "1149.99"), False),
    ("january_jump", _set_january(2026, "mart_cost", "1150"), True),
    ("january_jump", _set_january(2026, "mart_cost", "1149.99"), False),
    ("january_by_pickup", _set_january(2025, "cost_by_pickup", "1049.99"), True),
    ("january_by_pickup", _set_january(2025, "cost_by_pickup", "1050"), False),
    ("january_by_pickup", _set_january(2025, "cost_by_pickup", "950.01"), True),
    ("january_by_pickup", _set_january(2025, "cost_by_pickup", "950"), False),
    ("january_by_pickup", _set_january(2026, "cost_by_pickup", "1049.99"), True),
    ("january_by_pickup", _set_january(2026, "cost_by_pickup", "1050"), False),
    ("january_by_pickup", _set_january(2026, "cost_by_pickup", "950.01"), True),
    ("january_by_pickup", _set_january(2026, "cost_by_pickup", "950"), False),
    ("from_december", _set_from_december(0, "500.01"), True),
    ("from_december", _set_from_december(0, "500"), False),
    ("from_december", _set_from_december(1, "500.01"), True),
    ("from_december", _set_from_december(1, "500"), False),
    ("fewer_pickups", _set_pickups(2025, -1), True),
    ("fewer_pickups", _set_pickups(2025, 0), False),
    ("fewer_pickups", _set_pickups(2026, -1), True),
    ("fewer_pickups", _set_pickups(2026, 0), False),
    ("coverage", _set_coverage(900), True),
    ("coverage", _set_coverage(899), False),
)


def test_every_condition_has_both_cases() -> None:
    assert tuple(story.CONDITIONS) == IDS
    assert len(IDS) == 16
    for expected in (True, False):
        assert {name for name, _, ok in CASES if ok is expected} == set(IDS)


@pytest.mark.parametrize(("name", "change", "ok"), CASES)
def test_condition_at_its_limit(block: Block, name: str, change: Change, ok: bool) -> None:
    change(block)
    value, limit, result = _run(block, name)
    assert result is ok
    assert value
    assert limit
    message = story.CONDITIONS[name][0]
    label = f"{message} y titular principal" if message in ("M1", "M3") else message
    assert (f"{label} {name}: {value}; se espera {limit}" in story.verdict(block)) is not ok


def _clear(*path: str) -> Change:
    def change(block: Block) -> None:
        target = block
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = {} if isinstance(target[path[-1]], dict) else []

    return change


NO_DATA: dict[str, Change] = {
    "period": _clear("period"),
    "sources": _clear("sources"),
    "unmet_share": _clear("period"),
    "late_share": _clear("messages", "M1", "values"),
    "reasons_total": _clear("messages", "M1", "values"),
    "low_months": _clear("messages", "M2", "series"),
    "gap": _clear("messages", "M2", "series"),
    "december_peak": _clear("messages", "M2", "series"),
    "cost_gap": _clear("messages", "M3", "series"),
    "service_interval": _clear("messages", "M3", "series"),
    "similar_distance": _clear("messages", "M3", "series"),
    "january_jump": _clear("messages", "M4", "series"),
    "january_by_pickup": _clear("messages", "M4", "series"),
    "from_december": _clear("messages", "M4", "values", "january"),
    "fewer_pickups": _clear("messages", "M4", "series"),
    "coverage": _clear("messages", "M4", "series"),
}


def test_every_condition_is_tried_without_data() -> None:
    assert tuple(NO_DATA) == IDS


@pytest.mark.parametrize("name", IDS)
def test_condition_without_data_fails(block: Block, name: str) -> None:
    NO_DATA[name](block)
    assert name in _failed(story.verdict(block))


def test_verdict_of_an_empty_or_null_block_lists_everything(block: Block) -> None:
    assert _failed(story.verdict({})) == list(IDS)
    block["messages"] = {name: None for name in block["messages"]}
    assert _failed(story.verdict(block)) == list(IDS[1:])


def test_the_study_meets_every_condition(block: Block) -> None:
    saved = [block, *block["messages"].values()]
    found = [item for part in saved for item in part["checks"]]
    assert [item["id"] for item in found] == list(IDS)
    assert all(item["ok"] is True and set(item) == {"id", "value", "limit", "ok"} for item in found)
    values = {item["id"]: item["value"] for item in found}
    assert values["period"] == "23 meses y 9 días de datos; noviembres completos: 1"
    assert values["low_months"] == (
        "2025-04 cumple 68,03 % y el menor del resto es 70,83 % (2026-01)"
    )
    assert values["service_interval"] == "diferencia de 0,59 puntos, de −0,88 a 2,05"
    assert values["similar_distance"] == "1,16 % entre grupos"
    assert values["coverage"] == "94,50 % de los envíos de 2025-05 tiene costo"
    assert story.verdict(json.loads(json.dumps(block))) == []


@pytest.mark.parametrize("change", [_change_source("otif"), _change_cost])
def test_verdict_does_not_trust_the_saved_result(block: Block, change: Change) -> None:
    change(block)
    assert all(item["ok"] for item in block["checks"])
    assert _failed(story.verdict(block)) == ["sources"]


def test_coverage_does_not_use_the_shipments_of_the_mart(rows: Rows) -> None:
    rows["cost_months"][0]["with_cost"] = 1000
    built, problems = story.build(rows)
    assert _series(built, "M4", "2025-01-01")["shipments"] == 1566
    assert "coverage" in _failed(problems)


def test_the_main_headline_falls_with_m1_or_m3(rows: Rows) -> None:
    rows["reasons"][0]["late"] -= 1
    rows["reasons"][0]["no_promise"] += 2
    rows["tariff_groups"][0]["cost"] = rows["tariff_groups"][1]["cost"]
    problems = story.build(rows)[1]
    assert _failed(problems) == ["reasons_total", "cost_gap"]
    assert problems[0] == (
        "M1 y titular principal reasons_total: los motivos suman 14329; "
        "se espera 14328 incumplimientos"
    )
    assert problems[1].startswith("M3 y titular principal cost_gap: ")


def test_m2_and_m4_do_not_name_the_main_headline(block: Block) -> None:
    _set_low_month(712)(block)
    _set_coverage(800)(block)
    problems = story.verdict(block)
    assert (
        "M2 low_months: 2025-04 cumple 71,20 % y el menor del resto es 70,00 % (2026-01); "
        + ("se espera por debajo")
        in problems
    )
    assert not [problem for problem in problems if "titular principal" in problem]
