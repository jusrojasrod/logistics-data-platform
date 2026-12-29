"""Pruebas de los dibujos del README."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

from scripts.rehearsal import charts, readme_charts, story, theme

Block = dict[str, Any]

NAMES = ("cards", "reasons", "service", "tariffs", "costs")
SVG = "{http://www.w3.org/2000/svg}"
# Ancho medio de una letra respecto a su tamaño. Es una estimación: no hay navegador.
LETTER = 0.54


@pytest.fixture(scope="module")
def rows() -> Block:
    return json.loads(readme_charts.ROWS.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def block(rows: Block) -> Block:
    built, problems = story.build(rows)
    assert problems == []
    return built


@pytest.fixture(scope="module")
def files(block: Block) -> dict[str, str]:
    return readme_charts.render(block)


def _named(files: dict[str, str], lang: str, name: str) -> list[str]:
    return [text for path, text in files.items() if path.startswith(f"{lang}/{name}-")]


def _label(svg: str) -> str:
    return ElementTree.fromstring(svg).attrib["aria-label"]


def _figures(text: str) -> str:
    return re.sub(r"\s", " ", text)


def test_versioned_files_are_the_generated_ones(files: dict[str, str]) -> None:
    expected = {
        f"{lang}/{name}-{size}-{mode}.svg"
        for lang in ("es", "en")
        for name in NAMES
        for size in readme_charts.SIZES
        for mode in ("light", "dark")
    }
    assert files.keys() == expected
    assert len(files) == 40
    folder = readme_charts.OUTPUT
    assert {path.relative_to(folder).as_posix() for path in folder.rglob("*.*")} == expected
    for name, content in files.items():
        assert (folder / name).read_bytes() == content.encode("utf-8"), name


def test_every_file_is_valid_and_needs_nothing_external(files: dict[str, str]) -> None:
    for path, content in files.items():
        root = ElementTree.fromstring(content)
        size, mode = path.removesuffix(".svg").split("-")[1:]
        assert root.tag == f"{SVG}svg"
        assert root.attrib["role"] == "img"
        assert root.attrib["width"] == str(readme_charts.SIZES[size])
        assert root.attrib["viewBox"] == f"0 0 {root.attrib['width']} {root.attrib['height']}"
        assert {node.tag.removeprefix(SVG) for node in root.iter()} <= {
            "svg",
            "rect",
            "line",
            "polyline",
            "circle",
            "text",
        }
        assert not re.search(r"href|url\(|style=|class=|<script", content)
        colors = set(re.findall(r'(?:fill|stroke)="(#[^"]+)"', content))
        assert colors <= set(readme_charts.THEMES[mode].values())


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("lang", ["es", "en"])
def test_the_four_files_of_a_drawing_share_their_description(
    files: dict[str, str], block: Block, lang: str, name: str
) -> None:
    labels = {_label(svg) for svg in _named(files, lang, name)}
    assert labels == {readme_charts.alt(block, lang, name)}
    assert "{" not in labels.pop()


def test_themes_only_change_colors(files: dict[str, str]) -> None:
    def without_colors(svg: str) -> str:
        return re.sub(r"#[0-9a-f]{6}", "", svg)

    for path, content in files.items():
        if path.endswith("-light.svg"):
            dark = files[path.replace("-light", "-dark")]
            assert dark != content
            assert without_colors(dark) == without_colors(content)


def test_nothing_leaves_the_drawing(files: dict[str, str]) -> None:
    for path, content in files.items():
        root = ElementTree.fromstring(content)
        width, height = float(root.attrib["width"]), float(root.attrib["height"])
        for node in root.iter(f"{SVG}text"):
            size, x = float(node.attrib["font-size"]), float(node.attrib["x"])
            length = len(node.text or "") * size * LETTER
            start = (
                x - {"start": 0, "middle": length / 2, "end": length}[node.attrib["text-anchor"]]
            )
            assert start >= 0, f"{path}: {node.text}"
            assert start + length <= width, f"{path}: {node.text}"
            assert size <= float(node.attrib["y"]) <= height - 4, f"{path}: {node.text}"
        for node in root.iter(f"{SVG}rect"):
            x, y = float(node.attrib["x"]), float(node.attrib["y"])
            assert x >= 0 and y >= 0, path
            assert x + float(node.attrib["width"]) <= width, path
            assert y + float(node.attrib["height"]) <= height, path


def test_figures_are_the_known_ones(files: dict[str, str]) -> None:
    known = {
        "cards": ("71,0 %", "55,8 %", "5,4", "39 %"),
        "reasons": ("55,8 %", "25,0 %", "18,1 %", "1,1 %"),
        "service": ("67,3 %", "72,7 %"),
        "tariffs": ("3 035", "3 625", "4 213", "71,2 %", "70,9 %", "70,7 %"),
        "costs": ("22,2 %", "25,1 %", "+0,4 %", "−2,1 %"),
    }
    for name, values in known.items():
        for lang in ("es", "en"):
            for svg in _named(files, lang, name):
                label = _figures(_label(svg))
                for value in values:
                    expected = value if lang == "es" else value.replace(",", ".")
                    assert expected in label, f"{lang}/{name}"


# Cambios que mantienen las condiciones de cada hallazgo, con los dibujos a los que afectan.
def _change_reasons(rows: Block) -> None:
    rows["reasons"][0]["late"] += 300
    rows["reasons"][0]["undelivered"] -= 300


def _change_tariffs(rows: Block) -> None:
    group = next(row for row in rows["tariff_groups"] if row["tariff"] == "high")
    group["cost"] = str(float(group["cost"]) * 1.1)


@pytest.mark.parametrize(
    ("change", "names"),
    [(_change_reasons, {"cards", "reasons"}), (_change_tariffs, {"cards", "tariffs"})],
)
def test_a_changed_figure_changes_drawing_and_description(
    rows: Block, files: dict[str, str], change: Any, names: set[str]
) -> None:
    other = copy.deepcopy(rows)
    change(other)
    built, problems = story.build(other)
    assert problems == []
    new = readme_charts.render(built)
    changed = {path for path in files if new[path] != files[path]}
    assert {path.split("/")[1].split("-")[0] for path in changed} == names
    assert len(changed) == 8 * len(names)
    assert all(_label(new[path]) != _label(files[path]) for path in changed)


@pytest.mark.parametrize("share", [0.59, 0.81])
def test_service_outside_its_axis_is_an_error(block: Block, share: float) -> None:
    other = copy.deepcopy(block)
    row = other["messages"]["M2"]["series"][3]
    row["otif"] = round(row["closed"] * share)
    with pytest.raises(charts.ChartError, match=row["month"][:7]):
        readme_charts.render(other)


def test_dark_theme_uses_the_dark_palette() -> None:
    assert readme_charts.THEMES == {"light": theme.PALETTE, "dark": theme.DARK_PALETTE}


# --- Orden ----------------------------------------------------------------------------


@pytest.fixture
def written(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    assert readme_charts.main([], output=tmp_path) == 0
    assert readme_charts.main(["--check"], output=tmp_path) == 0
    capsys.readouterr()
    return tmp_path


def test_check_finds_a_changed_file(written: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = written / "es" / "cards-wide-light.svg"
    path.write_text(path.read_text(encoding="utf-8").replace("71,0", "72,0"), encoding="utf-8")
    before = path.read_bytes()
    assert readme_charts.main(["--check"], output=written) == 1
    assert capsys.readouterr().err == "readme_charts: difiere es/cards-wide-light.svg\n"
    assert path.read_bytes() == before


def test_check_finds_a_missing_file(written: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = written / "en" / "costs-narrow-dark.svg"
    path.unlink()
    assert readme_charts.main(["--check"], output=written) == 1
    assert capsys.readouterr().err == "readme_charts: falta en/costs-narrow-dark.svg\n"
    assert not path.exists()


def test_check_finds_an_extra_file(written: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (written / "es" / "old-wide-light.svg").write_text("<svg/>", encoding="utf-8")
    assert readme_charts.main(["--check"], output=written) == 1
    assert capsys.readouterr().err == "readme_charts: sobra es/old-wide-light.svg\n"


def test_wrong_data_writes_nothing(
    rows: Block, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = copy.deepcopy(rows)
    other["reasons"][0]["late"] += 1
    source, output = tmp_path / "rows.json", tmp_path / "story"
    source.write_text(json.dumps(other), encoding="utf-8")
    assert readme_charts.main([], rows=source, output=output) == 1
    assert "M1" in capsys.readouterr().err
    assert not output.exists()
