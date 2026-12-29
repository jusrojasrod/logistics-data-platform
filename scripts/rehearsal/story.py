"""Datos de la historia que cuenta la página: consultas, contenido y cifras derivadas.

``fetch`` lee ``core`` y ``marts`` con siete consultas de solo lectura. ``build`` forma el bloque
``story`` de ``results.json``: recuentos como enteros; importes, kilómetros y segundos, como el
texto que da la base. ``facts`` calcula las cifras derivadas como fracciones exactas y ``figure``
las redondea una sola vez, al escribirlas.

Cada titular tiene condiciones que deben cumplirse. ``build`` las comprueba y ``verdict`` las repite
sobre el bloque guardado, sin leer el resultado anterior. Si alguna falla, no se publica.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from math import isqrt
from statistics import median
from typing import Any

Row = dict[str, Any]
Query = Callable[[str, str], list[Row]]

DATABASE = "nexora"
# Meses con el costo completo: después de septiembre de 2026 faltan liquidaciones.
COST_FROM = "2025-01-01"
COST_TO = "2026-09-01"
# Abril, mayo, octubre y noviembre.
LOW_MONTHS = frozenset({4, 5, 10, 11})
TARIFFS = ("low", "middle", "high")
JANUARIES = ("2025-01-01", "2026-01-01")
# Valor crítico del 95 % en una distribución normal.
Z95 = Fraction(196, 100)
SERVICE_MARGIN = Fraction(3, 100)

QUERIES: dict[str, str] = {
    # Periodo y OTIF total (OP-01).
    "period": """
select
    min(pickup_date) as first_day,
    max(pickup_date) as last_day,
    count(*) as shipments,
    count(*) filter (where closed_flag) as closed,
    count(*) filter (where otif_flag) as otif
from core.fact_shipments
""",
    # M1. Motivos de los envíos cerrados que no cumplen. Suman todos los incumplimientos.
    "reasons": """
select
    count(*) filter (where delivered_at is not null and on_time_flag is false) as late,
    count(*) filter (where delivered_at is null) as undelivered,
    count(*) filter (where delivered_at is not null and on_time_flag) as incomplete,
    count(*) filter (where delivered_at is not null and on_time_flag is null) as no_promise,
    (percentile_cont(0.5) within group (
        order by extract(epoch from delivered_at - promised_delivery_ts)
    ) filter (where on_time_flag is false and delivered_at is not null))::numeric::text
        as late_median_seconds
from core.fact_shipments
where closed_flag and otif_flag is not true
""",
    # M2. Servicio por mes de recogida, desde core.
    "service_months": """
select
    date_trunc('month', pickup_date)::date as month,
    count(*) as shipments,
    count(*) filter (where closed_flag) as closed,
    count(*) filter (where otif_flag) as otif
from core.fact_shipments
group by 1
order by 1
""",
    # Contraste de M1 y M2: lo mismo, desde el mart.
    "service_mart": """
select
    date_trunc('month', pickup_date)::date as month,
    sum(closed_shipments)::bigint as closed,
    sum(otif_shipments)::bigint as otif
from marts.mart_operations
group by 1
order by 1
""",
    # M3. Transportistas externos por índice de tarifa.
    "tariff_groups": """
with settled as (
    select shipment_id, sum(payable_amount - deduction_amount) as cost
    from core.fact_carrier_settlements
    group by shipment_id
)

select
    case when c.rate_index <= 0.95 then 'low' when c.rate_index < 1.20 then 'middle' else 'high' end
        as tariff,
    count(distinct c.carrier_id) as carriers,
    count(*) filter (where f.closed_flag) as closed,
    count(*) filter (where f.otif_flag) as otif,
    (sum(r.distance_km) filter (where f.closed_flag))::text as closed_km,
    count(s.shipment_id) as settled,
    sum(s.cost)::text as cost,
    (sum(r.distance_km) filter (where s.shipment_id is not null))::text as settled_km
from core.fact_shipments as f
inner join core.dim_carrier as c on f.carrier_key = c.carrier_key
inner join core.dim_route as r on f.route_key = r.route_key
left join settled as s on f.shipment_id = s.shipment_id
where c.carrier_type = 'third_party'
group by 1
""",
    # M4 y FI-07. Costo con la fecha de cada costo (mart y core, para contrastar) y por mes de recogida.
    "cost_months": f"""
