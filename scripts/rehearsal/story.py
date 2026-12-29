"""Datos de la historia que cuenta la página: consultas, contenido y cifras derivadas.

``fetch`` lee ``core`` y ``marts`` con siete consultas de solo lectura. ``build`` forma el bloque
``story`` de ``results.json``: recuentos como enteros; importes, kilómetros y segundos, como el
texto que da la base. ``facts`` calcula las cifras derivadas como fracciones exactas y ``figure``
las redondea una sola vez, al escribirlas.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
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


def _missing(rows: Mapping[str, Sequence[Row]]) -> list[str]:
    """Consultas sin filas, con datos nulos, con divisores a cero o con filas de más o de menos."""
    problems = []
    for name, message in MESSAGES.items():
        found = rows.get(name) or []
        if not found:
            problems.append(f"{message} {name}: sin filas")
        for row in found:
            for column, value in row.items():
                if value is None:
                    problems.append(f"{message} {name}: {column} sin dato")
                elif column in DIVISORS and Fraction(value) <= 0:
                    problems.append(f"{message} {name}: {column} es {value}; se espera más de 0")
    if problems:
        return problems
    for name, (column, expected) in _keys(rows).items():
        found = [row[column] for row in rows[name]]
        if sorted(found) != sorted(expected):
            wrong = sorted(set(found) ^ set(expected)) or ["filas repetidas"]
            problems.append(f"{MESSAGES[name]} {name}: no cuadra {', '.join(wrong)}")
    return problems


def _pick(row: Row, *columns: str) -> Row:
    return {column: row[column] for column in columns}


def build(rows: Mapping[str, Sequence[Row]]) -> tuple[Row, list[str]]:
    """Bloque ``story`` y sus problemas. Si falta un dato, el bloque sale vacío."""
    problems = _missing(rows)
    if problems:
        return {}, problems
    period, reasons = rows["period"][0], rows["reasons"][0]
    first_day, last_day = period["first_day"], period["last_day"]
    mart = {row["month"]: row for row in rows["service_mart"]}
    service = sorted(rows["service_months"], key=lambda row: row["month"])
    complete = [row for row in service if _is_complete(row["month"], last_day)]
    if period["closed"] == period["otif"]:
        return {}, ["M1 period: sin incumplimientos que explicar"]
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
    return {
        "period": _pick(period, "first_day", "last_day", "shipments", "closed", "otif"),
        "sources": [
            {
                **_pick(row, "month", "closed", "otif"),
                "mart_closed": mart[row["month"]]["closed"],
                "mart_otif": mart[row["month"]]["otif"],
            }
            for row in service
        ],
        "messages": messages,
    }, []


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


def facts(story: Mapping[str, Any]) -> Facts:
    """Cifras derivadas del bloque ``story``, sin redondear."""
    m1, m2, m3, m4 = (story["messages"][name] for name in ("M1", "M2", "M3", "M4"))
    period, reasons = story["period"], m1["values"]
    unmet = period["closed"] - period["otif"]

    low = [row for row in m2["series"] if _is_low(row["month"])]
    rest = [row for row in m2["series"] if not _is_low(row["month"])]

    tariffs = {row["tariff"]: _tariff(row) for row in m3["series"]}

    cost = {
        row["month"]: CostMonth(
            by_date=Fraction(row["mart_cost"]) / row["shipments"],
            by_pickup=Fraction(row["cost_by_pickup"]) / row["with_cost"],
        )
        for row in m4["series"]
    }
    cost_median = median(month.by_date for month in cost.values())
    by_pickup = median(month.by_pickup for month in cost.values())
    shipments = sum(row["shipments"] for row in m4["series"])

    return Facts(
        otif=Fraction(period["otif"], period["closed"]),
        unmet=unmet,
        unmet_share=Fraction(unmet, period["closed"]),
        late_share=Fraction(reasons["late"], unmet),
        undelivered_share=Fraction(reasons["undelivered"], unmet),
        incomplete_share=Fraction(reasons["incomplete"], unmet),
        no_promise_share=Fraction(reasons["no_promise"], unmet),
        late_median_hours=Fraction(reasons["late_median_seconds"]) / 3600,
        service={row["month"]: _service([row]) for row in m2["series"]},
        low_service=_service(low),
        rest_service=_service(rest),
        service_drop=_service(rest) - _service(low),
        tariffs=tariffs,
        cost_gap=tariffs["high"].cost_per_km / tariffs["low"].cost_per_km - 1,
        service_gap=tariffs["low"].service - tariffs["high"].service,
        cost=cost,
        cost_median=cost_median,
        cost_median_by_pickup=by_pickup,
        januaries={
            row["month"]: January(
                jump=cost[row["month"]].by_date / cost_median - 1,
                jump_by_pickup=cost[row["month"]].by_pickup / by_pickup - 1,
                from_december=Fraction(row["from_december"]) / Fraction(row["amount"]),
            )
            for row in m4["values"]["january"]
        },
        cost_shipments=shipments,
        cost_per_shipment=sum(Fraction(row["mart_cost"]) for row in m4["series"]) / shipments,
    )
