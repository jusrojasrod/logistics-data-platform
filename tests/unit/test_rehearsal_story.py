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
    assert problems == [f"{story.MESSAGES[name]} {name}: sin filas"]


@pytest.mark.parametrize("name", list(story.QUERIES))
def test_build_reports_any_null(rows: Rows, name: str) -> None:
    for column in rows[name][0]:
        changed = copy.deepcopy(rows)
        changed[name][0][column] = None
        block, problems = story.build(changed)
        assert block == {}
        assert problems == [f"{story.MESSAGES[name]} {name}: {column} sin dato"]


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
        (_repeat_tariff, "M3 tariff_groups: no cuadra filas repetidas"),
        (_drop_january, "M4 january_settled: no cuadra 2026-01-01"),
        (_no_kilometres, "M3 tariff_groups: settled_km es 0; se espera más de 0"),
        (_all_met, "M1 period: sin incumplimientos que explicar"),
    ],
)
def test_build_reports_incomplete_data(
    rows: Rows, change: Callable[[Rows], None], expected: str
) -> None:
    change(rows)
    assert story.build(rows) == ({}, [expected])
