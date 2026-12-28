"""Pruebas de los gráficos de Superset versionados, leídos como texto."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SUPERSET = Path(__file__).resolve().parents[2] / "dashboards" / "superset"
CHARTS = sorted((SUPERSET / "charts").glob("*.yaml"))
DASHBOARDS = sorted((SUPERSET / "dashboards").glob("*.yaml"))

TOP_CHARTS = ("otif_by_customer", "otif_by_route")
# Métricas de los gráficos: un cambio de presentación no debe tocarlas.
CHART_METRICS = {
    "otif_by_customer": ["otif_pct"],
    "otif_by_route": ["otif_pct"],
}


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
    # «Mis envíos» todavía enseña las claves de carrier y ruta.
    assert shown.pop("my_shipments")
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
    assert {name: _list(_chart(name), "metrics") for name in CHART_METRICS} == CHART_METRICS
