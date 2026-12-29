"""Los dos README cuentan lo mismo que los datos: apartados, cifras, dibujos y límites.

Las cifras se calculan con las filas guardadas y se buscan, en su orden, en el texto de cada
hallazgo y en ``data_story.md``. Cambiar una sola, en cualquiera de los tres archivos, falla.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from fractions import Fraction
from html import unescape
from pathlib import Path
from typing import Any

import pytest

from scripts.rehearsal import readme_charts, story

Block = dict[str, Any]

ROOT = Path(__file__).resolve().parents[2]
READMES = {"es": ROOT / "README.md", "en": ROOT / "docs" / "README.en.md"}
EVIDENCE = ROOT / "benchmarks" / "results" / "data_story.md"

SECTIONS = {
    "es": (
        "Lo que dicen los datos",
        "Qué falta para decidir",
        "De la pregunta a la respuesta",
        "La plataforma",
        "Inicio rápido",
        "Decisiones técnicas",
        "Pendiente",
        "Documentación",
        "Licencia",
    ),
    "en": (
        "What the data says",
        "What is missing to decide",
        "From question to answer",
        "The platform",
        "Quick start",
        "Technical decisions",
        "Pending",
        "Documentation",
        "License",
    ),
}
TITLES = {
    "es": (
        "1. Tres de cada diez envíos no cumplen lo prometido, y el motivo principal es el retraso",
        "2. El servicio cae en los mismos cuatro meses cada año",
        "3. Pagar más al transportista no viene con mejor servicio",
        "4. El salto del costo en enero es del calendario, no de la operación",
    ),
    "en": (
        "1. Three in ten shipments do not meet the promise, and lateness is the main reason",
        "2. Service drops in the same four months every year",
        "3. Paying carriers more does not come with better service",
        "4. The January cost jump comes from the calendar, not from the operation",
    ),
}
LIMITS = {
    "es": (
        "no por qué se retrasan",
        "no demuestra la causa",
        "no los mismos envíos. La diferencia de cumplimiento, 0,6 puntos, cabe en el azar",
        "no incluye el recargo de combustible",
    ),
    "en": (
        "not why they are late",
        "does not prove the cause",
        "not the same shipments. The difference in service, 0.6 points, could be due to chance",
        "does not include the carriers' fuel surcharge",
    ),
}
STEPS = {
    "es": ("Pregunta", "Fuentes", "Ingesta", "Modelo", "Calidad", "Análisis", "Recomendación"),
    "en": ("Question", "Sources", "Ingestion", "Model", "Quality", "Analysis", "Recommendation"),
}
# Aviso, primera mención de una cifra, explicación de OTIF y encabezado de los indicadores.
NOTICE = {"es": "> **Aviso:** ", "en": "> **Notice:** "}
SYNTHETIC = {"es": "todos los datos son sintéticos", "en": "all data is synthetic"}
FIRST_FIGURE = r"\d ?%|tres de cada diez|three in ten"
OTIF = {
    "es": "<sub>**Cumplir** es entregar completo y dentro de la fecha prometida",
    "en": "<sub>**Meeting the promise** means delivering in full and by the promised date",
}
INDICATORS = {"es": "Indicadores", "en": "Indicators"}
QUESTION = {
    "es": r"^\*Pregunta de (\w+): ¿[^?]+\?\*$",
    "en": r"^\*Question from (\w+): [^?]+\?\*$",
}
AREAS = {"Operations": "Operaciones", "Finance": "Finanzas"}
RECOMMENDATION = {
    "es": "- **Ejemplo de recomendación.** ",
    "en": "- **Example recommendation.** ",
}
LIMIT = {"es": "- **Límite.** ", "en": "- **Limit.** "}
COUNTS = {
    "es": ("{} reglas miden", "{} condiciones protegen"),
    "en": ("{} rules measure", "{} conditions protect"),
}
FORBIDDEN = {
    "es": r"5,5 puntos|ahorr|por culpa de",
    "en": r"5\.5 points|\bsav(?:e|es|ed|ings?)\b|because of|caused by|due to (?!chance)",
}
NUMBER = re.compile(r"−?(?:\d{1,3}(?: \d{3})+|\d+)(?:\.\d+)?")


@pytest.fixture(scope="module")
def block() -> Block:
    built, problems = story.build(json.loads(readme_charts.ROWS.read_text(encoding="utf-8")))
    assert problems == []
    return built


@pytest.fixture(scope="module")
def texts() -> dict[str, str]:
    files = {**READMES, "evidence": EVIDENCE}
    return {name: path.read_text(encoding="utf-8") for name, path in files.items()}


def _plain(text: str) -> str:
    """Sin espacios especiales: las cifras llevan espacios que no se cortan."""
    return re.sub(r"[^\S\n]", " ", text)


def _numbers(text: str) -> list[str]:
    return NUMBER.findall(_plain(text).replace(",", "."))


def _written(value: Fraction | int, digits: int = 0) -> str:
    return _plain(story.figure(Fraction(value), digits)).replace(",", ".")


def _sections(text: str, level: int) -> dict[str, str]:
    """Apartados de un nivel, con su contenido y en su orden. No mira dentro de los bloques."""
    text = re.sub(r"^```.*?^```", "", text, flags=re.M | re.S)
    parts = re.split(rf"^#{{{level}}} (.+)$", text, flags=re.M)
    higher = rf"^#{{1,{level}}} "
    return {
        title: re.split(higher, body, maxsplit=1, flags=re.M)[0]
        for title, body in zip(parts[1::2], parts[2::2], strict=True)
    }


# --- Lo que debe decir cada texto -----------------------------------------------------


def _finding_figures(block: Block) -> list[list[str]]:
    """Cifras del texto de cada hallazgo, sin las del título ni las del dibujo."""
    facts, messages = story.facts(block), block["messages"]
    first, last = (month[:4] for month in messages["M2"]["period"])
    start, end = (month[:4] for month in messages["M4"]["period"])
    low, high = facts.tariffs["low"], facts.tariffs["high"]
    return [
        [
            _written(100 * facts.otif, 1),
            _written(facts.late_median_hours, 1),
            _written(block["period"]["closed"]),
            _written(facts.unmet),
            _written(100 * facts.late_share, 1),
            _written(100 * facts.incomplete_share, 1),
        ],
        [
            _written(100 * facts.low_service, 1),
            _written(100 * facts.rest_service, 1),
            _written(100 * facts.service_drop, 1),
            _written(messages["M2"]["rows"]["closed"]),
            first,
            last,
            # El mes incompleto que se deja fuera.
            block["period"]["last_day"][:4],
        ],
        [
            _written(high.carriers),
            _written(100 * facts.cost_gap),
            _written(low.carriers),
            _written(sum(group.carriers for group in facts.tariffs.values())),
            _written(messages["M3"]["rows"]["closed"]),
            _written(messages["M3"]["rows"]["settled"]),
            _written(100 * facts.service_gap, 1),
        ],
        [
            _written(facts.cost_shipments),
            start,
            end,
            _written(facts.cost_per_shipment / 1_000_000, 2),
            _written(messages["M4"]["rows"]["without_cost"]),
        ],
    ]


def _evidence_figures(block: Block) -> dict[str, list[str]]:
    facts, messages = story.facts(block), block["messages"]
    reasons = messages["M1"]["values"]
    groups = [facts.tariffs[name] for name in story.TARIFFS]
    (one, january_one), (two, january_two) = sorted(facts.januaries.items())
    return {
        "Motivos": [
            _written(facts.unmet),
            _written(100 * facts.unmet_share, 2),
            _written(reasons["late"]),
            _written(100 * facts.late_share, 1),
            _written(reasons["undelivered"]),
            _written(100 * facts.undelivered_share, 1),
            _written(reasons["incomplete"]),
            _written(100 * facts.incomplete_share, 1),
            _written(reasons["no_promise"]),
            _written(100 * facts.no_promise_share, 1),
            _written(facts.late_median_hours, 1),
        ],
        "Meses": [
            _written(100 * facts.low_service, 1),
            _written(100 * facts.rest_service, 1),
            _written(100 * facts.service_drop, 1),
            _written(messages["M2"]["rows"]["closed"]),
        ],
        "Tarifas": [
            *(_written(group.cost_per_km) for group in groups),
            _written(100 * facts.cost_gap),
            *(_written(100 * group.service, 1) for group in groups),
            _written(100 * facts.service_gap, 1),
            _written(messages["M3"]["rows"]["closed"]),
            _written(messages["M3"]["rows"]["settled"]),
        ],
        "Enero": [
            _written(facts.cost_median),
            _written(100 * january_one.jump, 1),
            one[:4],
            _written(100 * january_two.jump, 1),
            two[:4],
            _written(facts.cost_median_by_pickup),
            _written(100 * january_one.jump_by_pickup, 1),
            _written(100 * january_two.jump_by_pickup, 1),
        ],
    }


def _areas() -> set[str]:
    policy = (ROOT / "docs" / "05_governance_policy.md").read_text(encoding="utf-8")
    matrix = _sections(policy, 3)["6.1 Política por dominio"]
    return set(re.findall(r"^\| (\w+) \|", matrix, re.M))


def _rules() -> int:
    rules = (ROOT / "docs" / "06_quality_rules.md").read_text(encoding="utf-8")
    table = _sections(rules, 2)["3. Reglas"].split("### 3.1")[0]
    return len(re.findall(r"^\| DQ-\d+\w? \|", table, re.M))


# --- Comprobaciones -------------------------------------------------------------------


def _picture_problems(lang: str, name: str, body: str, block: Block) -> list[str]:
    pictures = re.findall(r"<picture>.*?</picture>", body, re.S)
    if len(pictures) != 1:
        return [f"{name}: {len(pictures)} dibujos"]
    sources = re.findall(r'(?:src|srcset)="([^"]+)"', pictures[0])
    folder = "docs/assets/story" if lang == "es" else "assets/story"
    expected = {
        f"{folder}/{lang}/{name}-{size}-{theme}.svg"
        for size in readme_charts.SIZES
        for theme in readme_charts.THEMES
    }
    found = []
    if len(sources) != len(expected) or set(sources) != expected:
        found.append(f"{name}: archivos {sources}")
    alt = re.findall(r'<img [^>]*alt="([^"]*)"', pictures[0])
    # En el README, los espacios antes de «%» no se cortan; en el dibujo, alguno es normal.
    if [_plain(unescape(text)) for text in alt] != [_plain(readme_charts.alt(block, lang, name))]:
        found.append(f"{name}: descripción distinta de la del dibujo")
    return found


def _finding_problems(
    lang: str, position: int, title: str, body: str, figures: list[str], block: Block
) -> list[str]:
    name = ("reasons", "service", "tariffs", "costs")[position]
    found = _picture_problems(lang, name, body, block)
    question = re.search(QUESTION[lang], body, re.M)
    if not question:
        found.append(f"{name}: sin pregunta")
    elif AREAS.get(question[1], question[1]) not in _areas():
        found.append(f"{name}: área {question[1]}")
    if not re.search(r"^<sub>Base: .+</sub>$", body, re.M):
        found.append(f"{name}: sin base")
    lines = body.splitlines()
    if not any(line.startswith(RECOMMENDATION[lang]) for line in lines):
        found.append(f"{name}: sin recomendación")
    limits = [line for line in lines if line.startswith(LIMIT[lang])]
    if len(limits) != 1 or LIMITS[lang][position] not in _plain(limits[0]):
        found.append(f"{name}: sin su límite")
    prose = re.sub(r"<picture>.*?</picture>", "", body, flags=re.S)
    if (numbers := _numbers(prose)) != figures:
        found.append(f"{name}: cifras {numbers}; se espera {figures}")
    return found


def _step_problems(lang: str, body: str) -> list[str]:
    steps = re.findall(r"^\d\. \*\*(.+?)\.\*\* (.+)$", body, re.M)
    found = []
    if tuple(name for name, _ in steps) != STEPS[lang]:
        found.append("pasos: faltan o van en otro orden")
    found += [f"paso {name}: sin enlace" for name, text in steps[:6] if "](" not in text]
    for count, phrase in zip((_rules(), len(story.CONDITIONS)), COUNTS[lang], strict=True):
        if phrase.format(count) not in body:
            found.append(f"pasos: falta «{phrase.format(count)}»")
    return found


def readme_problems(lang: str, text: str, block: Block) -> list[str]:
    """Lo que un README no cumple. Vacío si todo está bien."""
    plain, sections, facts = _plain(text), _sections(text, 2), story.facts(block)
    found = []
    if tuple(sections) != SECTIONS[lang]:
        found.append(f"apartados: {list(sections)}")
        return found
    intro = plain.split(f"## {SECTIONS[lang][0]}")[0]
    notice = intro.find(NOTICE[lang])
    figure = re.search(FIRST_FIGURE, intro, re.I)
    if notice < 0 or SYNTHETIC[lang] not in intro or not figure or figure.start() < notice:
        found.append("aviso: falta o va después de la primera cifra")
    if OTIF[lang] not in intro or "OTIF" not in intro:
        found.append("OTIF: sin explicar antes del primer hallazgo")
    period = [block["period"][name] for name in ("first_day", "last_day")]
    if re.findall(r"\d{4}-\d\d-\d\d", intro)[-2:] != period:
        found.append(f"periodo: se espera {period}")
    found += _picture_problems(lang, "cards", intro, block)

    findings = _sections(text, 3)
    titles = tuple(title for title in findings if re.match(r"\d\. ", title))
    if titles != TITLES[lang]:
        return [*found, f"hallazgos: {titles}"]
    for position, (title, figures) in enumerate(zip(titles, _finding_figures(block), strict=True)):
        found += _finding_problems(lang, position, title, findings[title], figures, block)
    found += _step_problems(lang, sections[SECTIONS[lang][2]])

    indicators = _plain(findings[INDICATORS[lang]]).replace(",", ".")
    for value in (
        f"| {_written(100 * facts.otif, 2)} % ",
        f"| {_written(facts.cost_per_shipment, 2)} COP ",
    ):
        if value not in indicators:
            found.append(f"indicadores: falta «{value.strip('| ')}»")
    found += [f"frase prohibida: {match[0]}" for match in re.finditer(FORBIDDEN[lang], plain, re.I)]
    return found


def evidence_problems(text: str, block: Block) -> list[str]:
    """Lo que ``data_story.md`` no cumple."""
    facts, sections = story.facts(block), _sections(text, 2)
    rows = dict(re.findall(r"^\| (\w+) \| (.+) \|$", sections["Cifras de los hallazgos"], re.M))
    found = [
        f"{name}: cifras {numbers}; se espera {figures}"
        for name, figures in _evidence_figures(block).items()
        if (numbers := _numbers(rows.get(name, ""))) != figures
    ]
    for value in (
        f"| {_written(100 * facts.otif, 2)} % |",
        f"| {_written(facts.cost_per_shipment, 2)} COP |",
    ):
        if value not in _plain(sections["Valores"]):
            found.append(f"valores: falta «{value.strip('| ')}»")
    return found


# --- Los archivos del repositorio -----------------------------------------------------


@pytest.mark.parametrize("lang", READMES)
def test_readme_matches_its_data(lang: str, texts: dict[str, str], block: Block) -> None:
    assert readme_problems(lang, texts[lang], block) == []


def test_evidence_matches_its_data(texts: dict[str, str], block: Block) -> None:
    assert evidence_problems(texts["evidence"], block) == []


def test_readmes_cite_the_run_and_date_of_the_evidence(texts: dict[str, str]) -> None:
    findings = _sections(texts["evidence"], 2)["Cifras de los hallazgos"]
    run = re.search(r"^\| Ejecución \| \[\d+\]\((\S+)\) \|$", findings, re.M)
    day = re.search(r"^\| Fecha de las comprobaciones \| (\S+) ", findings, re.M)
    assert run and day
    for lang, link in (("es", "ensayo del"), ("en", "rehearsal of")):
        assert f"[{link} {day[1]}]({run[1]})" in texts[lang]
        assert f"{link} {day[1]}, " in texts[lang].split("## ")[0]


@pytest.mark.parametrize("lang", READMES)
def test_descriptions_avoid_causes_and_promises(lang: str, block: Block) -> None:
    for name in readme_charts.DRAWINGS:
        description = _plain(readme_charts.alt(block, lang, name))
        assert not re.search(FORBIDDEN[lang], description, re.I)


# --- Lo que tiene que fallar ----------------------------------------------------------


def _drop_line(start: str) -> Callable[[str], str]:
    def change(text: str) -> str:
        return re.sub(rf"^{re.escape(start)}.*\n", "", text, count=1, flags=re.M)

    return change


def _swap(old: str, new: str) -> Callable[[str], str]:
    """Cambia la primera aparición. Acepta espacios normales en lugar de los del archivo."""
    pattern = r"\s".join(re.escape(part) for part in old.split(" "))
    return lambda text: re.sub(pattern, lambda _: new, text, count=1)


@pytest.mark.parametrize(
    ("lang", "change", "problem"),
    [
        # Una cifra cambiada, también cuando la correcta sigue en otra frase.
        ("es", _swap("los tardíos son el 55,8 %", "los tardíos son el 56,8 %"), "reasons: cifras"),
        ("en", _swap("late shipments are 55.8 %", "late shipments are 56.8 %"), "reasons: cifras"),
        ("es", _swap("que los 9 más baratos", "que los 8 más baratos"), "tariffs: cifras"),
        ("en", _swap("48 929 closed", "48 928 closed"), "service: cifras"),
        ("es", _swap("2,11 millones", "2,12 millones"), "costs: cifras"),
        ("en", _swap("| 71.01 %", "| 71.02 %"), "indicadores"),
        ("es", _swap("2024-12-01 al", "2024-12-02 al"), "periodo"),
        # La descripción ya no es la del dibujo.
        ("es", _swap('alt="Barras con', 'alt="Dibujo con'), "reasons: descripción"),
        ("en", _swap("against 72.7 % for", "against 72.8 % for"), "service: descripción"),
        ("en", _swap("costs-narrow-dark", "costs-narrow-light"), "costs: archivos"),
        # Falta una pieza de un hallazgo.
        ("es", _drop_line("- **Límite.** Muestra"), "reasons: sin su límite"),
        ("en", _drop_line("- **Limit.** Synthetic"), "costs: sin su límite"),
        ("es", _drop_line("- **Ejemplo de recomendación.** Revisar"), "tariffs: sin recom"),
        ("en", _drop_line("<sub>Base: 48"), "service: sin base"),
        ("es", _swap("*Pregunta de Finanzas: ¿las", "*Pregunta de Compras: ¿las"), "área Compras"),
        ("en", _drop_line("*Question from Operations: when"), "service: sin pregunta"),
        # Frases que afirman más que los datos.
        ("es", _swap("5,4 puntos menos. Dic", "5,5 puntos menos. Dic"), "prohibida: 5,5 puntos"),
        ("es", _swap("No recortar gastos", "Ahorrar"), "prohibida: Ahorr"),
        ("en", _swap("could be due to chance", "is caused by luck"), "prohibida: caused by"),
        ("en", _swap("Tackle punctuality", "Failures due to lateness"), "prohibida: due to"),
        ("en", _swap("Tackle punctuality", "Savings from punctuality"), "prohibida: Savings"),
        # Orden y recuentos.
        ("es", _swap("> **Aviso:**", "Tres de cada diez.\n\n> **Aviso:**"), "aviso"),
        ("en", _drop_line("> **Notice:**"), "aviso"),
        ("es", _drop_line("<sub>**Cumplir**"), "OTIF"),
        ("en", _swap("17 rules", "18 rules"), "falta «17 rules"),
        ("es", _swap("16 condiciones", "15 condiciones"), "falta «16 condiciones"),
        ("en", _drop_line("4. **Model.**"), "pasos"),
        ("es", _swap("[conectores](src/nexora/ingestion)", "conectores"), "paso Ingesta"),
        ("en", _swap("## Pending", "## Later"), "apartados"),
    ],
)
def test_a_wrong_readme_fails(
    lang: str,
    change: Callable[[str], str],
    problem: str,
    texts: dict[str, str],
    block: Block,
) -> None:
    wrong = change(texts[lang])
    assert wrong != texts[lang]
    assert any(problem in item for item in readme_problems(lang, wrong, block))


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("tarde 7 994", "tarde 7 995", "Motivos"),
        ("resto 72.7 %", "resto 72.8 %", "Meses"),
        ("3 035, 3 625", "3 625, 3 035", "Tarifas"),
        ("0.4 % y −2.1 % |", "0.4 % y 2.1 % |", "Enero"),
        ("| 71.01 %", "| 71.02 %", "valores"),
        ("2 114 614.04", "2 114 614.05", "valores"),
    ],
)
def test_a_wrong_evidence_fails(
    old: str, new: str, problem: str, texts: dict[str, str], block: Block
) -> None:
    wrong = _swap(old, new)(texts["evidence"])
    assert wrong != texts["evidence"]
    assert any(problem in item for item in evidence_problems(wrong, block))


def test_chance_is_not_a_cause(texts: dict[str, str]) -> None:
    assert "could be due to chance" in texts["en"]
    assert not re.search(FORBIDDEN["en"], "could be due to chance", re.I)
    assert re.search(FORBIDDEN["en"], "due to lateness", re.I)
