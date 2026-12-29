"""Pruebas de la paleta y del estilo base de las páginas del ensayo."""

from __future__ import annotations

import re

import pytest

from scripts.rehearsal import theme

HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")


@pytest.mark.parametrize(("color", "background", "minimum"), theme.CONTRAST_PAIRS)
def test_every_pair_has_enough_contrast(color: str, background: str, minimum: float) -> None:
    assert minimum in (4.5, 3.0)
    assert theme.contrast(theme.PALETTE[color], theme.PALETTE[background]) >= minimum


# Las parejas que también existen en el tema oscuro: las que usan los dibujos del README.
DARK_PAIRS = [
    pair for pair in theme.CONTRAST_PAIRS if {pair[0], pair[1]} <= theme.DARK_PALETTE.keys()
]


@pytest.mark.parametrize("palette", [theme.PALETTE, theme.DARK_PALETTE], ids=["light", "dark"])
@pytest.mark.parametrize(("color", "background", "minimum"), DARK_PAIRS)
def test_chart_pairs_have_enough_contrast_in_both_themes(
    palette: dict[str, str], color: str, background: str, minimum: float
) -> None:
    assert theme.contrast(palette[color], palette[background]) >= minimum


def test_dark_palette_stays_out_of_the_pages() -> None:
    assert len(DARK_PAIRS) == 9
    assert theme.DARK_PALETTE.keys() <= theme.PALETTE.keys()
    for color in theme.DARK_PALETTE.values():
        assert re.fullmatch(r"#[0-9a-f]{6}", color)
        assert color not in theme.STYLE


def test_contrast_follows_the_standard() -> None:
    assert theme.contrast("#000000", "#ffffff") == pytest.approx(21)
    assert theme.contrast("#ffffff", "#ffffff") == pytest.approx(1)
    # Gris de referencia: es el más claro que sirve como texto sobre blanco.
    assert theme.contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.005)
    assert theme.contrast("#777777", "#ffffff") < theme.TEXT_CONTRAST


def test_corrected_colors_replace_the_ones_that_failed() -> None:
    palette = theme.PALETTE
    # Como texto sobre la franja, el naranja de los puntos no llega.
    assert palette["orange"] == "#c2501a"
    assert palette["band"] == "#fbeee6"
    assert theme.contrast("#c2501a", "#fbeee6") < theme.TEXT_CONTRAST
    assert ("orange", "band", theme.TEXT_CONTRAST) not in theme.CONTRAST_PAIRS
    assert theme.contrast(palette["orange-text"], palette["band"]) == pytest.approx(5.32, abs=0.005)
    # El foco azul tampoco se ve sobre la cabecera: ahí es blanco.
    assert theme.contrast(palette["blue"], palette["navy"]) < theme.GRAPHIC_CONTRAST
    assert ".hero a:focus-visible { outline-color: var(--white); }" in theme.STYLE


def test_style_takes_every_color_from_the_palette() -> None:
    assert all(re.fullmatch(r"#[0-9a-f]{6}", color) for color in theme.PALETTE.values())
    variables, rules = theme.STYLE.split("\n", 1)
    assert HEX.findall(variables) == list(theme.PALETTE.values())
    assert not HEX.findall(rules)
    assert not re.search(r"\b(?:rgb|hsl|color-mix|black|gray|red)\b", rules)
    assert set(re.findall(r"var\(--([\w-]+)\)", rules)) <= set(theme.PALETTE)


def test_every_text_color_has_a_checked_pair() -> None:
    checked = {color for color, _, minimum in theme.CONTRAST_PAIRS if minimum == 4.5}
    used = set(re.findall(r"[ ;{]color: var\(--([\w-]+)\)", theme.STYLE))
    assert used
    assert used <= checked


def test_printed_header_is_dark_on_white() -> None:
    printed = theme.STYLE.split("@media print")[1]
    # Sin `!important`, los colores claros de la cabecera ganan y no se leen sobre el papel.
    assert ".hero, .hero * { color: var(--ink) !important; }" in printed
    assert "background: var(--white)" in printed


def test_style_needs_nothing_external_and_does_not_move() -> None:
    for forbidden in ("url(", "@import", "@font-face", "http", "smooth", "animation"):
        assert forbidden not in theme.STYLE
    assert theme.STYLE.count("{") == theme.STYLE.count("}")
