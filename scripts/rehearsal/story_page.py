"""HTML de la página principal: qué dicen los datos del ensayo, en cuatro mensajes.

No calcula indicadores: escribe lo que dan ``story.facts`` y los resultados del ensayo. Ninguna
cifra de resultados está escrita a mano. Lo que se dice con palabras, como «tres de cada diez» o
«más de la mitad», lo cubre una condición de ``story``; si deja de cumplirse, no hay página.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from html import escape
from typing import Any

from scripts.rehearsal import charts, story, theme
from scripts.rehearsal.charts import Chart, percent
from scripts.rehearsal.checks import NO_DATA
from scripts.rehearsal.story import Facts, figure

TITLE = "Nexora: qué dicen los datos del servicio y del costo"
# Las tres capturas que resumen la prueba técnica.
IMAGES: tuple[str, ...] = (
    "operations-overview.png",
    "commercial-profitability.png",
    "data-quality.png",
)
MONTHS = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)

STYLE = """
.keys { display: grid; grid-template-columns: repeat(4, 1fr); gap: 28px; margin: 44px 0 0;
  padding: 0; list-style: none; }
.keys a { display: block; height: 100%; padding-top: 14px; border-top: 2px solid var(--navy-line);
  text-decoration: none; }
.keys a:hover { border-color: var(--white); }
.keys strong { display: block; margin-bottom: 8px; font: 400 36px/1.1 Georgia, serif; }
.keys span { display: block; color: var(--navy-key); font-size: 16px; line-height: 1.45; }
.msg { padding: 64px 0 56px; border-bottom: 1px solid var(--line); }
.day { white-space: nowrap; }
.num { margin: 0 0 6px; color: var(--muted); font-size: 15px; }
.msg h2, .pl h2 { max-width: 26em; font-size: clamp(25px, 3vw, 34px); line-height: 1.22; }
.cols { display: grid; grid-template-columns: minmax(0, 1.75fr) minmax(0, 1fr); gap: 56px;
  margin-top: 30px; }
figcaption { margin-bottom: 14px; font-weight: 600; }
.wide, .narrow { width: 100%; height: auto; font-family: inherit; }
.wide { display: block; }
.narrow { display: none; }
.key { display: flex; flex-wrap: wrap; gap: 4px 20px; margin: 0 0 8px; font-size: 15px; }
.key span { display: inline-flex; align-items: center; gap: 8px; }
.mark { flex: none; }
.src { margin: 14px 0 6px; color: var(--muted); font-size: 14px; }
.read h3 { margin: 0 0 4px; font-size: 16px; }
.read p { margin: 0 0 22px; }
.read .lim { color: var(--muted); font-size: 16px; }
.tw { overflow-x: auto; }
.tw table { font-size: 14px; }
.tw th, .tw td { padding: 5px 18px 5px 0; text-align: right; }
.tw th:first-child { font-weight: 400; text-align: left; white-space: nowrap; }
.tw thead th, .tw thead th:first-child { font-weight: 600; }
.pl { padding: 60px 0; }
.alt { background: var(--soft); }
.how > * { max-width: 46em; }
.how p { margin: 14px 0 0; overflow-wrap: anywhere; }
.facts { display: grid; grid-template-columns: repeat(4, 1fr); gap: 28px; margin: 30px 0; }
.facts div { display: flex; flex-direction: column; }
.facts dt { font: 400 30px/1.2 Georgia, serif; }
.facts dd { margin: 4px 0 0; color: var(--body); font-size: 15px; }
.shots { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; margin: 0 0 28px; }
.shots a { font-size: 15px; }
.shots img { display: block; width: 100%; height: 210px; object-fit: cover; object-position: top;
  background: var(--white); border: 1px solid var(--frame); border-radius: 6px; }