with costs as (
    select shipment_id, settled_date as cost_date, payable_amount - deduction_amount as amount,
        currency_code
    from core.fact_carrier_settlements
    union all
    select shipment_id, cost_date, cost_amount, currency_code
    from core.fact_shipment_costs
),

by_date as (
    select date_trunc('month', cost_date)::date as month, sum(amount) as amount
    from costs
    where currency_code = 'COP'
    group by 1
),

by_pickup as (
    select date_trunc('month', f.pickup_date)::date as month, sum(costs.amount) as amount,
        count(distinct f.shipment_id) as with_cost
    from costs
    inner join core.fact_shipments as f on costs.shipment_id = f.shipment_id
    where costs.currency_code = 'COP'
    group by 1
),

mart as (
    select month, sum(shipment_count)::bigint as shipments,
        sum(carrier_cost_amount + own_fleet_cost_amount) as amount
    from marts.mart_commercial
    where currency_code = 'COP'
    group by 1
),

picked_up as (
    select date_trunc('month', pickup_date)::date as month, count(*) as picked_up
    from core.fact_shipments
    group by 1
)

select
    mart.month,
    picked_up.picked_up,
    by_pickup.with_cost,
    mart.shipments,
    mart.amount::text as mart_cost,
    by_date.amount::text as cost_by_date,
    by_pickup.amount::text as cost_by_pickup
from mart
inner join picked_up on mart.month = picked_up.month
inner join by_date on mart.month = by_date.month
inner join by_pickup on mart.month = by_pickup.month
where mart.month between '{COST_FROM}' and '{COST_TO}'
order by 1
""",
    # M4. Qué parte de lo liquidado en enero es de recogidas de diciembre.
    "january_settled": f"""
select
    date_trunc('month', s.settled_date)::date as month,
    count(*) as settlements,
    sum(s.payable_amount - s.deduction_amount)::text as amount,
    (sum(s.payable_amount - s.deduction_amount) filter (
        where date_trunc('month', f.pickup_date)
            = date_trunc('month', s.settled_date) - interval '1 month'
    ))::text as from_december
from core.fact_carrier_settlements as s
inner join core.fact_shipments as f on s.shipment_id = f.shipment_id
where extract(month from s.settled_date) = 1
    and s.settled_date >= '{COST_FROM}' and s.settled_date < '{COST_TO}'
