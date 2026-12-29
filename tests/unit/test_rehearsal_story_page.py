"""Pruebas de la página de la historia, con el resultado real de las consultas y con otro inventado."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from fractions import Fraction
from html import unescape
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

from scripts.rehearsal import story, story_page, theme

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "story_rows.json"
REPO = "https://github.com/example/platform"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
IMAGES = {name: {"title": f"Título {name}"} for name in story_page.IMAGES}
TAGS = re.compile(r"<[^>]+>")

# Lo único que puede repetirse con otros datos, y por qué.
FIXED: dict[str, str] = {
    "número de mensaje": r">Mensaje [1-4]<",
    "eje de M2, que no empieza en cero": r'text-anchor="end"[^>]*>(?:60|65|70|75|80) %<',
    "aviso del eje de M2": r"[Ee]l eje empieza en 60\s%",
    "eje de M4, en millones": r'text-anchor="end"[^>]*>[0-4]<',
    "meses del periodo": rf"(?i)\b(?:{'|'.join(story_page.MONTHS)}) de 20\d\d\b",
    "meses de gráficos y tablas": r"\b(?:ene|feb|mar|abr|may|jun|jul|ago|sep|oct|nov|dic) 20\d\d\b",
}


def _rows() -> dict[str, list[dict[str, Any]]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _other_rows() -> dict[str, list[dict[str, Any]]]:
    """Datos inventados que cumplen las 16 condiciones y no repiten ningún valor."""
    rows = _rows()
    for at, row in enumerate(rows["service_months"]):
        low = row["month"][5:7] in ("04", "05", "10", "11")
        row["shipments"] = 3 * row["shipments"] + 17 + at
        row["closed"] = row["shipments"] - 7
        # Cumplimiento: de 62 a 65 % en los cuatro meses y de 75 a 79 % en el resto.
        share = Fraction(6213 + 11 * at, 10000) if low else Fraction(7517 + 13 * at, 10000)
        row["otif"] = int(row["closed"] * share)
    rows["service_mart"] = [
        {key: row[key] for key in ("month", "closed", "otif")} for row in rows["service_months"]
    ]
    totals = {
        key: sum(row[key] for row in rows["service_months"])
        for key in ("shipments", "closed", "otif")
    }
    rows["period"] = [{"first_day": "2024-12-02", "last_day": "2026-11-16", **totals}]
    unmet = totals["closed"] - totals["otif"]
    late, undelivered, incomplete = (int(unmet * share) for share in (0.613, 0.207, 0.153))
    rows["reasons"] = [
        {
            "late": late,
            "undelivered": undelivered,
            "incomplete": incomplete,
            "no_promise": unmet - late - undelivered - incomplete,
            "late_median_seconds": "54321",
        }
    ]
    groups = {
        "low": (7, 9001, 6787, "41"),
        "middle": (16, 11003, 8261, "47"),
        "high": (8, 9203, 6890, "61"),
    }
    for row in rows["tariff_groups"]:
        carriers, closed, otif, cost = groups[row["tariff"]]
        settled = closed - 1203
        row.update(carriers=carriers, closed=closed, otif=otif, settled=settled)
        row.update(closed_km=str(closed * 811), settled_km=str(settled * 811))
        row["cost"] = str(settled * 811 * int(cost) * 101)
    shipments = {row["month"]: row["shipments"] for row in rows["service_months"]}
    for at, row in enumerate(rows["cost_months"]):
        picked_up = shipments[row["month"]]
        paid = picked_up - 101 - 3 * at
        january = row["month"][5:7] == "01"
        # Costo por envío, en COP: enero salta solo con la fecha de cada costo.
        by_date = 3_570_011 + 9_973 * at if january else 2_790_017 + 3_119 * at
        by_pickup = 2_850_023 + 2_311 * at
        row.update(picked_up=picked_up, with_cost=paid, shipments=paid)
        row.update(mart_cost=str(paid * by_date), cost_by_date=str(paid * by_date))
        row["cost_by_pickup"] = str(paid * by_pickup)
    for row in rows["january_settled"]:
        row.update(amount="7000000000", from_december="4400000000")
    return rows


def _results(rows: Mapping[str, Any]) -> dict[str, Any]:
    block, problems = story.build(rows)
    assert problems == []
    return {
        "commit": COMMIT,
        "run_id": "7000001",
        "dags": [{"state": "success"}] * 4,
        "dbt": {"total": 443, "warnings": [{}] * 12},
        "quality": {"score": {"rows_evaluated": 815916}},
        "story": json.loads(json.dumps(block)),
    }


OUTCOMES = ("no cumple",) * 4 + ("sin dato",) + ("cumple",) * 12


def _render(results: Mapping[str, Any], **changes: Any) -> str:
    options = {
        "outcomes": OUTCOMES,
        "moment": "2026-12-29 04:30:17 UTC",
        "repo": REPO,
        "technical": "rehearsal.html",
    } | changes
    return story_page.render(results, IMAGES, **options)


@pytest.fixture
def html() -> str:
    return _render(_results(_rows()))


def _visible(html: str) -> str:
    """Texto que se lee, sin etiquetas ni estilo y con los espacios unidos."""
    body = html.split("<body>")[1]
    return " ".join(unescape(TAGS.sub(" ", body)).split())


def _section(html: str, number: int) -> str:
    return html.split(f'<section class="msg" id="m{number}">')[1].split("</section>")[0]


def test_notice_with_its_date_comes_before_the_first_title(html: str) -> None:
    notice = _visible(html.split("<h1")[0] + "<h1")
    for text in (
        "Nexora es una empresa ficticia y los datos son sintéticos.",
        "Ensayo puntual del 2026-12-29 , no un servicio en marcha.",
        "no describe un negocio real",
    ):
        assert text in notice


@pytest.mark.parametrize(
    ("number", "source"),
    [
        (1, "49 432 envíos cerrados, recogidos entre el 2024-12-01 y el 2026-11-09"),
        (
            2,
            "48 929 envíos cerrados, recogidos de diciembre de 2024 a octubre de 2026. "
            "Se excluye noviembre de 2026, incompleto.",
        ),
        (
            3,
            "24 588 envíos cerrados para el cumplimiento y 22 311 con liquidación para el costo, "
            "recogidos entre el 2024-12-01 y el 2026-11-09",
        ),
        (
            4,
            "Enero de 2025 a septiembre de 2026: 42 214 envíos. Costo medio: 2,11 millones de COP "
            "por envío. No cuentan 1 606 envíos sin ningún movimiento económico.",
        ),
    ],
)
def test_every_message_has_its_base_example_and_limit(html: str, number: int, source: str) -> None:
    section = _section(html, number)
    assert source in _visible("<body>" + section)
    assert re.findall(r"<h3>([^<]+)</h3>", section) == [
        "Qué significa",
        "Ejemplo de recomendación",
        "Límite",
    ]
    assert re.search(r'<p class="lim">[^<]{20,}</p>', section)
    assert section.count("<details>") == 1


def test_texts_with_figures_come_from_the_facts(html: str) -> None:
    visible = _visible(html)
    for text in (
        "Casi dos años de operación, 49 600 envíos y cuatro mensajes",
        "71,0 % de los envíos llega completo y a tiempo",
        "−5,4 puntos de cumplimiento en abril, mayo, octubre y noviembre, frente al resto",
        "+39 % cuestan por km los transportistas más caros, con un cumplimiento parecido",
        "Motivo de los 14 328 envíos que no cumplieron",
        "el retraso mediano es de 12,0 horas",
        "los tardíos son el 55,8 % de los incumplimientos",
        "llegan a tiempo pero incompletos, el 18,1 %",
        "cumple el 67,3 % de los envíos, frente al 72,7 % del resto: 5,4 puntos menos",
        "30 transportistas externos",
        "Los 9 más caros cuestan un 39 % más por kilómetro que los 9 más baratos",
        "La diferencia de cumplimiento, 0,6 puntos, cabe en el azar",
        "4 de 4 procesos de datos terminaron bien",
        "443 pasos de transformación y prueba, sin errores y con 12 avisos",
        "815 916 evaluaciones de filas, sumando todas las reglas",
        "4 de 17 reglas de calidad no cumplen y una no tiene dato",
    ):
        assert text in visible, text


@pytest.mark.parametrize(
    ("outcomes", "text"),
    [
        (("no cumple", "cumple"), "1 de 2 reglas de calidad no cumple:"),
        (("cumple",) * 3, "0 de 3 reglas de calidad no cumplen:"),
        (
            ("no cumple",) * 2 + ("sin dato",) * 2,
            "2 de 4 reglas de calidad no cumplen y 2 no tienen",
        ),
    ],
)
def test_quality_is_counted(outcomes: tuple[str, ...], text: str) -> None:
    assert text in _visible(_render(_results(_rows()), outcomes=outcomes))


def _figures(html: str) -> set[str]:
    """Cifras visibles, de descripciones y de tablas, sin las que son fijas a propósito."""
    body = html.split("<body>")[1]
    for reason, pattern in FIXED.items():
        body, found = re.subn(pattern, "><", body)
        assert found, reason
    labels = " ".join(re.findall(r'(?:aria-label|alt)="([^"]*)"', body))
    # Las direcciones y los nombres de archivo no son cifras.
    text = unescape(TAGS.sub(" ", body) + " " + labels)
    # Las fechas cuentan enteras.
    return set(re.findall(r"\d{4}-\d\d-\d\d|\d+(?:\u00a0\d{3})*(?:,\d+)?", text))


def test_no_figure_is_written_by_hand() -> None:
    first = _render(_results(_rows()))
    results = _results(_other_rows())
    results.update(commit="f" * 40, run_id="8000002", dags=[{"state": "success"}] * 3)
    results["dbt"] = {"total": 501, "warnings": [{}] * 19}
    results["quality"]["score"]["rows_evaluated"] = 700123
    outcomes = ("no cumple",) * 6 + ("cumple",) * 16 + ("sin dato",) * 5
    second = _render(results, outcomes=outcomes, moment="2027-01-31 18:41:52 UTC")

    one, other = _figures(first), _figures(second)
    assert len(one) > 120
    assert len(other) > 120
    assert one & other == set()


def test_headings_have_one_title_and_no_jumps(html: str) -> None:
    levels = [int(level) for level in re.findall(r"<h([1-6])\b", html)]
    assert levels.count(1) == 1
    assert levels[0] == 1
    assert all(after <= before + 1 for before, after in zip(levels, levels[1:], strict=False))


def test_date_commit_and_run_are_linked(html: str) -> None:
    reading = html.split("Cómo leer estas cifras")[1].split("</section>")[0]
    assert "2026-12-29 04:30:17 UTC" in reading
    assert f'<a href="{REPO}/commit/{COMMIT}">{COMMIT}</a>' in reading
    assert f'<a href="{REPO}/actions/runs/7000001">7000001</a>' in reading
    visible = _visible("<body>" + reading)
    for text in (
        "Los patrones los pone el programa que genera los datos",
        "no demuestra causas",
        "Las cifras se calcularon en este ensayo",
        "Las diferencias se calculan antes de redondear",
    ):
        assert text in visible


def test_discarded_texts_do_not_appear(html: str) -> None:
    visible = _visible(html)
    for text in (
        "se calculará",
        "compra mejor servicio",
        "Por fecha de liquidación",
        "se pagan muchos envíos",
        "mismo servicio",
        "filas evaluadas en calidad",
        "para revisar",
    ):
        assert text not in visible
    assert not re.search(r"(?<![\d,])5,5(?!\d)", visible)
    costs = _visible("<body>" + _section(html, 4))
    assert "octubre de 2026" not in costs
    assert "oct 2026" not in costs


def test_every_chart_has_both_widths_description_and_table(html: str) -> None:
    for number in range(1, 5):
        section = _section(html, number)
        assert (
            len(re.findall(r'<svg class="(?:wide|narrow)"[^>]* role="img" aria-label="', section))
            == 2
        )
        assert section.count('<th scope="col">') >= 3
    # A cada ancho se ve uno solo.
    base, phone, printed = re.split(r"@media \(max-width: 520px\)|@media print", story_page.STYLE)
    assert ".narrow { display: none; }" in base
    assert ".wide { display: none; }" in phone
    assert ".narrow { display: block; }" in phone
    assert ".wide { display: block; }" in printed
    assert ".narrow { display: none; }" in printed


def test_body_is_well_formed(html: str) -> None:
    body = html.split("<body>")[1].split("</body>")[0]
    # Los dos únicos elementos vacíos que no se cierran en HTML.
    closed = re.sub(r"<(img|br)\b([^>]*)>", r"<\1\2/>", body)
    ElementTree.fromstring(f"<body>{closed}</body>")


def test_style_only_uses_the_palette() -> None:
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", story_page.STYLE)
    assert set(re.findall(r"var\(--([\w-]+)\)", story_page.STYLE)) <= set(theme.PALETTE)
    assert story_page.STYLE.count("{") == story_page.STYLE.count("}")


def test_values_are_escaped() -> None:
    images = {name: {"title": '"><script>x</script>'} for name in story_page.IMAGES}
    html = story_page.render(
        _results(_rows()),
        images,
        OUTCOMES,
        moment="2026-12-29 04:30:17 UTC",
        repo=REPO,
        technical="rehearsal.html",
    )
    assert "<script" not in html