@media (max-width: 860px) {
  .cols { grid-template-columns: minmax(0, 1fr); gap: 30px; }
  .keys, .facts { grid-template-columns: 1fr 1fr; }
  .shots { grid-template-columns: 1fr; }
  .msg { padding: 44px 0 36px; }
}
@media (max-width: 520px) {
  .wide { display: none; }
  .narrow { display: block; }
  .keys { grid-template-columns: 1fr; gap: 22px; }
}
@media print {
  .msg, .facts, .shots a { break-inside: avoid; }
  .msg, .pl { padding: 24px 0; }
  .cols { gap: 16px; }
  .shots { grid-template-columns: repeat(3, 1fr); margin: 0; }
  .shots img { height: 130px; }
  .btn { display: none; }
  .wide { display: block; }
  .narrow { display: none; }
}
"""


def _count(value: int) -> str:
    return figure(Fraction(value), 0)


def _month(month: str) -> str:
    """Mes escrito: ``2025-01`` es «enero de 2025»."""
    return f"{MONTHS[int(month[5:7]) - 1]} de {month[:4]}"


def _days(period: Sequence[str]) -> str:
    first, last = (f'<span class="day">{day}</span>' for day in period)
    return f"recogidos entre el {first} y el {last}"


def _message(
    number: int,
    title: str,
    caption: str,
    chart: Chart,
    source: str,
    reading: tuple[str, str, str],
) -> str:
    """Un bloque: titular, gráfico con su base y tabla, y cómo leerlo."""
    meaning, advice, limit = reading
    return f"""<section class="msg" id="m{number}">
