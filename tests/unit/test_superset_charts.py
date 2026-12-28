"""Pruebas de los gráficos de Superset versionados, leídos como texto."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SUPERSET = Path(__file__).resolve().parents[2] / "dashboards" / "superset"
CHARTS = sorted((SUPERSET / "charts").glob("*.yaml"))
DASHBOARDS = sorted((SUPERSET / "dashboards").glob("*.yaml"))

TOP_CHARTS = ("otif_by_customer", "otif_by_route")
# Métricas de los gráficos: un cambio de presentación no debe tocarlas.
CHART_METRICS = {
    "billed_revenue_monthly": ["billed_revenue"],
    "carrier_cost_monthly": ["carrier_cost"],
    "own_fleet_cost_monthly": ["own_fleet_cost"],
    "logistics_cost_monthly": ["logistics_cost"],
    "gross_margin_monthly": ["gross_margin"],
    "cost_per_shipment_monthly": ["cost_per_shipment"],
    "gross_margin_pct_monthly": ["gross_margin_pct"],
    "invoice_accuracy_monthly": ["invoice_accuracy_pct"],
    "otif_monthly": ["otif_pct"],
    "otif_by_customer": ["otif_pct"],
    "otif_by_route": ["otif_pct"],
    "otd_monthly": ["otd_pct"],
    "in_full_monthly": ["in_full_pct"],
    "freshness_by_dataset": ["catalog_freshness_minutes"],
    "pipeline_runs_daily": ["runs_ok_count", "runs_failed_count", "runs_total_count"],
}
MONEY_CHARTS = (
    "billed_revenue_monthly",
    "carrier_cost_monthly",
    "own_fleet_cost_monthly",
    "logistics_cost_monthly",
    "gross_margin_monthly",
    "cost_per_shipment_monthly",
)
COMMERCIAL_CHARTS = (*MONEY_CHARTS, "gross_margin_pct_monthly", "invoice_accuracy_monthly")
PERCENT_CHARTS = (
    "gross_margin_pct_monthly",
    "invoice_accuracy_monthly",
    "otif_monthly",
    "otif_by_customer",
    "otif_by_route",
    "otd_monthly",
    "in_full_monthly",
)
FINANCIAL_COUNTS = ("invoice_line_count", "settlement_line_count", "shipment_cost_line_count")


def _chart(name: str) -> str:
    return (SUPERSET / "charts" / f"{name}.yaml").read_text(encoding="utf-8")


def _param(text: str, key: str) -> str | None:
    """Valor simple de un parámetro del gráfico, sin comillas."""
    match = re.search(rf"^  {key}: (.*)$", text, re.M)
    return match and match[1].strip("'\"")


def _groupby(text: str) -> list[str]:
    return _list(text, "groupby")


def _list(text: str, key: str) -> list[str]:
    """Elementos de un parámetro, en línea (``[a, b]``) o como lista de YAML."""
    match = re.search(rf"^  {key}:(.*)\n((?:  +- .*\n)*)", text, re.M)
    if match is None:
        return []
    inline = match[1].strip().strip("[]").split(",")
    listed = re.findall(r"- (.+)", match[2])
    return [value.strip().strip("'\"") for value in (*inline, *listed) if value.strip()]


def _orders(text: str) -> list[list[object]]:
    """Orden de una tabla: cada elemento es un texto JSON ``["columna", ascendente]``."""
    block = re.search(r"^  order_by_cols:\n((?:  - .*\n)+)", text, re.M)
    return (
        [json.loads(item) for item in re.findall(r"^  - '(.*)'$", block[1], re.M)] if block else []
    )


def test_groupby_is_read_in_both_yaml_styles() -> None:
    assert _groupby("params:\n  groupby: [a, 'b']\n") == ["a", "b"]
    assert _groupby('params:\n  groupby:\n  - a\n  - "b"\n  other: 1\n') == ["a", "b"]
    assert _groupby("params:\n  groupby: []\n  metrics:\n  - m\n") == []


def test_there_are_charts_with_axis_and_groupby() -> None:
    texts = [path.read_text(encoding="utf-8") for path in CHARTS]
    assert any(re.search(r"^  x_axis: ", text, re.M) and _groupby(text) for text in texts)


@pytest.mark.parametrize("path", CHARTS, ids=lambda path: path.stem)
def test_axis_is_not_repeated_in_groupby(path: Path) -> None:
    # Superset rechaza la consulta: «Duplicate column/metric labels».
    text = path.read_text(encoding="utf-8")
    axis = re.search(r"^  x_axis: (\S+)$", text, re.M)
    assert axis is None or axis[1].strip("'\"") not in _groupby(text)


def test_charts_do_not_show_hash_keys() -> None:
    shown = {
        path.stem: [_param(text, "x_axis") or "", *_list(text, "all_columns")]
        for path in CHARTS
        for text in [path.read_text(encoding="utf-8")]
    }
    hashed = [name for name, columns in shown.items() if any(c.endswith("_key") for c in columns)]
    assert hashed == []


def test_top_charts_state_their_cut() -> None:
    for name in TOP_CHARTS:
        text = _chart(name)
        assert re.search(r"^slice_name: .*\(20 más altos\)$", text, re.M), name
        assert _param(text, "row_limit") == "20", name
        assert _param(text, "order_desc") == "true", name


def test_top_charts_sort_by_value() -> None:
    for name in TOP_CHARTS:
        text = _chart(name)
        assert _param(text, "x_axis_sort") == "otif_pct", name
        # En horizontal la primera fila se dibuja abajo: ascendente deja la más alta arriba.
        assert _param(text, "orientation") == "horizontal", name
        assert _param(text, "x_axis_sort_asc") == "true", name


def test_dashboard_names_match_charts() -> None:
    names = {}
    for path in CHARTS:
        text = path.read_text(encoding="utf-8")
        uuid = re.search(r"^uuid: (\S+)$", text, re.M)
        name = re.search(r"^slice_name: (.+)$", text, re.M)
        assert uuid and name, path.stem
        names[uuid[1]] = name[1]
    assert len(DASHBOARDS) == 4
    shown = {}
    for path in DASHBOARDS:
        text = path.read_text(encoding="utf-8")
        found = re.findall(r"^ +sliceName: (.+)\n +uuid: (\S+)$", text, re.M)
        assert len(found) == text.count("chartId:"), path.stem
        shown.update({uuid: name for name, uuid in found})
    assert shown == names


def test_chart_metrics_do_not_change() -> None:
    texts = {path.stem: path.read_text(encoding="utf-8") for path in CHARTS}
    with_axis = {
        name: _list(text, "metrics") for name, text in texts.items() if "  x_axis: " in text
    }
    assert with_axis == CHART_METRICS


def test_axis_titles_are_apart_from_the_labels() -> None:
    for name in CHART_METRICS:
        text = _chart(name)
        # En horizontal el título del eje Y va abajo y necesita menos espacio.
        margins = ("15", "35") if name in TOP_CHARTS else ("35", "70")
        assert _param(text, "x_axis_title_margin") == margins[0], name
        assert _param(text, "y_axis_title_margin") == margins[1], name
        assert name not in TOP_CHARTS or _param(text, "x_axis_title") == "", name


def test_amounts_are_shortened_and_percentages_are_not() -> None:
    formats = {name: _param(_chart(name), "y_axis_format") for name in CHART_METRICS}
    assert {name for name, value in formats.items() if value == "SMART_NUMBER"} == set(MONEY_CHARTS)
    assert {name for name, value in formats.items() if value == ".1%"} == set(PERCENT_CHARTS)


def test_commercial_charts_leave_out_series_without_financial_lines() -> None:
    condition = f"SUM({' + '.join(FINANCIAL_COUNTS)}) > 0"
    expected = f"""  - clause: HAVING
    expressionType: SQL
    sqlExpression: {condition}
