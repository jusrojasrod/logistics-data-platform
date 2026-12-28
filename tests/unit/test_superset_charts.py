"""Pruebas de los gráficos de Superset versionados, leídos como texto."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

CHARTS = sorted(
    (Path(__file__).resolve().parents[2] / "dashboards" / "superset" / "charts").glob("*.yaml")
)


def _groupby(text: str) -> list[str]:
    """Columnas de ``groupby``, en línea (``[a, b]``) o como lista de YAML."""
    match = re.search(r"^  groupby:(.*)\n((?:  +- .*\n)*)", text, re.M)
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
