"""Gráficos de la historia, como SVG dentro del HTML y sin dependencias.

Cada función recibe el bloque ``story`` y devuelve un ``Chart``: el mismo gráfico en dos anchos,
su leyenda y su tabla. Todas las cifras, también las de la descripción, salen del bloque. Los
colores nunca van solos: cambian además el trazo, la forma o el tamaño del punto, o hay etiqueta.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from html import escape
from typing import Any

from scripts.rehearsal import story
from scripts.rehearsal.story import LOW_MONTHS, TARIFFS, figure
from scripts.rehearsal.theme import PALETTE

Story = Mapping[str, Any]
Point = tuple[float, float]

WIDE = 680
NARROW = 340
MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
BAR = 18
MILLION = 1_000_000
# Eje del servicio, en puntos porcentuales. No empieza en cero y el gráfico lo dice.
SERVICE_AXIS = (60, 80)
REASONS: tuple[tuple[str, str, str], ...] = (
    ("Entregado tarde", "late", "late_share"),
    ("No entregado", "undelivered", "undelivered_share"),
    ("A tiempo pero incompleto", "incomplete", "incomplete_share"),
    ("Sin fecha prometida", "no_promise", "no_promise_share"),
)
TARIFF_NAMES = {"low": "más baratos", "middle": "intermedios", "high": "más caros"}
BY_DATE = "Con la fecha de cada costo"
BY_PICKUP = "Por mes de recogida"
DASH = "7 5"


class ChartError(ValueError):
    """Los datos no caben en el gráfico."""


@dataclass(frozen=True)
class Chart:
    """Gráfico listo para insertar. La hoja de estilo muestra solo uno de los dos anchos."""

    wide: str
    narrow: str
    table: str
    legend: str = ""

    @property
    def svg(self) -> str:
        return self.wide + self.narrow


def percent(share: Fraction) -> str:
    """Proporción de 0 a 1, en porcentaje con un decimal."""
    return f"{figure(100 * share, 1)}\u00a0%"


def _count(value: int) -> str:
    return figure(Fraction(value), 0)


def _millions(value: Fraction) -> str:
    return figure(value / MILLION, 2)


def month_name(month: str) -> str:
    return f"{MONTHS[int(month[5:7]) - 1]} {month[:4]}"


# --- Piezas ---------------------------------------------------------------------------


def _text(
    x: float,
    y: float,
    content: str,
    *,
    anchor: str = "start",
    color: str = "muted",
    bold: bool = False,
    size: int = 13,
) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" fill="{PALETTE[color]}" '
        f'font-weight="{600 if bold else 400}" font-size="{size}">{escape(content)}</text>'
    )


def _title(text: str) -> str:
    """Texto que sale al pasar el ratón; las marcas de la leyenda no lo llevan."""
    return f"<title>{escape(text)}</title>" if text else ""


def _bar(x: float, y: float, width: float, color: str, title: str) -> str:
    """Barra horizontal desde ``x``, con el extremo redondeado."""
    radius = min(4.0, width / 2)
    return (
        f'<path class="bar" d="M{x:.1f} {y:.1f}h{width - radius:.2f}'
        f"q{radius:.2f} 0 {radius:.2f} {radius:.2f}v{BAR - 2 * radius:.2f}"
        f'q0 {radius:.2f} -{radius:.2f} {radius:.2f}h-{width - radius:.2f}z" '
        f'fill="{PALETTE[color]}">{_title(title)}</path>'
    )


def _line(points: Sequence[Point], color: str, *, dashed: bool = False) -> str:
    dash = f' stroke-dasharray="{DASH}"' if dashed else ""
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    return (
        f'<polyline fill="none" stroke="{PALETTE[color]}" stroke-width="2" '
        f'stroke-linejoin="round"{dash} points="{path}"/>'
    )


def _halo(radius: float) -> float:
    """Borde blanco que separa el punto de la línea; más fino en los pequeños."""
    return 1.5 if radius > 3 else 0.75


def _dot(x: float, y: float, radius: float, color: str, title: str) -> str:
    return (
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" fill="{PALETTE[color]}" '
        f'stroke="{PALETTE["white"]}" stroke-width="{_halo(radius)}">{_title(title)}</circle>'
    )


def _square(x: float, y: float, side: float, color: str, title: str) -> str:
    return (
        f'<rect class="point" x="{x - side / 2:.1f}" y="{y - side / 2:.1f}" width="{side}" '
        f'height="{side}" fill="{PALETTE[color]}" stroke="{PALETTE["white"]}" '
        f'stroke-width="{_halo(side / 2)}">{_title(title)}</rect>'
    )


def _rule(x1: float, x2: float, y: float) -> str:
    return (
        f'<line x1="{x1:.1f}" x2="{x2:.1f}" y1="{y:.1f}" y2="{y:.1f}" stroke="{PALETTE["line"]}"/>'
    )


def _svg(width: int, height: float, body: str, label: str) -> str:
    name = "wide" if width == WIDE else "narrow"
    return (
        f'<svg class="{name}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height:g}" '
        f'role="img" aria-label="{escape(label)}">{body}</svg>'
    )


def _chart(
    draw: Callable[[int], tuple[float, str]], label: str, table: str, legend: str = ""
) -> Chart:
    wide, narrow = (_svg(width, *draw(width), label) for width in (WIDE, NARROW))
    return Chart(wide, narrow, table, legend)


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """Datos del gráfico, plegados. La primera columna da nombre a cada fila."""
    head = "".join(f'<th scope="col">{escape(name)}</th>' for name in headers)
    body = "".join(
        f'<tr><th scope="row">{escape(row[0])}</th>'
        + "".join(f"<td>{escape(cell)}</td>" for cell in row[1:])
        + "</tr>"
        for row in rows
    )
    return (
        '<details><summary>Ver los datos</summary><div class="tw"><table>'
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div></details>"
    )


def _legend(items: Sequence[tuple[str, str]]) -> str:
    """Leyenda con la misma marca que el gráfico. La marca no se lee: lo dice el texto."""
    entries = "".join(
        '<span><svg class="mark" width="34" height="14" viewBox="0 0 34 14" aria-hidden="true">'
        f"{mark}</svg>{escape(name)}</span>"
        for mark, name in items
    )
    return f'<p class="key">{entries}</p>'


class _Months:
    """Posición de cada mes en el eje horizontal."""

    def __init__(self, width: int, count: int, left: int, right: int) -> None:
        self.start = left + 8
        self.step = (width - left - right - 16) / (count - 1)

    def x(self, position: float) -> float:
        return self.start + self.step * position


def _month_labels(axis: _Months, months: Sequence[str], y: float, size: int) -> str:
    """Primer mes y, desde el quinto, cada enero y cada julio."""
    return "".join(
        _text(
            axis.x(position),
            y,
            month_name(month),
            anchor="start" if position == 0 else "middle",
            size=size,
        )
        for position, month in enumerate(months)
        if position == 0 or (position >= 4 and month[5:7] in ("01", "07"))
    )


# --- Los cuatro gráficos --------------------------------------------------------------


def reasons(block: Story) -> Chart:
    """M1. Motivo de los envíos que no cumplen."""
    facts = story.facts(block)
    values = block["messages"]["M1"]["values"]
    rows = [(name, values[key], getattr(facts, share)) for name, key, share in REASONS]
    longest = max(share for _, _, share in rows)

    def draw(width: int) -> tuple[float, str]:
        body, y = "", 6
        for position, (name, number, share) in enumerate(rows):
            length = float((width - 80) * share / longest)
            first = position == 0
            body += _text(0, y + 14, name, color="ink", bold=first, size=14)
            body += _bar(
                0, y + 22, length, "orange" if first else "grey", f"{name}: {_count(number)} envíos"
            )
            body += _text(length + 8, y + 36, percent(share), color="ink", bold=True, size=14)
            y += 54
        return y, body

    label = "Barras con el motivo de los envíos que no cumplieron: " + "; ".join(
        f"{name.lower()}, {percent(share)}" for name, _, share in rows
    )
    table = _table(
        ("Motivo", "Envíos", "%"),
        [(name, _count(number), figure(100 * share, 1)) for name, number, share in rows],
    )
    return _chart(draw, label, table)


def _low_runs(months: Sequence[str]) -> list[tuple[int, int]]:
    """Tramos seguidos de los cuatro meses: primera y última posición."""
    runs: list[tuple[int, int]] = []
    for position, month in enumerate(months):
        if int(month[5:7]) not in LOW_MONTHS:
            continue
        if runs and runs[-1][1] == position - 1:
            runs[-1] = (runs[-1][0], position)
        else:
            runs.append((position, position))
    return runs


def service(block: Story) -> Chart:
    """M2. Cumplimiento por mes de recogida, solo con meses completos."""
    facts = story.facts(block)
    series = block["messages"]["M2"]["series"]
    months = [row["month"] for row in series]
    shares = [100 * facts.service[month] for month in months]
    low, high = SERVICE_AXIS
    outside = [
        f"{month[:7]} ({figure(share, 1)} %)"
        for month, share in zip(months, shares, strict=True)
        if not low <= share <= high
    ]
    if outside:
        raise ChartError(f"M2: fuera del eje de {low} a {high} %: {', '.join(outside)}")

    def draw(width: int) -> tuple[float, str]:
        height, left, right, top, bottom = 300, 44, 14, 34, 44
        small = 12 if width == WIDE else 11
        axis = _Months(width, len(series), left, right)
        plot = height - top - bottom

        def y(share: Fraction | int) -> float:
            return top + plot * float(high - share) / (high - low)

        body = ""
        for start, end in _low_runs(months):
            x, stop = axis.x(start - 0.5), min(axis.x(end + 0.5), width - right)
            body += (
                f'<rect class="band" x="{x:.1f}" y="{top}" '
                f'width="{stop - x:.1f}" height="{plot}" '
                f'fill="{PALETTE["band"]}"/>'
            )
        for tick in range(low, high + 1, 5):
            body += _rule(left, width - right, y(tick))
            body += _text(left - 8, y(tick) + 4, f"{tick} %", anchor="end", size=12)
        points = [(axis.x(position), y(share)) for position, share in enumerate(shares)]
        body += _line(points, "blue")
        for month, share, (x, height_at) in zip(months, shares, points, strict=True):
            marked = int(month[5:7]) in LOW_MONTHS
            body += _dot(
                x,
                height_at,
                5.5 if marked else 3.5,
                "orange" if marked else "blue",
                f"{month_name(month)}: {figure(share, 1)} %",
            )
        for start, end in _low_runs(months):
            names = dict.fromkeys(MONTHS[int(months[at][5:7]) - 1] for at in (start, end))
            body += _text(
                axis.x((start + end) / 2),
                top - 10,
                "–".join(names),
                anchor="middle",
                color="orange-text",
                bold=True,
                size=small,
            )
        body += _month_labels(axis, months, height - bottom + 20, small)
        return height, body + _text(
            0, height - 4, f"El eje empieza en {low} %, no en cero.", size=12
        )

    label = (
        f"Línea mensual de {month_name(months[0])} a {month_name(months[-1])}, "
        f"entre {figure(min(shares), 1)}\u00a0% y {figure(max(shares), 1)}\u00a0%. "
        f"Abril, mayo, octubre y noviembre: {percent(facts.low_service)}. "
        f"Resto de meses: {percent(facts.rest_service)}. El eje empieza en {low}\u00a0%."
    )
    table = _table(
        ("Mes", "Envíos cerrados", "Cumplen (%)"),
        [
            (month_name(row["month"]), _count(row["closed"]), figure(share, 1))
            for row, share in zip(series, shares, strict=True)
        ],
    )
    band = f'<rect width="34" height="14" fill="{PALETTE["band"]}"/>'
    legend = _legend(
        (
            (band + _dot(17, 7, 5.5, "orange", ""), "Abril, mayo, octubre y noviembre"),
            (_line([(0, 7), (34, 7)], "blue") + _dot(17, 7, 3.5, "blue", ""), "Resto de meses"),
        )
    )
    return _chart(draw, label, table, legend)


def tariffs(block: Story) -> Chart:
    """M3. Costo por km y cumplimiento de los transportistas externos, por tarifa."""
    groups = story.facts(block).tariffs
    names = {key: f"{groups[key].carriers} {TARIFF_NAMES[key]}" for key in TARIFFS}
    costs = {key: groups[key].cost_per_km for key in TARIFFS}
    shares = {key: groups[key].service for key in TARIFFS}

    def draw(width: int) -> tuple[float, str]:
        side_by_side = width == WIDE
        column = (width - 40) / 2 if side_by_side else width

        def panel(
            left: float,
            top: float,
            title: str,
            values: Mapping[str, Fraction],
            limit: Fraction,
            write: Callable[[Fraction], str],
        ) -> str:
            body, y = _text(left, top + 14, title, color="ink", bold=True, size=14), top + 30
            for key in TARIFFS:
                length = float((column - 92) * values[key] / limit)
                shown = write(values[key])
                color = "orange" if key == "high" else "grey"
                body += _text(left, y + 12, names[key])
                body += _bar(left, y + 18, length, color, f"{names[key]}: {shown}")
                body += _text(left + length + 8, y + 32, shown, color="ink", bold=True, size=14)
                y += 50
            return body

        body = panel(
            0,
            0,
            "Costo por km de ruta (COP)",
            costs,
            max(costs.values()),
            lambda value: figure(value, 0),
        )
        body += panel(
            column + 40 if side_by_side else 0,
            0 if side_by_side else 196,
            "Envíos completos y a tiempo",
            shares,
            Fraction(1),
            percent,
        )
        return 184 if side_by_side else 380, body

    label = "Barras. Costo por km de ruta, en COP: " + "; ".join(
        f"{names[key]}, {figure(costs[key], 0)}" for key in TARIFFS
    )
    label += ". Envíos completos y a tiempo: " + "; ".join(
        f"{names[key]}, {percent(shares[key])}" for key in TARIFFS
    )
    table = _table(
        ("Transportistas", "Envíos cerrados", "Cumplen (%)", "Con liquidación", "COP por km"),
        [
            (
                names[key],
                _count(groups[key].closed),
                figure(100 * shares[key], 1),
                _count(groups[key].settled),
                figure(costs[key], 0),
            )
            for key in TARIFFS
        ],
    )
    return _chart(draw, label, table)


def costs(block: Story) -> Chart:
    """M4. Costo por envío, contado de las dos maneras."""
    facts = story.facts(block)
    months = list(facts.cost)
    by_date = [facts.cost[month].by_date for month in months]
    by_pickup = [facts.cost[month].by_pickup for month in months]
    # Primer millón entero por encima del mayor valor.
    top_value = int(max(*by_date, *by_pickup) // MILLION) + 1

    def draw(width: int) -> tuple[float, str]:
        height, left, right, top, bottom = 320, 36, 14, 46, 30
        axis = _Months(width, len(months), left, right)

        def y(value: Fraction) -> float:
            return top + (height - top - bottom) * float(1 - value / (top_value * MILLION))

        # En el dibujo estrecho, puntos grandes taparían los trazos.
        minor = 6 if width == WIDE else 4
        body = _text(0, 14, "Millones de COP por envío", size=12)
        for tick in range(top_value + 1):
            position = y(Fraction(tick * MILLION))
            body += _rule(left, width - right, position)
            body += _text(left - 8, position + 4, str(tick), anchor="end", size=12)
        body += _line([(axis.x(at), y(value)) for at, value in enumerate(by_date)], "orange")
        body += _line(
            [(axis.x(at), y(value)) for at, value in enumerate(by_pickup)], "blue", dashed=True
        )
        for at, month in enumerate(months):
            january = month[5:7] == "01"
            first, second = by_date[at], by_pickup[at]
            name = month_name(month)
            body += _square(
                axis.x(at),
                y(second),
                9 if january else minor,
                "blue",
                f"{name}, {BY_PICKUP.lower()}: {_millions(second)} millones",
            )
            body += _dot(
                axis.x(at),
                y(first),
                5.5 if january else minor / 2,
                "orange",
                f"{name}, {BY_DATE.lower()}: {_millions(first)} millones",
            )
            if january:
                body += _text(
                    axis.x(at),
                    y(first) - 11,
                    _millions(first),
                    anchor="start" if at == 0 else "middle",
                    color="ink",
                    bold=True,
                    size=14,
                )
        size = 12 if width == WIDE else 11
        return height, body + _month_labels(axis, months, height - bottom + 20, size)

    januaries = ", ".join(
        f"{_millions(facts.cost[month].by_date)} en {month_name(month)}"
        for month in facts.januaries
    )
    label = (
        "Dos líneas con los millones de COP por envío, de "
        f"{month_name(months[0])} a {month_name(months[-1])}. "
        f"{BY_DATE}: {januaries}, con una mediana de {_millions(facts.cost_median)}. "
        f"{BY_PICKUP}: siempre entre {_millions(min(by_pickup))} y {_millions(max(by_pickup))}."
    )
    table = _table(
        ("Mes", f"{BY_DATE} (COP)", f"{BY_PICKUP} (COP)"),
        [
            (month_name(month), figure(first, 0), figure(second, 0))
            for month, first, second in zip(months, by_date, by_pickup, strict=True)
        ],
    )
    legend = _legend(
        (
            (_line([(0, 7), (34, 7)], "orange") + _dot(17, 7, 4.5, "orange", ""), BY_DATE),
            (
                _line([(0, 7), (34, 7)], "blue", dashed=True) + _square(17, 7, 8, "blue", ""),
                BY_PICKUP,
            ),
        )
    )
    return _chart(draw, label, table, legend)