<p class="num">Mensaje {number}</p>
<h2>{title}</h2>
<div class="cols">
<figure>
<figcaption>{caption}</figcaption>
{chart.legend}{chart.svg}
<p class="src">{source}</p>
{chart.table}
</figure>
<div class="read">
<h3>Qué significa</h3>
<p>{meaning}</p>
<h3>Ejemplo de recomendación</h3>
<p>{advice}</p>
<h3>Límite</h3>
<p class="lim">{limit}</p>
</div>
</div>
</section>"""


def _reasons(block: Mapping[str, Any], facts: Facts) -> str:
    message = block["messages"]["M1"]
    return _message(
        1,
        "Tres de cada diez envíos no cumplen lo prometido, y el motivo principal es el retraso",
        f"Motivo de los {_count(facts.unmet)} envíos que no cumplieron, en % de esos envíos",
        charts.reasons(block),
        f"{_count(message['rows']['closed'])} envíos cerrados, {_days(message['period'])}.",
        (
            f"El {percent(facts.otif)} de los envíos llega completo y a tiempo. Del resto, más de "
            "la mitad sí se entrega, pero tarde: el retraso mediano es de "
            f"{figure(facts.late_median_hours, 1)} horas.",
            f"Atender primero la puntualidad: los tardíos son el {percent(facts.late_share)} de "
            "los incumplimientos; los que llegan a tiempo pero incompletos, el "
            f"{percent(facts.incomplete_share)}.",
            "Muestra en qué fallan los envíos, no por qué se retrasan.",
        ),
    )


def _service(block: Mapping[str, Any], facts: Facts) -> str:
    message = block["messages"]["M2"]
    first, last = message["period"]
    complete = {row["month"] for row in message["series"]}
    excluded = "".join(
        f" Se excluye {_month(row['month'])}, incompleto."
        for row in block["sources"]
        if row["month"] not in complete
    )
    return _message(
        2,
        "El servicio cae en los mismos cuatro meses cada año",
        "Envíos completos y a tiempo, por mes de recogida",
        charts.service(block),
        f"{_count(message['rows']['closed'])} envíos cerrados, recogidos de {_month(first)} a "
        f"{_month(last)}.{excluded}",
        (
            f"En esos meses cumple el {percent(facts.low_service)} de los envíos, frente al "
            f"{percent(facts.rest_service)} del resto: {figure(100 * facts.service_drop, 1)} "
            "puntos menos. Diciembre, el mes con más envíos, no muestra esa caída.",
            "Preparar esos cuatro meses con antelación: más holgura en las fechas prometidas y "
            "seguimiento diario.",
            "Son casi dos años, y noviembre solo se ve completo una vez. Coincide con esos meses, "
            "pero no demuestra la causa.",
        ),
    )


def _tariffs(block: Mapping[str, Any], facts: Facts) -> str:
    message, groups = block["messages"]["M3"], facts.tariffs
    carriers = sum(group.carriers for group in groups.values())
    return _message(
        3,
        "Pagar más al transportista no viene con mejor servicio",
        f"{carriers} transportistas externos, agrupados por tarifa",
        charts.tariffs(block),
        f"{_count(message['rows']['closed'])} envíos cerrados para el cumplimiento y "
        f"{_count(message['rows']['settled'])} con liquidación para el costo, "
        f"{_days(message['period'])}. El costo por km usa los kilómetros de la ruta; no es un KPI "
        "del catálogo.",
        (
            f"Los {groups['high'].carriers} más caros cuestan un "
            f"{figure(100 * facts.cost_gap, 0)}\u00a0% más por kilómetro que los "
            f"{groups['low'].carriers} más baratos, y cumplen prácticamente igual.",
            "Revisar las tarifas altas al renovar contratos y ligar una parte del pago a la "
            "puntualidad.",
            "Compara grupos de rutas de longitud parecida, no los mismos envíos. La diferencia de "
            f"cumplimiento, {figure(abs(100 * facts.service_gap), 1)} puntos, cabe en el azar.",
        ),
    )


def _costs(block: Mapping[str, Any], facts: Facts) -> str:
    message = block["messages"]["M4"]
    first, last = message["period"]
    return _message(
        4,
        "El salto del costo en enero es del calendario, no de la operación",
        "Costo por envío, contado de dos maneras",
        charts.costs(block),
        f"{_month(first).capitalize()} a {_month(last)}: {_count(message['rows']['shipments'])} "
        f"envíos. Costo medio: {figure(facts.cost_per_shipment / charts.MILLION, 2)} millones de "
        f"COP por envío. No cuentan {_count(message['rows']['without_cost'])} envíos sin ningún "
        "movimiento económico.",
        (
            "En enero se liquidan muchos envíos de diciembre, el mes de más volumen, y se recogen "
            "menos. El costo de los transportistas externos lleva la fecha de liquidación; el de "
            "la flota propia, la de recogida. Si cada costo se asigna al mes de su envío, el salto "
            "desaparece.",
            "No recortar gastos por el dato de enero. Mirar el costo por mes de recogida para "
            "decidir.",
            "Pesos colombianos sintéticos. El costo no incluye el recargo de combustible de los "
            "transportistas ni el mantenimiento o la depreciación de la flota.",
        ),
    )


def _header(block: Mapping[str, Any], facts: Facts, day: str) -> str:
    cards = (
        (
            percent(facts.otif),
            "de los envíos llega completo y a tiempo. El retraso es el fallo principal.",
        ),
        (
            f"{figure(-100 * facts.service_drop, 1)} puntos",
            "de cumplimiento en abril, mayo, octubre y noviembre, frente al resto de meses.",
        ),
        (
            f"+{figure(100 * facts.cost_gap, 0)}\u00a0%",
            "cuestan por km los transportistas más caros, con un cumplimiento parecido.",
        ),
        ("Enero", "parece más caro solo por la fecha en que se liquidan los envíos."),
    )
    items = "\n".join(
        f'<li><a href="#m{number}"><strong>{value}</strong> <span>{detail}</span></a></li>'
        for number, (value, detail) in enumerate(cards, start=1)
    )
    return f"""<header class="hero"><div class="w">
<p class="warn"><b>Nexora es una empresa ficticia y los datos son sintéticos.</b> Ensayo puntual
del <span class="day">{day}</span>, no un servicio en marcha. Esta página muestra cómo se analiza y se cuenta un
resultado; no describe un negocio real.</p>
<h1>Nexora incumple tres de cada diez envíos, sobre todo por retraso, y las tarifas más altas no
traen mejor servicio</h1>
<p class="sub">Casi dos años de operación, {_count(block["period"]["shipments"])} envíos y cuatro
mensajes para decidir dónde mirar primero.</p>
<ol class="keys">
{items}
</ol>
</div></header>"""


def _reading(results: Mapping[str, Any], moment: str, repo: str) -> str:
    period = results["story"]["period"]
    commit, run_id = escape(results["commit"]), escape(results["run_id"])
    return f"""<section class="pl"><div class="w how">