"""
    filtered = {path.stem for path in CHARTS if "HAVING" in path.read_text(encoding="utf-8")}
    assert filtered == set(COMMERCIAL_CHARTS)
    for name in COMMERCIAL_CHARTS:
        text = _chart(name)
        filters = re.search(r"^  adhoc_filters:\n((?:  - .*\n|    .*\n)+)", text, re.M)
        assert filters and filters[1].count("- clause:") == 2, name
        assert filters[1].endswith(expected), name


def test_having_uses_physical_count_columns() -> None:
    dataset = (SUPERSET / "datasets" / "mart_commercial.yaml").read_text(encoding="utf-8")
    for column in FINANCIAL_COUNTS:
        block = re.search(rf"^- column_name: {column}\n((?:  .*\n)+)", dataset, re.M)
        assert block and "  type: BIGINT\n" in block[1], column
        assert "  expression: null\n" in block[1], column


def test_commercial_note_explains_units_and_unknown() -> None:
    text = (SUPERSET / "dashboards" / "commercial_profitability.yaml").read_text(encoding="utf-8")
    note = re.search(r"^      code: >-\n((?:        .*\n)+)", text, re.M)
    assert note
    words = " ".join(note[1].split())
    assert "k = miles, M = millones y B = miles de millones" in words
    assert "«UNKNOWN»" in words
    # Sin cifras que envejezcan.
    assert not any(character.isdigit() for character in words)
    assert re.search(r"^  GRID_ID:\n    children:\n    - ROW-notes\n", text, re.M)
    assert len(re.findall(r"^ +chartId: \d+$", text, re.M)) == 8


def test_my_shipments_shows_codes_and_the_latest_first() -> None:
    text = _chart("my_shipments")
    # La comprobación de accesos busca el gráfico por este nombre.
    assert text.startswith("slice_name: Mis envíos\n")
    columns = _list(text, "all_columns")
    assert {"carrier_id", "route_id"} <= set(columns)
    assert not any(column.endswith("_key") for column in columns)
    assert _orders(text) == [["pickup_date", False]]
    assert _param(text, "row_limit") == "5000"
    description = " ".join(text.split("certified_by:")[0].split())
    assert "Muestra los 5000 envíos más recientes" in description


def test_drift_is_a_table_by_day_and_dataset() -> None:
    text = _chart("pipeline_drift")
    assert text.startswith("slice_name: Drift observado\n")
    assert re.search(r"^viz_type: table$", text, re.M)
    assert _param(text, "query_mode") == "raw"
    assert _list(text, "all_columns") == ["day", "dataset_name", "drift_count_total"]
    assert _orders(text) == [["day", False], ["dataset_name", True]]


def test_table_columns_exist_in_their_dataset() -> None:
    for name, dataset in (
        ("my_shipments", "fact_shipments"),
        ("pipeline_drift", "mart_governance"),
    ):
        text = _chart(name)
        source = (SUPERSET / "datasets" / f"{dataset}.yaml").read_text(encoding="utf-8")
        available = set(re.findall(r"^- column_name: (\S+)$", source, re.M))
        used = {*_list(text, "all_columns"), *(column for column, _ in _orders(text))}
        assert used <= available, name
        uuids = [
            re.search(rf"^{key}: (\S+)$", body, re.M)
            for key, body in (("dataset_uuid", text), ("uuid", source))
        ]
        assert uuids[0] and uuids[1] and uuids[0][1] == uuids[1][1], name


def test_carrier_filter_column_stays_in_the_dataset() -> None:
    source = (SUPERSET / "datasets" / "fact_shipments.yaml").read_text(encoding="utf-8")
    rule = (SUPERSET / "rls" / "carrier_external.yaml").read_text(encoding="utf-8")
    assert "group_key: carrier_key\n" in rule
    assert "- column_name: carrier_key\n" in source