group by 1
order by 1
""",
}

# Mensaje al que afecta cada consulta si no trae datos.
MESSAGES: dict[str, str] = {
    "period": "M1",
    "reasons": "M1",
    "service_months": "M2",
    "service_mart": "M2",
    "tariff_groups": "M3",
    "cost_months": "M4",
    "january_settled": "M4",
}
# Divisores: con un cero no hay cifra que calcular.
DIVISORS = frozenset(
    {
        "closed",
        "closed_km",
        "settled",
        "settled_km",
        "cost",
        "shipments",
        "with_cost",
        "mart_cost",
        "cost_by_pickup",
        "amount",
    }
)


@dataclass(frozen=True)
class Tariff:
    """Un grupo de transportistas externos. El costo es solo de envíos con liquidación."""

    carriers: int
    closed: int
    settled: int
    service: Fraction
    cost_per_km: Fraction
    distance: Fraction


@dataclass(frozen=True)
class CostMonth:
    """Costo por envío de un mes, contado de las dos maneras."""

    by_date: Fraction
    by_pickup: Fraction


@dataclass(frozen=True)
class January:
    """Un enero frente a la mediana, y qué parte de lo liquidado se recogió en diciembre."""

    jump: Fraction
    jump_by_pickup: Fraction
    from_december: Fraction


@dataclass(frozen=True)
class Facts:
    """Cifras derivadas, exactas. Las proporciones van de 0 a 1."""

    otif: Fraction
    unmet: int
    unmet_share: Fraction
    late_share: Fraction
    undelivered_share: Fraction
    incomplete_share: Fraction
    no_promise_share: Fraction
    late_median_hours: Fraction
    service: Mapping[str, Fraction]
    low_service: Fraction
    rest_service: Fraction
    service_drop: Fraction
    tariffs: Mapping[str, Tariff]
    cost_gap: Fraction
    service_gap: Fraction
    cost: Mapping[str, CostMonth]
    cost_median: Fraction
    cost_median_by_pickup: Fraction
    januaries: Mapping[str, January]
    cost_shipments: int
    cost_per_shipment: Fraction


def fetch(run_query: Query) -> dict[str, list[Row]]:
    """Resultado de las siete consultas."""
    return {name: run_query(DATABASE, statement) for name, statement in QUERIES.items()}


def figure(value: Fraction, digits: int) -> str:
    """Cifra en español, redondeada una sola vez desde el valor exacto."""
    scaled = value * 10**digits
    units = (abs(scaled.numerator) * 2 + scaled.denominator) // (2 * scaled.denominator)
    whole, rest = divmod(units, 10**digits)
    sign = "−" if scaled < 0 and units else ""
    text = f"{whole:,}".replace(",", "\u00a0")
    return f"{sign}{text},{rest:0{digits}d}" if digits else f"{sign}{text}"


def _months(first: str, last: str) -> list[str]:
    """Primer día de cada mes entre dos fechas, con los dos extremos."""
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    numbers = range(start.year * 12 + start.month - 1, end.year * 12 + end.month)
    return [date(number // 12, number % 12 + 1, 1).isoformat() for number in numbers]


def _is_complete(month: str, last_day: str) -> bool:
    """Un mes está completo si termina el último día de recogidas o antes."""
    start = date.fromisoformat(month)
    end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
    return end <= date.fromisoformat(last_day)


def _is_low(month: str) -> bool:
    return date.fromisoformat(month).month in LOW_MONTHS


def _keys(rows: Mapping[str, Sequence[Row]]) -> dict[str, tuple[str, Sequence[str]]]:
    """Columna que identifica cada fila y valores que deben estar, ni más ni menos."""
    period = rows["period"][0]
    service = _months(period["first_day"], period["last_day"])
    return {
        "service_months": ("month", service),
        "service_mart": ("month", service),
        "tariff_groups": ("tariff", TARIFFS),
        "cost_months": ("month", _months(COST_FROM, COST_TO)),
        "january_settled": ("month", JANUARIES),
    }


def _label(message: str) -> str:
    """El titular principal se apoya en M1 y M3, así que cae con cualquiera de los dos."""
    return f"{message} y titular principal" if message in ("M1", "M3") else message


def _missing(rows: Mapping[str, Sequence[Row]]) -> list[str]:
    """Consultas sin filas, con datos nulos, con divisores a cero o con filas de más o de menos."""
    problems = []
    for name, message in MESSAGES.items():
        label = _label(message)
        found = rows.get(name) or []
        if not found:
            problems.append(f"{label} {name}: sin filas")
        for row in found:
            for column, value in row.items():
                if value is None:
                    problems.append(f"{label} {name}: {column} sin dato")
                elif column in DIVISORS and Fraction(value) <= 0:
                    problems.append(f"{label} {name}: {column} es {value}; se espera más de 0")
    if problems:
        return problems
    for name, (column, expected) in _keys(rows).items():
        found = [row[column] for row in rows[name]]
        if sorted(found) != sorted(expected):
            wrong = sorted(set(found) ^ set(expected)) or ["filas repetidas"]
            problems.append(f"{_label(MESSAGES[name])} {name}: no cuadra {', '.join(wrong)}")
    return problems


def _pick(row: Row, *columns: str) -> Row:
    return {column: row[column] for column in columns}


def build(rows: Mapping[str, Sequence[Row]]) -> tuple[Row, list[str]]:
    """Bloque ``story`` y sus problemas: datos que faltan, con el bloque vacío, o condiciones."""
    problems = _missing(rows)
    if problems:
        return {}, problems
    period, reasons = rows["period"][0], rows["reasons"][0]
    first_day, last_day = period["first_day"], period["last_day"]
    mart = {row["month"]: row for row in rows["service_mart"]}
    service = sorted(rows["service_months"], key=lambda row: row["month"])
    complete = [row for row in service if _is_complete(row["month"], last_day)]
    if period["closed"] == period["otif"]:
        return {}, [f"{_label('M1')} period: sin incumplimientos que explicar"]
    low = [row for row in complete if _is_low(row["month"])]
    if not low or len(low) == len(complete):
        return {}, ["M2 service_months: no hay meses completos que comparar"]
    tariffs = {row["tariff"]: row for row in rows["tariff_groups"]}
    costs = sorted(rows["cost_months"], key=lambda row: row["month"])
    januaries = sorted(rows["january_settled"], key=lambda row: row["month"])
    shipments = sum(row["shipments"] for row in costs)
    messages: Row = {
        "M1": {
            "period": [first_day, last_day],
            "rows": {"closed": period["closed"]},
            "values": _pick(
                reasons, "late", "undelivered", "incomplete", "no_promise", "late_median_seconds"
            ),
            "series": [],
            "checks": [],
        },
        "M2": {
            "period": [complete[0]["month"][:7], complete[-1]["month"][:7]],
            "rows": {"closed": sum(row["closed"] for row in complete)},
            "values": {},
            "series": [_pick(row, "month", "shipments", "closed", "otif") for row in complete],
            "checks": [],
        },
        "M3": {
            "period": [first_day, last_day],
            "rows": {
                "closed": sum(row["closed"] for row in tariffs.values()),
                "settled": sum(row["settled"] for row in tariffs.values()),
            },
            "values": {},
            "series": [
                _pick(
                    tariffs[name],
                    "tariff",
                    "carriers",
                    "closed",
                    "otif",
                    "closed_km",
                    "settled",
                    "cost",
                    "settled_km",
                )
                for name in TARIFFS
            ],
            "checks": [],
        },
        "M4": {
            "period": [COST_FROM[:7], COST_TO[:7]],
            "rows": {
                "shipments": shipments,
                "without_cost": sum(row["picked_up"] for row in costs) - shipments,
            },
            "values": {
                "january": [_pick(row, "month", "amount", "from_december") for row in januaries]
            },
            "series": [
                _pick(
                    row,
                    "month",
                    "picked_up",
                    "with_cost",
                    "shipments",
                    "mart_cost",
                    "cost_by_date",
                    "cost_by_pickup",
                )
                for row in costs
            ],
            "checks": [],
        },
    }
    story: Row = {
        "period": _pick(period, "first_day", "last_day", "shipments", "closed", "otif"),
        "sources": [
            {
                **_pick(row, "month", "closed", "otif"),
                "mart_closed": mart[row["month"]]["closed"],
                "mart_otif": mart[row["month"]]["otif"],
            }
            for row in service
        ],
        "checks": [],
        "messages": messages,
    }
    results = _evaluate(story)
    for item in results:
        target = messages.get(item.message, story)
        target["checks"].append(
            {"id": item.id, "value": item.value, "limit": item.limit, "ok": item.ok}
        )
    return story, _failures(results)


def _service(rows: Sequence[Row]) -> Fraction:
    """OTIF de varias filas juntas: suma entre suma, no media de porcentajes."""
    return Fraction(sum(row["otif"] for row in rows), sum(row["closed"] for row in rows))


def _tariff(row: Row) -> Tariff:
    return Tariff(
        carriers=row["carriers"],
        closed=row["closed"],
        settled=row["settled"],
        service=_service([row]),
        cost_per_km=Fraction(row["cost"]) / Fraction(row["settled_km"]),
        distance=Fraction(row["closed_km"]) / row["closed"],
    )


def _reason_facts(story: Mapping[str, Any]) -> Row:
    period, reasons = story["period"], story["messages"]["M1"]["values"]
    unmet = period["closed"] - period["otif"]
    return {
        "otif": Fraction(period["otif"], period["closed"]),
        "unmet": unmet,
        "unmet_share": Fraction(unmet, period["closed"]),
        "late_share": Fraction(reasons["late"], unmet),
        "undelivered_share": Fraction(reasons["undelivered"], unmet),
        "incomplete_share": Fraction(reasons["incomplete"], unmet),
        "no_promise_share": Fraction(reasons["no_promise"], unmet),
        "late_median_hours": Fraction(reasons["late_median_seconds"]) / 3600,
    }


def _month_facts(story: Mapping[str, Any]) -> Row:
    series = story["messages"]["M2"]["series"]
    low = _service([row for row in series if _is_low(row["month"])])
    rest = _service([row for row in series if not _is_low(row["month"])])
    return {
        "service": {row["month"]: _service([row]) for row in series},
        "low_service": low,
        "rest_service": rest,
        "service_drop": rest - low,
    }


def _tariff_facts(story: Mapping[str, Any]) -> Row:
    tariffs = {row["tariff"]: _tariff(row) for row in story["messages"]["M3"]["series"]}
    return {
        "tariffs": tariffs,
        "cost_gap": tariffs["high"].cost_per_km / tariffs["low"].cost_per_km - 1,
        "service_gap": tariffs["low"].service - tariffs["high"].service,
    }


def _cost_facts(story: Mapping[str, Any]) -> Row:
    message = story["messages"]["M4"]
    series = message["series"]
    cost = {
        row["month"]: CostMonth(
            by_date=Fraction(row["mart_cost"]) / row["shipments"],
            by_pickup=Fraction(row["cost_by_pickup"]) / row["with_cost"],
        )
        for row in series
    }
    by_date = median(month.by_date for month in cost.values())
    by_pickup = median(month.by_pickup for month in cost.values())
    settled = {row["month"]: row for row in message["values"]["january"]}
    shipments = sum(row["shipments"] for row in series)
    return {
        "cost": cost,
        "cost_median": by_date,
        "cost_median_by_pickup": by_pickup,
        "januaries": {
            month: January(
                jump=cost[month].by_date / by_date - 1,
                jump_by_pickup=cost[month].by_pickup / by_pickup - 1,
                from_december=Fraction(settled[month]["from_december"])
                / Fraction(settled[month]["amount"]),
            )
            for month in JANUARIES
        },
        "cost_shipments": shipments,
        "cost_per_shipment": sum(Fraction(row["mart_cost"]) for row in series) / shipments,
    }


def facts(story: Mapping[str, Any]) -> Facts:
    """Cifras derivadas del bloque ``story``, sin redondear."""
    return Facts(
        **_reason_facts(story), **_month_facts(story), **_tariff_facts(story), **_cost_facts(story)
    )


# --- Condiciones ----------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    """Resultado de una condición, con su valor y su límite ya escritos."""

    message: str
    id: str
    value: str
    limit: str
    ok: bool


Outcome = tuple[str, str, bool]


def _percent(value: Fraction) -> str:
    return f"{figure(100 * value, 2)} %"


def _add_months(day: date, months: int) -> date:
    number = day.year * 12 + day.month - 1 + months
    year, month = number // 12, number % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _period(story: Mapping[str, Any]) -> Outcome:
    first = date.fromisoformat(story["period"]["first_day"])
    last = date.fromisoformat(story["period"]["last_day"])
    end = last + timedelta(days=1)
    whole = 0
    while _add_months(first, whole + 1) <= end:
        whole += 1
    days = (end - _add_months(first, whole)).days
    novembers = sum(
        month[5:7] == "11" and _is_complete(month, last.isoformat())
        for month in _months(first.isoformat(), last.isoformat())
    )
    return (
        f"{whole} meses y {days} días de datos; noviembres completos: {novembers}",
        "de 22 a 24 meses, sin llegar, y 1 noviembre completo",
        22 <= whole < 24 and novembers == 1,
    )


def _sources(story: Mapping[str, Any]) -> Outcome:
    period, sources, series = story["period"], story["sources"], story["messages"]["M2"]["series"]
    costs = story["messages"]["M4"]["series"]
    wrong = [
        f"{row['month'][:7]}: {name} {row[name]} en core y {row[f'mart_{name}']} en mart_operations"
        for row in sources
        for name in ("closed", "otif")
        if row[name] != row[f"mart_{name}"]
    ]
    wrong += [
        f"{row['month'][:7]}: costo {row['cost_by_date']} en core y {row['mart_cost']} "
        "en mart_commercial"
        for row in costs
        if Fraction(row["cost_by_date"]) != Fraction(row["mart_cost"])
    ]
    wrong += [
        f"{name}: los meses suman {total} y el periodo tiene {period[name]}"
        for name in ("closed", "otif")
        if (total := sum(row[name] for row in sources)) != period[name]
    ]
    if [row["month"] for row in sources] != _months(period["first_day"], period["last_day"]):
        wrong.append("faltan o sobran meses de servicio")
    if [_pick(row, "month", "closed", "otif") for row in series] != [
        _pick(row, "month", "closed", "otif")
        for row in sources
        if _is_complete(row["month"], period["last_day"])
    ]:
        wrong.append("la serie de M2 no es la de los meses completos")
    if [row["month"] for row in costs] != _months(COST_FROM, COST_TO):
        wrong.append("faltan o sobran meses de costo")
    return "; ".join(wrong) or "iguales", "core y marts iguales", not wrong


def _unmet_share(story: Mapping[str, Any]) -> Outcome:
    share = _reason_facts(story)["unmet_share"]
    return _percent(share), "25 % o más y menos de 35 %", 25 <= 100 * share < 35


def _late_share(story: Mapping[str, Any]) -> Outcome:
    share = _reason_facts(story)["late_share"]
    return _percent(share), "más de 50 %", 100 * share > 50


def _reasons_total(story: Mapping[str, Any]) -> Outcome:
    reasons = story["messages"]["M1"]["values"]
    total = sum(reasons[name] for name in ("late", "undelivered", "incomplete", "no_promise"))
    unmet = _reason_facts(story)["unmet"]
    return f"los motivos suman {total}", f"{unmet} incumplimientos", total == unmet


def _low_months(story: Mapping[str, Any]) -> Outcome:
    service = _month_facts(story)["service"]
    low = max((share, month) for month, share in service.items() if _is_low(month))
    rest = min((share, month) for month, share in service.items() if not _is_low(month))
    return (
        f"{low[1][:7]} cumple {_percent(low[0])} y el menor del resto es {_percent(rest[0])} "
        f"({rest[1][:7]})",
        "por debajo",
        low[0] < rest[0],
    )


def _gap(story: Mapping[str, Any]) -> Outcome:
    drop = _month_facts(story)["service_drop"]
    return f"{figure(100 * drop, 2)} puntos menos", "3 puntos o más", 100 * drop >= 3


def _december_peak(story: Mapping[str, Any]) -> Outcome:
    # Cada periodo va de diciembre a noviembre y se nombra por el año de su diciembre.
    periods: dict[int, dict[str, int]] = {}
    for row in story["messages"]["M2"]["series"]:
        day = date.fromisoformat(row["month"])
        start = day.year if day.month == 12 else day.year - 1
        periods.setdefault(start, {})[row["month"]] = row["shipments"]
    parts, ok = [], len(periods) > 0
    for start, months in sorted(periods.items()):
        december = months.pop(f"{start}-12-01", None)
        month, most = max(months.items(), key=lambda item: item[1], default=("", None))
        if december is None or most is None:
            parts.append(f"{start}-12: sin meses que comparar")
            ok = False
            continue
        parts.append(f"{start}-12: {december} envíos; el mayor del resto, {most} ({month[:7]})")
        ok = ok and december > most
    return "; ".join(parts), "diciembre, el mes con más envíos de cada periodo", ok


def _cost_gap(story: Mapping[str, Any]) -> Outcome:
    gap = _tariff_facts(story)["cost_gap"]
    return f"{_percent(gap)} más por km", "20 % o más", 100 * gap >= 20


def _root(value: Fraction) -> Fraction:
    """Raíz con 12 decimales, solo para escribir los extremos del intervalo."""
    return Fraction(isqrt(value.numerator * 10**24 // value.denominator), 10**12)


def _service_interval(story: Mapping[str, Any]) -> Outcome:
    tariffs = _tariff_facts(story)["tariffs"]
    low, high = tariffs["low"], tariffs["high"]
    gap = low.service - high.service
    variance = sum(
        (group.service * (1 - group.service) / group.closed for group in (low, high)), Fraction(0)
    )
    # Cuadrado de la mitad del intervalo: se comparan cuadrados para no necesitar la raíz.
    half = Z95**2 * variance
    room = SERVICE_MARGIN - abs(gap)
    ok = gap**2 <= half and room > 0 and half < room**2
    width = _root(half)
    return (
        f"diferencia de {figure(100 * gap, 2)} puntos, de {figure(100 * (gap - width), 2)} "
        f"a {figure(100 * (gap + width), 2)}",
        "intervalo que incluya el 0 y quede dentro de ±3 puntos",
        ok,
    )


def _similar_distance(story: Mapping[str, Any]) -> Outcome:
    distances = [group.distance for group in _tariff_facts(story)["tariffs"].values()]
    spread = max(distances) / min(distances) - 1
    return f"{_percent(spread)} entre grupos", "menos de 5 %", 100 * spread < 5


def _januaries(story: Mapping[str, Any], name: str) -> dict[str, Fraction]:
    return {
        month[:7]: getattr(item, name) for month, item in _cost_facts(story)["januaries"].items()
    }


def _by_month(values: Mapping[str, Fraction]) -> str:
    return "; ".join(f"{month}: {_percent(value)}" for month, value in values.items())


def _january_jump(story: Mapping[str, Any]) -> Outcome:
    values = _januaries(story, "jump")
    ok = all(100 * value >= 15 for value in values.values())
    return _by_month(values), "15 % o más sobre la mediana en los dos eneros", ok


def _january_by_pickup(story: Mapping[str, Any]) -> Outcome:
    values = _januaries(story, "jump_by_pickup")
    ok = all(-5 < 100 * value < 5 for value in values.values())
    return _by_month(values), "entre −5 % y 5 %, sin llegar, en los dos eneros", ok


def _from_december(story: Mapping[str, Any]) -> Outcome:
    values = _januaries(story, "from_december")
    ok = all(100 * value > 50 for value in values.values())
    return _by_month(values), "más de 50 % en los dos eneros", ok


def _fewer_pickups(story: Mapping[str, Any]) -> Outcome:
    messages = story["messages"]
    before = {row["month"]: row["shipments"] for row in messages["M2"]["series"]}
    after = {row["month"]: row["picked_up"] for row in messages["M4"]["series"]}
    pairs = {
        january: (after[january], before[f"{int(january[:4]) - 1}-12-01"]) for january in JANUARIES
    }
    return (
        "; ".join(
            f"{month[:7]}: {january} y {december} en diciembre"
            for month, (january, december) in pairs.items()
        ),
        "menos recogidas que en diciembre en los dos eneros",
        all(january < december for january, december in pairs.values()),
    )


def _coverage(story: Mapping[str, Any]) -> Outcome:
    share, month = min(
        (Fraction(row["with_cost"], row["picked_up"]), row["month"])
        for row in story["messages"]["M4"]["series"]
    )
    return (
        f"{_percent(share)} de los envíos de {month[:7]} tiene costo",
        "90 % o más en cada mes",
        100 * share >= 90,
    )


ALL_MESSAGES = "Todos los mensajes"
CONDITIONS: dict[str, tuple[str, Callable[[Mapping[str, Any]], Outcome]]] = {
    "period": (ALL_MESSAGES, _period),
    "sources": (ALL_MESSAGES, _sources),
    "unmet_share": ("M1", _unmet_share),
    "late_share": ("M1", _late_share),
    "reasons_total": ("M1", _reasons_total),
    "low_months": ("M2", _low_months),
    "gap": ("M2", _gap),
    "december_peak": ("M2", _december_peak),
    "cost_gap": ("M3", _cost_gap),
    "service_interval": ("M3", _service_interval),
    "similar_distance": ("M3", _similar_distance),
    "january_jump": ("M4", _january_jump),
    "january_by_pickup": ("M4", _january_by_pickup),
    "from_december": ("M4", _from_december),
    "fewer_pickups": ("M4", _fewer_pickups),
    "coverage": ("M4", _coverage),
}


def _evaluate(story: Mapping[str, Any]) -> list[Check]:
    """Las 16 condiciones. Un dato que falta cuenta como condición incumplida."""
    results = []
    for name, (message, condition) in CONDITIONS.items():
        try:
            value, limit, ok = condition(story)
        except (ArithmeticError, LookupError, TypeError, ValueError, AttributeError) as error:
            value, limit, ok = f"sin datos ({type(error).__name__})", "un dato válido", False
        results.append(Check(message, name, value, limit, ok))
    return results


def _failures(results: Sequence[Check]) -> list[str]:
    return [
        f"{_label(item.message)} {item.id}: {item.value}; se espera {item.limit}"
        for item in results
        if not item.ok
    ]


def verdict(story: Mapping[str, Any]) -> list[str]:
    """Condiciones que no se cumplen en un bloque ya guardado. No lee su ``ok``."""
    return _failures(_evaluate(story))
