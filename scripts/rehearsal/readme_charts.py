"""Dibujos del README: las cifras principales y un gráfico por hallazgo, como archivos SVG.

``render`` recibe el bloque ``story`` y devuelve los 40 archivos: cinco dibujos en dos idiomas, dos
anchos y dos temas. Todas las cifras, también las de la descripción, salen del bloque. GitHub muestra
cada SVG como imagen, sin hoja de estilo ni fuentes externas: cada dibujo lleva su fondo, sus colores
y su texto alternativo.

Los datos son las filas guardadas en ``tests/fixtures/story_rows.json``. Desde la raíz::

    python -m scripts.rehearsal.readme_charts            # escribe los dibujos
    python -m scripts.rehearsal.readme_charts --check    # solo los compara
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from html import escape
from pathlib import Path
from typing import Any

from scripts.rehearsal.charts import (
    MILLION,
    MONTHS,
    REASONS,
    SERVICE_AXIS,
    ChartError,
    _low_runs,
)
from scripts.rehearsal.story import LOW_MONTHS, TARIFFS, Facts, build, facts, figure
from scripts.rehearsal.theme import DARK_PALETTE, PALETTE

Story = Mapping[str, Any]
Point = tuple[float, float]

ROOT = Path(__file__).resolve().parents[2]
ROWS = ROOT / "tests" / "fixtures" / "story_rows.json"
OUTPUT = ROOT / "docs" / "assets" / "story"

# Anchos y temas de cada dibujo. El README elige uno según la pantalla y el tema del lector.
SIZES = {"wide": 840, "narrow": 340}
THEMES = {"light": PALETTE, "dark": DARK_PALETTE}
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans',Helvetica,Arial,sans-serif"
DASH = "7 5"
# Altura, en el eje del servicio, de la nota sobre diciembre.
DECEMBER_NOTE = 77.5

TEXTS: dict[str, dict[str, Any]] = {
    "es": {
        "months": MONTHS,
        "cards": (
            ("Envíos completos", "y a tiempo (OTIF)"),
            ("Fallos que son", "por retraso"),
            ("Cumplimiento en cuatro", "meses, frente al resto"),
            ("Costo por km, de la", "tarifa baja a la alta"),
        ),
        "points": "puntos",
        "of_closed": "de {} envíos cerrados",
        "of_unmet": "de {} incumplimientos",
        "low_months": "abr, may, oct y nov",
        "carriers": "{} transportistas",
        "reasons_title": "Motivo de los {} envíos que no cumplieron, en % de esos envíos",
        "reasons_title_narrow": (
            "Motivo de los {} envíos que",
            "no cumplieron, en % de esos envíos",
        ),
        "reasons": tuple(name for name, _, _ in REASONS),
        "half": "la mitad",
        "reasons_note": (
            "Más de la mitad de los que fallan",
            "sí llega, pero tarde.",
            "Retraso mediano: {} horas",
        ),
        "service_title": "Envíos completos y a tiempo, por mes de recogida",
        "service_title_narrow": "Completos y a tiempo, por mes de recogida",
        "rest": "resto",
        "low": "4 meses",
        "december": "diciembre: más envíos, sin esa caída",
        "december_narrow": "dic: sin esa caída",
        "service_note": "{} puntos menos en esos cuatro meses",
        "axis": "El eje empieza en {} %, no en cero.",
        "cost_per_km": "Costo por km de ruta (COP)",
        "tariff_service": "Envíos completos y a tiempo",
        "tariffs": {"low": "más baratos", "middle": "intermedios", "high": "más caros"},
        "service_gap": "{} puntos menos",
        "tariff_note": "Un {} % más por km; el cumplimiento es prácticamente igual",
        "tariff_note_narrow": ("Un {} % más por km; el", "cumplimiento es prácticamente igual"),
        "costs_title": "Costo por envío, en millones de COP",
        "by_date": ("con la fecha", "de cada costo"),
        "by_pickup": ("por mes", "de recogida"),
        "by_date_narrow": "con la fecha de cada costo",
        "by_pickup_narrow": "por mes de recogida",
        "median": "mediana: {}",
        "costs_note": "Contado por mes de recogida, enero no salta:",
        "costs_note_narrow": "Por mes de recogida, enero no salta:",
        "januaries": "{} en {} y {} en {}",
        "alt": {
            "cards": "Cuatro cifras: {otif} de los envíos llega completo y a tiempo; {late} de los fallos es por retraso; {drop} puntos menos de cumplimiento en abril, mayo, octubre y noviembre; un {gap} más de costo por km en la tarifa alta que en la baja.",
            "reasons": "Barras con el motivo de los envíos que no cumplieron: {reasons}. Una línea marca la mitad.",
            "service": "Línea mensual de cumplimiento, de {first} a {last}. Abril, mayo, octubre y noviembre quedan sombreados: {low}, frente a {rest} del resto. El eje empieza en {axis} %.",
            "tariffs": "Dos grupos de barras por tarifa, de la baja a la alta. Costo por km de ruta en COP: {costs}. Envíos completos y a tiempo: {service}.",
            "costs": "Dos líneas del costo por envío, de {first} a {last}. Con la fecha de cada costo, enero de {one} está un {jump_one} sobre la mediana y enero de {two}, un {jump_two}. Por mes de recogida, {pickup_one} y {pickup_two}.",
        },
    },
    "en": {
        "months": tuple(
            ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        ),
        "cards": (
            ("Shipments complete", "and on time (OTIF)"),
            ("Failures that are", "late deliveries"),
            ("Service in four months,", "against the others"),
            ("Cost per km, from", "low to high tariff"),
        ),
        "points": "points",
        "of_closed": "of {} closed shipments",
        "of_unmet": "of {} failures",
        "low_months": "Apr, May, Oct and Nov",
        "carriers": "{} carriers",
        "reasons_title": "Why {} shipments failed, as % of those shipments",
        "reasons_title_narrow": ("Why {} shipments failed,", "as % of those shipments"),
        "reasons": (
            "Delivered late",
            "Not delivered",
            "On time but incomplete",
            "No promised date",
        ),
        "half": "half",
        "reasons_note": (
            "More than half of the failures",
            "do arrive, but late.",
            "Median delay: {} hours",
        ),
        "service_title": "Shipments complete and on time, by pickup month",
        "service_title_narrow": "Complete and on time, by pickup month",
        "rest": "others",
        "low": "4 months",
        "december": "December: most shipments, no such drop",
        "december_narrow": "Dec: no such drop",
        "service_note": "{} points lower in those four months",
        "axis": "The axis starts at {} %, not at zero.",
        "cost_per_km": "Cost per route km (COP)",
        "tariff_service": "Shipments complete and on time",
        "tariffs": {"low": "cheapest", "middle": "mid-priced", "high": "most expensive"},
        "service_gap": "{} points lower",
        "tariff_note": "{} % more per km; service is practically the same",
        "tariff_note_narrow": ("{} % more per km; service is", "practically the same"),
        "costs_title": "Cost per shipment, in millions of COP",
        "by_date": ("by date of", "each cost"),
        "by_pickup": ("by pickup", "month"),
        "by_date_narrow": "by date of each cost",
        "by_pickup_narrow": "by pickup month",
        "median": "median: {}",
        "costs_note": "Counted by pickup month, January does not jump:",
        "costs_note_narrow": "By pickup month, January does not jump:",
        "januaries": "{} in {} and {} in {}",
        "alt": {
            "cards": "Four figures: {otif} of shipments arrive complete and on time; {late} of failures are late deliveries; service is {drop} points lower in April, May, October and November; cost per km is {gap} higher from the low to the high tariff.",
            "reasons": "Bars with the reason why shipments failed: {reasons}. A line marks one half.",
            "service": "Monthly service line, from {first} to {last}. April, May, October and November are shaded: {low}, against {rest} for the others. The axis starts at {axis} %.",
            "tariffs": "Two groups of bars by tariff, from low to high. Cost per route km in COP: {costs}. Shipments complete and on time: {service}.",
            "costs": "Two lines of cost per shipment, from {first} to {last}. By date of each cost, January {one} is {jump_one} above the median and January {two}, {jump_two}. By pickup month, {pickup_one} and {pickup_two}.",
        },
    },
}


@dataclass(frozen=True)
class Drawing:
    """Un dibujo sin su marco: alto, contenido y texto alternativo."""

    height: float
    body: str
    alt: str
    # Las cifras principales no llevan marco: cada tarjeta tiene el suyo.
    frame: bool = True


class _Pen:
    """Piezas del dibujo con un idioma, unos colores y un ancho."""

    def __init__(self, lang: str, colors: Mapping[str, str], size: str) -> None:
        self.lang = lang
        self.texts = TEXTS[lang]
        self.colors = colors
        self.width = SIZES[size]
        self.wide = size == "wide"

    # Cifras.

    def number(self, value: Fraction | int, digits: int = 1) -> str:
        text = figure(Fraction(value), digits)
        return text if self.lang == "es" else text.replace(",", ".")

    def percent(self, share: Fraction, digits: int = 1) -> str:
        return f"{self.number(100 * share, digits)}\u00a0%"

    def signed(self, share: Fraction, digits: int = 1) -> str:
        text = self.percent(share, digits)
        return text if text.startswith("−") else f"+{text}"

    def month(self, month: str) -> str:
        return f"{self.texts['months'][int(month[5:7]) - 1]} {month[:4]}"

    # Formas.

    def text(
        self,
        x: float,
        y: float,
        content: str,
        size: float = 14,
        color: str = "ink",
        *,
        bold: bool = False,
        anchor: str = "start",
    ) -> str:
        return (
            f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{self.colors[color]}" '
            f'font-weight="{600 if bold else 400}" text-anchor="{anchor}">{escape(content)}</text>'
        )

    def rect(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        color: str,
        radius: int = 0,
        stroke: str = "",
    ) -> str:
        edge = f' stroke="{self.colors[stroke]}"' if stroke else ""
        return (
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height:.1f}" '
            f'rx="{radius}" fill="{self.colors[color]}"{edge}/>'
        )

    def line(
        self,
        start: Point,
        end: Point,
        color: str,
        *,
        dash: str = "",
        width: float = 1,
    ) -> str:
        dashes = f' stroke-dasharray="{dash}"' if dash else ""
        return (
            f'<line x1="{start[0]:.1f}" y1="{start[1]:.1f}" x2="{end[0]:.1f}" y2="{end[1]:.1f}" '
            f'stroke="{self.colors[color]}" stroke-width="{width}"{dashes}/>'
        )

    def path(self, points: Sequence[Point], color: str, *, dash: str = "") -> str:
        dashes = f' stroke-dasharray="{dash}"' if dash else ""
        places = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
        return (
            f'<polyline points="{places}" fill="none" stroke="{self.colors[color]}" '
            f'stroke-width="2.5" stroke-linejoin="round"{dashes}/>'
        )

    def dot(self, x: float, y: float, radius: float, color: str) -> str:
        return (
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" fill="{self.colors[color]}" '
            f'stroke="{self.colors["white"]}" stroke-width="1.5"/>'
        )

    def square(self, x: float, y: float, side: float, color: str) -> str:
        return (
            f'<rect x="{x - side / 2:.1f}" y="{y - side / 2:.1f}" width="{side}" height="{side}" '
            f'fill="{self.colors[color]}" stroke="{self.colors["white"]}" stroke-width="1.5"/>'
        )

    def note(
        self,
        x: float,
        y: float,
        width: float,
        lines: Sequence[str],
        size: int = 14,
        *,
        outlined: bool = False,
    ) -> str:
        """Recuadro con lo que hay que mirar. Con borde, cuando va encima del gráfico."""
        height = 16 + len(lines) * (size + 6)
        if outlined:
            body = self.rect(x, y, width, height, "white", 6, "orange")
        else:
            body = self.rect(x, y, width, height, "band", 6)
        body += self.rect(x, y, 4, height, "orange")
        for position, content in enumerate(lines, start=1):
            place = y + 8 + position * (size + 6) - 6
            body += self.text(x + 16, place, content, size, "orange-text", bold=True)
        return body

    def title(self, content: str, size: float) -> str:
        """Título del dibujo, en su sitio según el ancho."""
        x, y = (24, 34) if self.wide else (16, 28)
        return self.text(x, y, content, size, bold=True)

    def svg(self, drawing: Drawing) -> str:
        width, height = self.width, drawing.height
        frame = (
            self.rect(0.5, 0.5, width - 1, height - 1, "white", 8, "line") if drawing.frame else ""
        )
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(drawing.alt)}" '
            f'font-family="{FONT}">{frame}{drawing.body}</svg>\n'
        )


@dataclass(frozen=True)
class _Plot:
    """Zona de un gráfico de meses, con su escala vertical."""

    left: float
    end: float
    top: float
    height: float
    count: int
    low: float
    high: float

    def x(self, position: float) -> float:
        return self.left + 8 + (self.end - self.left - 16) / (self.count - 1) * position

    def y(self, value: Fraction | float) -> float:
        return self.top + self.height * float(self.high - value) / (self.high - self.low)

    @property
    def bottom(self) -> float:
        return self.top + self.height


def _month_label(pen: _Pen, plot: _Plot, position: int, month: str) -> str:
    """Primer mes y, desde el quinto, cada enero y cada julio."""
    if position != 0 and not (position >= 4 and month[5:7] in ("01", "07")):
        return ""
    return pen.text(
        plot.x(position),
        plot.bottom + 20,
        pen.month(month),
        12.5 if pen.wide else 11,
        "muted",
        anchor="start" if position == 0 else "middle",
    )


# --- Los cinco dibujos ----------------------------------------------------------------


def _cards(pen: _Pen, data: Facts, block: Story) -> Drawing:
    """Las cuatro cifras principales, en una fila o en dos."""
    texts = pen.texts
    drop = pen.number(100 * data.service_drop)
    carriers = sum(tariff.carriers for tariff in data.tariffs.values())
    items = [
        (
            pen.percent(data.otif),
            texts["of_closed"].format(pen.number(block["period"]["closed"], 0)),
        ),
        (pen.percent(data.late_share), texts["of_unmet"].format(pen.number(data.unmet, 0))),
        (f"−{drop} {texts['points']}", texts["low_months"]),
        (pen.signed(data.cost_gap, 0), texts["carriers"].format(carriers)),
    ]
    gap, columns, height = (12, 4, 128) if pen.wide else (8, 2, 122)
    pad, small = (14, 14) if pen.wide else (10, 13)
    width = (pen.width - gap * (columns - 1)) / columns
    body = ""
    for position, ((value, base), names) in enumerate(zip(items, texts["cards"], strict=True)):
        x, y = position % columns * (width + gap), position // columns * (height + gap)
        body += pen.rect(x + 0.5, y + 0.5, width - 1, height - 1, "white", 8, "line")
        body += pen.text(x + pad, y + 25, names[0], small, "muted")
        body += pen.text(x + pad, y + 43, names[1], small, "muted")
        color = "orange-text" if position == 1 else "ink"
        body += pen.text(x + pad, y + 84, value, 28 if pen.wide else 24, color, bold=True)
        body += pen.text(x + pad, y + 110, base, 13 if pen.wide else 11.5, "muted")
    alt = texts["alt"]["cards"].format(
        otif=items[0][0], late=items[1][0], drop=drop, gap=pen.percent(data.cost_gap, 0)
    )
    return Drawing(height if pen.wide else 2 * height + gap, body, alt, frame=False)


def _reasons(pen: _Pen, data: Facts, block: Story) -> Drawing:
    """Motivo de los envíos que no cumplen, con una línea en la mitad."""
    texts = pen.texts
    shares = [getattr(data, share) for _, _, share in REASONS]
    rows = list(zip(texts["reasons"], shares, strict=True))
    note = [line.format(pen.number(data.late_median_hours)) for line in texts["reasons_note"]]
    unmet = pen.number(data.unmet, 0)
    if pen.wide:
        body = pen.title(texts["reasons_title"].format(unmet), 15)
        left, full, top, step, thickness = 212, 900, 76, 48, 26
        for position, (name, share) in enumerate(rows):
            y, length = top + position * step, max(float(share) * full, 2)
            first = position == 0
            body += pen.text(left - 12, y + 18, name, 14, bold=first, anchor="end")
            body += pen.rect(left, y, length, thickness, "orange" if first else "grey", 3)
            body += pen.text(left + length + 10, y + 19, pen.percent(share), 15, bold=True)
        half = left + full / 2
        body += pen.line((left, top - 10), (left, top + 3 * step + thickness + 10), "line")
        body += pen.line(
            (half, top - 10), (half, top + thickness + 14), "ink", dash="4 4", width=1.5
        )
        body += pen.text(half, top + thickness + 30, texts["half"], 13, "muted", anchor="middle")
        body += pen.note(540, top + 2 * step - 6, 276, note)
        height = top + 4 * step + 8
    else:
        body = "".join(
            pen.text(16, 28 + position * 18, line.format(unmet), 13.5, bold=True)
            for position, line in enumerate(texts["reasons_title_narrow"])
        )
        left, full, top, step = 16, 420, 74, 52
        for position, (name, share) in enumerate(rows):
            y, length = top + position * step, max(float(share) * full, 2)
            first = position == 0
            body += pen.text(left, y, name, 13, bold=first)
            body += pen.rect(left, y + 7, length, 20, "orange" if first else "grey", 3)
            body += pen.text(left + length + 8, y + 22, pen.percent(share), 14, bold=True)
        half = left + full / 2
        body += pen.line((half, top - 2), (half, top + 33), "ink", dash="4 4", width=1.5)
        body += pen.text(half, top + 47, texts["half"], 12, "muted", anchor="middle")
        body += pen.note(left, top + 4 * step - 4, pen.width - 32, note, 13)
        height = top + 4 * step + 86
    alt = texts["alt"]["reasons"].format(
        reasons="; ".join(f"{name.lower()}, {pen.percent(share)}" for name, share in rows)
    )
    return Drawing(height, body, alt)


def _service(pen: _Pen, data: Facts, block: Story) -> Drawing:
    """Cumplimiento por mes, con los cuatro meses sombreados y las dos referencias."""
    texts, wide = pen.texts, pen.wide
    months = [row["month"] for row in block["messages"]["M2"]["series"]]
    shares = [100 * data.service[month] for month in months]
    low, high = SERVICE_AXIS
    outside = [m[:7] for m, share in zip(months, shares, strict=True) if not low <= share <= high]
    if outside:
        raise ChartError(f"M2: fuera del eje de {low} a {high} %: {', '.join(outside)}")
    left, right, top, height = (64, 104, 84, 260) if wide else (44, 14, 78, 220)
    end = pen.width - right
    plot = _Plot(left, end, top, height, len(months), low, high)

    body = pen.title(texts["service_title" if wide else "service_title_narrow"], 15 if wide else 13)
    runs = [
        (first, last, plot.x(first - 0.5), min(plot.x(last + 0.5), end))
        for first, last in _low_runs(months)
    ]
    for first, last, start, stop in runs:
        body += pen.rect(start, top, stop - start, height, "band")
        names = dict.fromkeys(
            texts["months"][int(months[position][5:7]) - 1] for position in (first, last)
        )
        body += pen.text(
            (start + stop) / 2,
            top - 8,
            "–".join(names),
            13 if wide else 11,
            "orange-text",
            bold=True,
            anchor="middle",
        )
    for tick in range(low, high + 1, 5):
        body += pen.line((left, plot.y(tick)), (end, plot.y(tick)), "line")
        body += pen.text(left - 8, plot.y(tick) + 4, f"{tick} %", 12, "muted", anchor="end")

    rest_y, low_y = plot.y(100 * data.rest_service), plot.y(100 * data.low_service)
    body += pen.line((left, rest_y), (end, rest_y), "blue", dash="3 4", width=1.5)
    for _, _, start, stop in runs:
        body += pen.line((start, low_y), (stop, low_y), "orange", dash="3 4", width=1.5)
    points = [(plot.x(position), plot.y(share)) for position, share in enumerate(shares)]
    body += pen.path(points, "blue")
    for month, (x, y) in zip(months, points, strict=True):
        marked = int(month[5:7]) in LOW_MONTHS
        radius = (6 if marked else 4) if wide else (4.5 if marked else 2.8)
        body += pen.dot(x, y, radius, "orange" if marked else "blue")

    # El último diciembre: el mes con más envíos, sin la caída de los otros cuatro.
    x, y = [point for month, point in zip(months, points, strict=True) if month[5:7] == "12"][-1]
    note_y = plot.y(DECEMBER_NOTE)
    body += pen.line((x, note_y + 6), (x, y - 8), "muted")
    body += pen.text(
        x,
        note_y,
        texts["december" if wide else "december_narrow"],
        13 if wide else 11.5,
        anchor="middle",
    )

    rest, drop = pen.percent(data.rest_service), pen.percent(data.low_service)
    note = [texts["service_note"].format(pen.number(100 * data.service_drop))]
    if wide:
        body += pen.text(end + 8, rest_y - 2, rest, 15, "blue", bold=True)
        body += pen.text(end + 8, rest_y + 14, texts["rest"], 12, "muted")
        body += pen.text(end + 8, low_y - 2, drop, 15, "orange-text", bold=True)
        body += pen.text(end + 8, low_y + 14, texts["low"], 12, "muted")
        body += pen.note(plot.x(6) - 8, plot.y(65) + 12, 320, note, outlined=True)
    body += "".join(
        _month_label(pen, plot, position, month) for position, month in enumerate(months)
    )
    axis = texts["axis"].format(low)
    if wide:
        body += pen.text(24, plot.bottom + 46, axis, 12.5, "muted")
        total = plot.bottom + 62
    else:
        y = plot.bottom + 36
        body += pen.text(16, y + 12, f"{texts['rest']}: {rest}", 13, "blue", bold=True)
        body += pen.text(
            pen.width - 16,
            y + 12,
            f"{texts['low']}: {drop}",
            13,
            "orange-text",
            bold=True,
            anchor="end",
        )
        body += pen.note(16, y + 24, pen.width - 32, note, 13)
        body += pen.text(16, y + 82, axis, 11.5, "muted")
        total = y + 96
    alt = texts["alt"]["service"].format(
        first=pen.month(months[0]), last=pen.month(months[-1]), low=drop, rest=rest, axis=low
    )
    return Drawing(total, body, alt)


@dataclass(frozen=True)
class _Panel:
    """Barras de los tres grupos de tarifa, con una línea en el valor del más barato."""

    title: str
    values: Mapping[str, Fraction]
    limit: Fraction
    write: Callable[[Fraction], str]
    remark: str
    remark_color: str


def _panel(pen: _Pen, names: Mapping[str, str], at: Point, width: float, panel: _Panel) -> str:
    x, y = at
    body = pen.text(x, y, panel.title, 15 if pen.wide else 13.5, bold=True)
    scale = (width - 62) / float(panel.limit)
    row = y + 14
    for name in TARIFFS:
        length, marked = float(panel.values[name]) * scale, name == "high"
        body += pen.text(x, row + 14, names[name], 13, "ink" if marked else "muted", bold=marked)
        if marked:
            body += pen.text(
                x + width,
                row + 14,
                panel.remark,
                14,
                panel.remark_color,
                bold=True,
                anchor="end",
            )
        body += pen.rect(x, row + 20, length, 22, "orange" if marked else "grey", 3)
        body += pen.text(x + length + 8, row + 36, panel.write(panel.values[name]), 14, bold=True)
        row += 52
    base = x + float(panel.values["low"]) * scale
    return body + pen.line((base, y + 34), (base, row - 6), "ink", dash="4 4", width=1.5)


def _tariffs(pen: _Pen, data: Facts, block: Story) -> Drawing:
    """Costo por km y cumplimiento de los tres grupos de tarifa."""
    texts, wide, groups = pen.texts, pen.wide, data.tariffs
    names = {name: f"{groups[name].carriers} {texts['tariffs'][name]}" for name in TARIFFS}
    pad, top = (24, 34) if wide else (16, 28)
    width = (pen.width - 2 * pad - 48) / 2 if wide else pen.width - 2 * pad

    def cost(value: Fraction) -> str:
        return pen.number(value, 0)

    costs = _Panel(
        texts["cost_per_km"],
        {name: groups[name].cost_per_km for name in TARIFFS},
        groups["high"].cost_per_km,
        cost,
        pen.signed(data.cost_gap, 0),
        "orange-text",
    )
    # La diferencia de cumplimiento va en gris: cabe en el azar.
    service = _Panel(
        texts["tariff_service"],
        {name: groups[name].service for name in TARIFFS},
        Fraction(1),
        pen.percent,
        texts["service_gap"].format(pen.number(100 * data.service_gap)),
        "muted",
    )
    second = (pad + width + 48, top) if wide else (pad, top + 196)
    note_y = top + (184 if wide else 376)
    gap = pen.number(100 * data.cost_gap, 0)
    lines = [texts["tariff_note"]] if wide else texts["tariff_note_narrow"]
    body = (
        _panel(pen, names, (pad, top), width, costs)
        + _panel(pen, names, second, width, service)
        + pen.note(
            pad,
            note_y,
            pen.width - 2 * pad,
            [line.format(gap) for line in lines],
            14 if wide else 13,
        )
    )
    alt = texts["alt"]["tariffs"].format(
        costs="; ".join(f"{names[name]}, {cost(groups[name].cost_per_km)}" for name in TARIFFS),
        service="; ".join(
            f"{names[name]}, {pen.percent(groups[name].service)}" for name in TARIFFS
        ),
    )
    return Drawing(note_y + (52 if wide else 70), body, alt)


def _costs(pen: _Pen, data: Facts, block: Story) -> Drawing:
    """Costo por envío, contado de dos formas, con los dos eneros señalados."""
    texts, wide = pen.texts, pen.wide
    months = list(data.cost)
    by_date = [data.cost[month].by_date for month in months]
    by_pickup = [data.cost[month].by_pickup for month in months]
    ticks = int(max(*by_date, *by_pickup) // MILLION) + 1
    left, right, top, height = (48, 124, 62, 250) if wide else (32, 14, 90, 210)
    end = pen.width - right
    plot = _Plot(left, end, top, height, len(months), 0, ticks * MILLION)

    body = pen.title(texts["costs_title"], 15 if wide else 13.5)
    for tick in range(ticks + 1):
        y = plot.y(tick * MILLION)
        body += pen.line((left, y), (end, y), "line")
        body += pen.text(left - 8, y + 4, str(tick), 12, "muted", anchor="end")
    median_y = plot.y(data.cost_median)
    body += pen.line((left, median_y), (end, median_y), "ink", dash="2 4", width=1.2)
    first = [(plot.x(position), plot.y(value)) for position, value in enumerate(by_date)]
    second = [(plot.x(position), plot.y(value)) for position, value in enumerate(by_pickup)]
    body += pen.path(first, "orange")
    body += pen.path(second, "blue", dash=DASH)
    small = 6 if wide else 4
    for position, month in enumerate(months):
        january = data.januaries.get(month)
        x, y = first[position]
        body += pen.square(*second[position], 9 if january else small, "blue")
        body += pen.dot(x, y, 6 if january else small / 2 + 0.5, "orange")
        if january:
            body += pen.text(
                x,
                y - 12,
                pen.signed(january.jump, 0),
                16,
                "orange-text",
                bold=True,
                anchor="start" if position == 0 else "middle",
            )
        body += _month_label(pen, plot, position, month)

    (one, january_one), (two, january_two) = sorted(data.januaries.items())
    pickup_one, pickup_two = (
        pen.signed(january.jump_by_pickup) for january in (january_one, january_two)
    )
    note = [
        texts["costs_note" if wide else "costs_note_narrow"],
        texts["januaries"].format(pickup_one, one[:4], pickup_two, two[:4]),
    ]
    median = texts["median"].format(pen.number(data.cost_median / MILLION, 2))
    if wide:
        # Cada rótulo va del lado de su línea en el último mes.
        upper, lower = ("orange-text", texts["by_date"]), ("blue", texts["by_pickup"])
        if by_date[-1] < by_pickup[-1]:
            upper, lower = lower, upper
        for (color, words), offset in ((upper, -34), (lower, 22)):
            for position, word in enumerate(words):
                y = first[-1][1] + offset + position * 17
                body += pen.text(end + 10, y, word, 13.5, color, bold=True)
        body += pen.text(plot.x(6), median_y + 22, median, 12.5, "muted")
        body += pen.note(plot.x(3), plot.y(MILLION) - 20, 400, note)
        total = plot.bottom + 38
    else:
        body += pen.line((16, 45), (44, 45), "orange", width=2.5) + pen.dot(30, 45, 4, "orange")
        body += pen.text(52, 49, texts["by_date_narrow"], 12.5, "orange-text", bold=True)
        body += pen.line((16, 64), (44, 64), "blue", dash=DASH, width=2.5)
        body += pen.square(30, 64, 7, "blue")
        body += pen.text(52, 68, texts["by_pickup_narrow"], 12.5, "blue", bold=True)
        body += pen.text(plot.x(5), median_y + 22, median, 12, "muted")
        body += pen.note(16, plot.bottom + 34, pen.width - 32, note, 13)
        total = plot.bottom + 102
    alt = texts["alt"]["costs"].format(
        first=pen.month(months[0]),
        last=pen.month(months[-1]),
        one=one[:4],
        two=two[:4],
        jump_one=pen.percent(january_one.jump),
        jump_two=pen.percent(january_two.jump),
        pickup_one=pickup_one,
        pickup_two=pickup_two,
    )
    return Drawing(total, body, alt)


DRAWINGS: dict[str, Callable[[_Pen, Facts, Story], Drawing]] = {
    "cards": _cards,
    "reasons": _reasons,
    "service": _service,
    "tariffs": _tariffs,
    "costs": _costs,
}


# --- Archivos -------------------------------------------------------------------------


def render(block: Story) -> dict[str, str]:
    """Ruta de cada dibujo, desde ``docs/assets/story/``, y su contenido. No escribe nada."""
    data = facts(block)
    files = {}
    for lang in TEXTS:
        for name, draw in DRAWINGS.items():
            for size in SIZES:
                for theme, colors in THEMES.items():
                    pen = _Pen(lang, colors, size)
                    files[f"{lang}/{name}-{size}-{theme}.svg"] = pen.svg(draw(pen, data, block))
    return files


def alt(block: Story, lang: str, name: str) -> str:
    """Texto alternativo de un dibujo: el mismo en sus dos anchos y en sus dos temas."""
    return DRAWINGS[name](_Pen(lang, PALETTE, "wide"), facts(block), block).alt


def _differences(files: Mapping[str, str], output: Path) -> list[str]:
    """Dibujos que faltan, difieren o sobran en ``output``."""
    found = []
    for name, content in files.items():
        path = output / name
        if not path.is_file():
            found.append(f"falta {name}")
        elif path.read_bytes() != content.encode("utf-8"):
            found.append(f"difiere {name}")
    present = (path.relative_to(output).as_posix() for path in output.rglob("*.svg"))
    return found + [f"sobra {name}" for name in sorted(set(present) - files.keys())]


def main(argv: Sequence[str] | None = None, *, rows: Path = ROWS, output: Path = OUTPUT) -> int:
    parser = argparse.ArgumentParser(description="Escribe los dibujos del README")
    parser.add_argument("--check", action="store_true", help="compara los dibujos, sin escribir")
    check = parser.parse_args(argv).check
    block, problems = build(json.loads(rows.read_text(encoding="utf-8")))
    if problems:
        for problem in problems:
            print(f"readme_charts: {problem}", file=sys.stderr)
        return 1
    try:
        files = render(block)
    except ChartError as error:
        print(f"readme_charts: {error}", file=sys.stderr)
        return 1
    if check:
        differences = _differences(files, output)
        for difference in differences:
            print(f"readme_charts: {difference}", file=sys.stderr)
        if not differences:
            print(f"readme_charts: {len(files)} dibujos al día")
        return 1 if differences else 0
    for name, content in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
    print(f"readme_charts: {len(files)} dibujos escritos")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