<h2>Cómo leer estas cifras</h2>
<p><b>Cumplir</b> es entregar completo y dentro de la fecha prometida (OTIF). Solo cuentan los
envíos cerrados: {_count(period["closed"])} de los {_count(period["shipments"])}
{_days((period["first_day"], period["last_day"]))}.</p>
<p>Los patrones los pone el programa que genera los datos. El análisis los encuentra, pero no
demuestra causas, y las recomendaciones son ejemplos.</p>
<p>Las cifras se calcularon en este ensayo. Las diferencias se calculan antes de redondear. En el
costo medio por envío, el costo es el registrado en esos meses y los envíos, los recogidos en
ellos. Si un titular deja de ser cierto, la página no se actualiza.</p>
<p>Ensayo del {moment}. Commit <a href="{escape(repo)}/commit/{commit}">{commit}</a>, ejecución
<a href="{escape(repo)}/actions/runs/{run_id}">{run_id}</a>.</p>
</div></section>"""


def _rules(outcomes: Sequence[str]) -> str:
    """Reglas que no cumplen y reglas sin dato, contadas."""
    unmet, unknown = outcomes.count("no cumple"), outcomes.count(NO_DATA)
    text = f"reglas de calidad no {'cumple' if unmet == 1 else 'cumplen'}"
    if unknown:
        text += " y una no tiene dato" if unknown == 1 else f" y {unknown} no tienen dato"
    return text


def _platform(
    results: Mapping[str, Any],
    outcomes: Sequence[str],
    images: Mapping[str, Mapping[str, Any]],
    technical: str,
) -> str:
    """Resumen de la prueba técnica, con enlace a su página."""
    dbt, states = results["dbt"], [row["state"] for row in results["dags"]]
    facts = (
        (f"{states.count('success')} de {len(states)}", "procesos de datos terminaron bien"),
        (
            _count(dbt["total"]),
            "pasos de transformación y prueba, sin errores y con "
            f"{_count(len(dbt['warnings']))} avisos",
        ),
        (
            _count(results["quality"]["score"]["rows_evaluated"]),
            "evaluaciones de filas, sumando todas las reglas",
        ),
        (
            f"{outcomes.count('no cumple')} de {len(outcomes)}",
            f"{_rules(outcomes)}: los datos traen errores a propósito",
        ),
    )
    figures = "\n".join(f"<div><dt>{value}</dt><dd>{detail}</dd></div>" for value, detail in facts)
    shots = "\n".join(
        f'<a href="{name}"><img src="{name}" alt="Dashboard {title} en Superset">{title}</a>'
        for name, title in ((name, escape(images[name]["title"])) for name in IMAGES)
    )
    return f"""<section class="pl alt"><div class="w">
<h2>Detrás de la historia hay una plataforma que se construye desde cero y se comprueba</h2>
<dl class="facts">
{figures}
</dl>
<div class="shots">
{shots}
</div>
<p><a class="btn" href="{technical}">Ver la prueba técnica completa</a></p>
</div></section>"""


def render(
    results: Mapping[str, Any],
    images: Mapping[str, Mapping[str, Any]],
    outcomes: Sequence[str],
    *,
    moment: str,
    repo: str,
    technical: str,
) -> str:
    """HTML completo de la historia.

    ``outcomes`` es el resultado de cada regla de calidad; ``moment``, la fecha y la hora del
    ensayo ya escritas, y ``technical``, el archivo de la página con la prueba técnica.
    """
    block = results["story"]
    facts = story.facts(block)
    messages = "\n".join(
        (
            _reasons(block, facts),
            _service(block, facts),
            _tariffs(block, facts),
            _costs(block, facts),
        )
    )
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{TITLE}</title>
<style>{theme.STYLE}{STYLE}</style>
</head>
<body>
{_header(block, facts, moment[:10])}
<main>
<div class="w">
{messages}
</div>
{_reading(results, moment, repo)}
{_platform(results, outcomes, images, technical)}
</main>
</body>
</html>
"""
