"""Pruebas de los gráficos de la historia, con el resultado real de las consultas."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

from scripts.rehearsal import charts, story, theme
from scripts.rehearsal.charts import Chart, ChartError

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "story_rows.json"
SVG = "{http://www.w3.org/2000/svg}"
CHARTS: dict[str, Callable[[Any], Chart]] = {
    "M1": charts.reasons,
    "M2": charts.service,
    "M3": charts.tariffs,
    "M4": charts.costs,
}
# Ancho medio de un carácter respecto a su tamaño, por exceso.
CHARACTER = 0.62

Block = dict[str, Any]


@pytest.fixture
def block() -> Block:
    built, problems = story.build(json.loads(FIXTURE.read_text(encoding="utf-8")))
    assert problems == []
    return built


def _drawings(chart: Chart) -> list[tuple[int, ElementTree.Element]]:
    return [
        (width, ElementTree.fromstring(text))
        for width, text in ((charts.WIDE, chart.wide), (charts.NARROW, chart.narrow))
    ]


def _find(root: ElementTree.Element, tag: str) -> list[ElementTree.Element]:
    return list(root.iter(f"{SVG}{tag}"))


def _texts(root: ElementTree.Element) -> list[str]:
    return [item.text or "" for item in _find(root, "text")]


def _bars(root: ElementTree.Element) -> list[tuple[float, float]]:
    """Inicio y longitud de cada barra."""
    bars = []
    for path in _find(root, "path"):
        match = re.match(r"M([\d.]+) [\d.]+h([\d.]+)q([\d.]+) ", path.get("d", ""))
        assert match
        bars.append((float(match[1]), float(match[2]) + float(match[3])))
    return bars


def _cells(chart: Chart) -> list[list[str]]:
    body = chart.table.split("<tbody>")[1]
    return [
        re.findall(r'<(?:th scope="row"|td)>([^<]*)</', row)
        for row in re.findall(r"<tr>(.*?)</tr>", body)
    ]


def _label(chart: Chart) -> str:
    return _drawings(chart)[0][1].get("aria-label", "")


@pytest.mark.parametrize("name", list(CHARTS))
def test_both_widths_are_valid_and_say_the_same(block: Block, name: str) -> None:
    chart = CHARTS[name](block)
    labels = set()
    for width, root in _drawings(chart):
        assert root.tag == f"{SVG}svg"
        assert root.get("viewBox", "").startswith(f"0 0 {width} ")
        assert root.get("class") == ("wide" if width == charts.WIDE else "narrow")
        assert root.get("role") == "img"
        labels.add(root.get("aria-label"))
    assert len(labels) == 1
    assert re.search(r"\d", labels.pop() or "")
    assert chart.svg == chart.wide + chart.narrow
    ElementTree.fromstring(chart.table)
    if chart.legend:
        ElementTree.fromstring(chart.legend)


@pytest.mark.parametrize("name", list(CHARTS))
def test_nothing_starts_or_ends_outside(block: Block, name: str) -> None:
    for width, root in _drawings(CHARTS[name](block)):
        height = float(root.get("viewBox", "").split()[3])
        for text in _find(root, "text"):
            x, y, size = (float(text.get(key, "")) for key in ("x", "y", "font-size"))
            length = CHARACTER * size * len(text.text or "")
            start = (
                x - {"start": 0, "middle": length / 2, "end": length}[text.get("text-anchor", "")]
            )
            assert start >= 0, text.text
            assert start + length <= width, text.text
            assert size <= y <= height, text.text
        for rect in _find(root, "rect"):
            x, y, side, tall = (float(rect.get(k, "")) for k in ("x", "y", "width", "height"))
            assert min(x, y) >= 0
            assert x + side <= width
            assert y + tall <= height
        for dot in _find(root, "circle"):
            x, y, radius = (float(dot.get(key, "")) for key in ("cx", "cy", "r"))
            assert radius <= x <= width - radius
            assert radius <= y <= height - radius
        for line in _find(root, "polyline"):
            for point in line.get("points", "").split():
                x, y = map(float, point.split(","))
                assert 0 <= x <= width
                assert 0 <= y <= height
        for start, length in _bars(root):
            assert 0 <= start < start + length <= width


@pytest.mark.parametrize("name", list(CHARTS))
def test_colors_come_from_the_palette_and_nothing_is_external(block: Block, name: str) -> None:
    chart = CHARTS[name](block)
    content = chart.svg + chart.legend + chart.table
    assert set(re.findall(r"#[0-9a-fA-F]{3,8}\b", content)) <= set(theme.PALETTE.values())
    for forbidden in ("url(", "<image", "<use", "<style", "<script", "href", "foreignObject"):
        assert forbidden not in content


def test_bars_start_at_zero(block: Block) -> None:
    facts = story.facts(block)
    reasons = [
        facts.late_share,
        facts.undelivered_share,
        facts.incomplete_share,
        facts.no_promise_share,
    ]
    for width, root in _drawings(charts.reasons(block)):
        bars = _bars(root)
        assert {start for start, _ in bars} == {0.0}
        scale = (width - 80) / float(max(reasons))
        assert [length for _, length in bars] == pytest.approx(
            [float(share) * scale for share in reasons], abs=0.02
        )
    groups = [facts.tariffs[key] for key in ("low", "middle", "high")]
    for _, root in _drawings(charts.tariffs(block)):
        bars = _bars(root)
        assert len(bars) == 6
        for part, values in (
            (bars[:3], [float(group.cost_per_km) for group in groups]),
            (bars[3:], [float(group.service) for group in groups]),
        ):
            assert len({start for start, _ in part}) == 1
            scale = part[0][1] / values[0]
            assert [length for _, length in part] == pytest.approx(
                [value * scale for value in values], abs=0.03
            )


def test_service_warns_about_its_axis(block: Block) -> None:
    chart = charts.service(block)
    for _, root in _drawings(chart):
        texts = _texts(root)
        assert "El eje empieza en 60 %, no en cero." in texts
        assert [text for text in texts if text.endswith(" %")] == [
            f"{value} %" for value in (60, 65, 70, 75, 80)
        ]
    assert "El eje empieza en 60" in _label(chart)


@pytest.mark.parametrize("otif", [599, 801])
def test_service_rejects_a_month_outside_its_axis(block: Block, otif: int) -> None:
    block["messages"]["M2"]["series"][6].update(closed=1000, otif=otif)
    with pytest.raises(ChartError, match=r"M2: fuera del eje de 60 a 80 %: 2025-06 \("):
        charts.service(block)


@pytest.mark.parametrize("otif", [600, 800])
def test_service_accepts_the_ends_of_its_axis(block: Block, otif: int) -> None:
    block["messages"]["M2"]["series"][6].update(closed=1000, otif=otif)
    charts.service(block)


def test_service_marks_the_four_months_without_relying_on_color(block: Block) -> None:
    chart = charts.service(block)
    for _, root in _drawings(chart):
        sizes = {
            (dot.find(f"{SVG}title").text or "")[:3]: dot.get("r")  # type: ignore[union-attr]
            for dot in _find(root, "circle")
        }
        assert {month for month, size in sizes.items() if size == "5.5"} == {
            "abr",
            "may",
            "oct",
            "nov",
        }
        assert [text for text in _texts(root) if text in ("abr–may", "oct–nov", "oct")] == [
            "abr–may",
            "oct–nov",
            "abr–may",
            "oct",
        ]
        assert len([rect for rect in _find(root, "rect") if rect.get("class") == "band"]) == 4
    assert "Abril, mayo, octubre y noviembre" in chart.legend


def test_cost_lines_differ_in_stroke_and_point(block: Block) -> None:
    chart = charts.costs(block)
    months = len(block["messages"]["M4"]["series"])
    for _, root in _drawings(chart):
        by_date, by_pickup = _find(root, "polyline")
        assert by_date.get("stroke-dasharray") is None
        assert by_pickup.get("stroke-dasharray") == charts.DASH
        assert by_date.get("stroke") != by_pickup.get("stroke")
        assert {dot.get("fill") for dot in _find(root, "circle")} == {by_date.get("stroke")}
        assert {point.get("fill") for point in _find(root, "rect")} == {by_pickup.get("stroke")}
        assert len(_find(root, "circle")) == len(_find(root, "rect")) == months
        assert "0" in _texts(root)
    # La leyenda enseña el mismo trazo y el mismo punto.
    first, second = re.findall(r"<span>(.*?)</span>", chart.legend)
    assert "<circle" in first and "dasharray" not in first and charts.BY_DATE in first
    assert "<rect" in second and charts.DASH in second and charts.BY_PICKUP in second


def test_cost_axis_grows_with_the_data(block: Block) -> None:
    assert "4" not in _texts(_drawings(charts.costs(block))[0][1])
    block["messages"]["M4"]["series"][0].update(shipments=1, mart_cost="3000000")
    assert "4" in _texts(_drawings(charts.costs(block))[0][1])


@pytest.mark.parametrize(
    ("name", "rows", "columns"), [("M1", 4, 3), ("M2", 23, 3), ("M3", 3, 5), ("M4", 21, 3)]
)
def test_table_has_every_row_and_scopes(block: Block, name: str, rows: int, columns: int) -> None:
    chart = CHARTS[name](block)
    cells = _cells(chart)
    series = block["messages"][name]["series"]
    assert len(cells) == rows == (len(series) or 4)
    assert {len(row) for row in cells} == {columns}
    assert all(all(row) for row in cells)
    assert chart.table.count('scope="col"') == columns
    assert chart.table.count('scope="row"') == rows
    assert "<th>" not in chart.table
    if name in ("M2", "M4"):
        assert [row[0] for row in cells] == [charts.month_name(row["month"]) for row in series]


def _more_late(block: Block) -> None:
    block["messages"]["M1"]["values"]["late"] += 500


def _worse_months(block: Block) -> None:
    for row in block["messages"]["M2"]["series"]:
        row["otif"] -= 40


def _dearer(block: Block) -> None:
    block["messages"]["M3"]["series"][2]["cost"] = "30000000000"


def _cheaper(block: Block) -> None:
    for row in block["messages"]["M4"]["series"]:
        row.update(cost_by_pickup="1000000000", mart_cost="1100000000")


@pytest.mark.parametrize(
    ("name", "change"),
    [("M1", _more_late), ("M2", _worse_months), ("M3", _dearer), ("M4", _cheaper)],
)
def test_everything_follows_the_data(
    block: Block, name: str, change: Callable[[Block], None]
) -> None:
    before = CHARTS[name](block)
    change(block)
    after = CHARTS[name](block)
    assert _label(after) != _label(before)
    assert after.table != before.table
    assert after.wide != before.wide
    assert after.narrow != before.narrow


def test_labels_carry_the_known_figures(block: Block) -> None:
    labels = {name: _label(draw(block)).replace("\u00a0", " ") for name, draw in CHARTS.items()}
    assert "entregado tarde, 55,8 %; no entregado, 25,0 %" in labels["M1"]
    assert "noviembre: 67,3 %. Resto de meses: 72,7 %." in labels["M2"]
    assert "9 más baratos, 3 035; 12 intermedios, 3 625; 9 más caros, 4 213" in labels["M3"]
    assert "2,57 en ene 2025, 2,63 en ene 2026" in labels["M4"]
    assert "de ene 2025 a sep 2026" in labels["M4"]
