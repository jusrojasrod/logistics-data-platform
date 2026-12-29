"""Genera las dos páginas estáticas del ensayo: la historia de los datos y la prueba técnica.

Uso:
    python -m scripts.rehearsal.page

Lee ``results.json``, ``phases.jsonl`` y ``captures.json`` y escribe ``index.html``, con la
historia, y ``rehearsal.html``, con la prueba técnica, junto a las capturas, en ``site/``. No
calcula indicadores: muestra los valores del ensayo, también los avisos de dbt y las reglas que
no cumplen su umbral.

Si falta un dato, una captura o una comprobación, o si un titular de la historia no se cumple,
sale con 1 y no deja ninguna de las dos páginas.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from scripts.rehearsal import story, story_page, theme
from scripts.rehearsal.checks import DAGS, DBT_FAILURES, NO_DATA, TABLES
from scripts.rehearsal.phase import LIMITS, WORK_DIR, container_peaks, read_phases

INDEX = "index.html"
TECHNICAL = "rehearsal.html"
IMAGES: tuple[str, ...] = (
    "operations-overview.png",
    "commercial-profitability.png",
    "data-quality.png",
    "my-operations.png",
    "airflow-build-marts.png",
)
# La fase que genera la página termina después de escribirla.
PHASES: dict[str, str] = {
    "images": "Construir las imágenes",
    "up": "Levantar los servicios",
    "seed": "Generar y cargar los datos",
    "ingest_batch": "Ingesta de archivos",
    "ingest_apis": "Ingesta de APIs",
    "build_marts": "Construir los marts con dbt",
    "governance": "Medir la calidad",
    "superset": "Importar los dashboards",
    "checks": "Comprobar los resultados",
    "capture": "Tomar las capturas",
}
STATUSES: dict[str, str] = {
    "pass": "comprobaciones superadas",
    "success": "modelos y cargas correctos",
    "warn": "avisos",
}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Capturas y enlaces internos que admite cada página.
ALLOWED: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    INDEX: (story_page.IMAGES, (TECHNICAL, "#m1", "#m2", "#m3", "#m4")),
    TECHNICAL: (IMAGES, (INDEX, "#calidad")),
}

STYLE = """
.hero { padding: 28px 0 40px; }
.hero h1 { font-size: clamp(28px, 4vw, 42px); }
.back { margin: 0 0 24px; }
main { padding-bottom: 48px; }
h2 { font-size: clamp(23px, 2.6vw, 29px); line-height: 1.25; margin: 0 0 12px; }
h3 { font-size: 16px; margin: 28px 0 4px; }
section { padding: 40px 0; border-bottom: 1px solid var(--line); }
section:last-child { border-bottom: 0; }
p { margin: 8px 0; max-width: 46em; }
code { font-size: .9em; overflow-wrap: anywhere; }
.notice { margin-top: 32px; padding: 14px 18px; border: 0; border-radius: 6px;
  border-left: 6px solid var(--notice-line); background: var(--notice); }
.muted { color: var(--muted); font-size: 15px; }
.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(12rem, 1fr));
  gap: 12px 24px; margin: 16px 0 0; }
.facts dt { color: var(--muted); font-size: 14px; }
.facts dd { margin: 0; font-weight: 600; overflow-wrap: anywhere; }
.bad, .unknown { white-space: nowrap; }
.scroll { overflow-x: auto; }
table { width: 100%; margin-top: 12px; font-size: 15px; }
th, td { padding: 7px 14px 7px 0; text-align: left; vertical-align: top; }
th { color: var(--muted); font-weight: 600; }
td:first-child { min-width: 11rem; }
.number { text-align: right; white-space: nowrap; }
.bad { color: var(--bad); font-weight: 600; }
.unknown { color: var(--unknown); font-weight: 600; }
figure { margin: 24px 0 0; }
figcaption { margin-bottom: 8px; }
img { display: block; width: 100%; height: auto; border: 1px solid var(--frame);
  border-radius: 6px; }
@media print {
  section { padding: 20px 0; }
  .hero { padding: 0; }
  /* En papel no hay desplazamiento: las tablas tienen que caber enteras. */
  .scroll { overflow: visible; }
  table { font-size: 12px; }
  th.number { white-space: normal; }
}
"""


class PageError(RuntimeError):
    """Falta algo para generar la página o su contenido no es válido."""


# --- Formato --------------------------------------------------------------------------


def text(value: object) -> str:
    return escape(str(value), quote=True)


def code(value: str) -> str:
    """Texto escapado en el que lo que va entre acentos graves es código."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", text(value))


def number(value: int) -> str:
    """Entero con los miles separados por un espacio que no se parte."""
    return f"{int(value):,}".replace(",", "\u00a0")


def decimal(value: object, *, percent: bool = True) -> str:
    """Valor con dos decimales como máximo y sin ceros sobrantes.

    Redondea siempre hacia el lado desfavorable, para que un valor que no cumple nunca
    parezca cumplir: hacia abajo si conviene que sea alto (porcentajes y DQ Score) y hacia
    arriba si conviene que sea bajo (recuentos de casos).
    """
    if value == NO_DATA:
        return NO_DATA
    exact = Decimal(str(value))
    if not exact.is_finite():
        raise PageError(f"valor de calidad no válido: {value}")
    rounded = exact.quantize(Decimal("0.01"), rounding=ROUND_FLOOR if percent else ROUND_CEILING)
    shown = f"{rounded:f}".rstrip("0").rstrip(".")
    return "0" if shown == "-0" else shown


def duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s"


def gigabytes(value: int) -> str:
    return f"{value / 1e9:.2f}\u00a0GB"


def mebibytes(value: int) -> str:
    return f"{value / 1024**2:.0f}\u00a0MiB"


def utc(value: str) -> str:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise PageError("la fecha del ensayo no indica su zona horaria")
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def disk_values(phase: Mapping[str, Any], field: str) -> str:
    """Una cifra por disco, con su nombre solo si hay más de uno."""
    disks = phase["disks"]
    return "<br>".join(
        (f"{text(label)}: " if len(disks) > 1 else "") + gigabytes(disk[field])
        for label, disk in disks.items()
    )


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], numeric: Iterable[int]) -> str:
    """Tabla con desplazamiento propio en pantallas estrechas. Las celdas ya son HTML."""
    right = set(numeric)

    def cells(tag: str, values: Sequence[str]) -> str:
        return "".join(
            (
                f'<{tag} class="number">{value}</{tag}>'
                if index in right
                else f"<{tag}>{value}</{tag}>"
            )
            for index, value in enumerate(values)
        )

    body = "\n".join(f"<tr>{cells('td', row)}</tr>" for row in rows)
    return (
        f'<div class="scroll"><table>\n<thead><tr>{cells("th", headers)}</tr></thead>\n'
        f"<tbody>\n{body}\n</tbody>\n</table></div>"
    )


# --- Lectura y comprobación -----------------------------------------------------------


def _load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise PageError(f"falta {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _check_results(results: Mapping[str, Any]) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", results["commit"]):
        raise PageError("results.json no tiene el commit")
    if not re.fullmatch(r"[0-9]+", results["run_id"]):
        raise PageError("results.json no tiene el número de la ejecución")
    states = {row["dag_id"]: (row["state"], row["run_type"]) for row in results["dags"]}
    if states != {dag: ("success", "manual") for dag in DAGS}:
        raise PageError("results.json no tiene los cuatro DAGs terminados")
    dbt = results["dbt"]
    statuses = dbt["statuses"]
    if not dbt["total"] or sum(statuses.values()) != dbt["total"] or DBT_FAILURES & set(statuses):
        raise PageError("el resultado de dbt no está completo o tiene fallos")
    if len(dbt["warnings"]) != statuses.get("warn", 0):
        raise PageError("faltan avisos de dbt")
    if set(results["counts"]) != set(TABLES) or min(results["counts"].values()) <= 0:
        raise PageError("faltan conteos de tablas")
    quality = results["quality"]
    if not quality["score"] or not quality["rules"]:
        raise PageError("faltan las reglas de calidad o el DQ Score")
    for item in (quality["score"], *quality["rules"]):
        if item["value"] is None or not item["measured_on"] or item["rows_evaluated"] is None:
            raise PageError("hay un resultado de calidad sin valor, fecha o filas evaluadas")


def _check_phases(phases: Sequence[Mapping[str, Any]]) -> None:
    done = [(phase["phase"], phase["exit_code"]) for phase in phases if phase["phase"] != "page"]
    if done != [(name, 0) for name in LIMITS if name != "page"]:
        raise PageError("phases.jsonl no tiene todas las fases terminadas")
    if any(not phase["disks"] or not phase["host_memory_peak"] for phase in phases):
        raise PageError("hay una fase sin medidas de disco o de memoria")


def _read_images(site: Path, captures: Mapping[str, Any], run_id: str) -> dict[str, dict[str, Any]]:
    """Título y tamaño de cada captura; falla si falta o sobra algo."""
    if not str(captures["run_id"]).startswith(f"rehearsal_{run_id}_") or not captures["chrome"]:
        raise PageError("captures.json no es de este ensayo o no dice la versión de Chrome")
    images = {item["file"]: dict(item) for item in captures["images"]}
    present = {path.name for path in site.iterdir()} if site.is_dir() else set()
    for label, names in (("captures.json", set(images)), ("site", present)):
        if missing := set(IMAGES) - names:
            raise PageError(f"faltan capturas en {label}: {', '.join(sorted(missing))}")
        if extra := names - set(IMAGES):
            raise PageError(f"sobran archivos en {label}: {', '.join(sorted(extra))}")
    for name, item in images.items():
        content = (site / name).read_bytes()
        if not content.startswith(PNG_SIGNATURE) or len(content) < 24:
            raise PageError(f"{name} no es una imagen PNG")
        item["width"] = int.from_bytes(content[16:20], "big")
        item["height"] = int.from_bytes(content[20:24], "big")
    return images


# --- Secciones ------------------------------------------------------------------------


def _header(results: Mapping[str, Any], phases: Sequence[Mapping[str, Any]], repo: str) -> str:
    commit, run_id = results["commit"], results["run_id"]
    total = sum(phase["seconds"] for phase in phases)
    return f"""<header class="hero"><div class="w">
<p class="back"><a href="{INDEX}">Volver a la historia</a></p>
<h1>Ensayo de la plataforma de datos de Nexora</h1>
</div></header>
<main class="w">
<section class="notice">
<p>Nexora es una <strong>empresa ficticia</strong> y aquí solo hay
<strong>datos sintéticos</strong>. Esto es un
<strong>ensayo puntual; no es un servicio en marcha</strong>: la plataforma arrancó de cero en
una máquina temporal de GitHub Actions, que se destruye al terminar.</p>
<dl class="facts">
<div><dt>Fecha y hora</dt><dd>{text(utc(results["checked_at"]))}</dd></div>
<div><dt>Commit</dt><dd><a href="{text(repo)}/commit/{commit}">{commit}</a></dd></div>
<div><dt>Ejecución</dt><dd><a href="{text(repo)}/actions/runs/{run_id}">{run_id}</a></dd></div>
<div><dt>Suma de las fases medidas</dt><dd>{duration(total)}</dd></div>
</dl>
</section>"""


def rule_result(rule: Mapping[str, Any]) -> str:
    """Resultado de una regla frente a su umbral, tal como lo registró la plataforma."""
    if rule["value"] == NO_DATA:
        return NO_DATA
    return "no cumple" if rule["alerted"] else "cumple"


def _findings(results: Mapping[str, Any]) -> str:
    dbt, rules = results["dbt"], results["quality"]["rules"]
    failed = [rule["rule_id"] for rule in rules if rule_result(rule) == "no cumple"]
    unknown = [rule["rule_id"] for rule in rules if rule_result(rule) == NO_DATA]
    items = [
        f"Los {len(DAGS)} DAGs lanzados terminaron bien.",
        f"dbt no tuvo errores y dejó <strong>{len(dbt['warnings'])} avisos</strong>.",
        f"<strong>{len(failed)} de {len(rules)} reglas de calidad no cumplen su umbral</strong>"
        + (f": {text(', '.join(failed))}." if failed else "."),
    ]
    if unknown:
        items.append(f"Reglas sin dato, porque no había filas que evaluar: {', '.join(unknown)}.")
    lines = "\n".join(f"<li>{item}</li>" for item in items)
    return f"<section>\n<h2>En resumen</h2>\n<ul>\n{lines}\n</ul>\n</section>"


def _captures(images: Mapping[str, Mapping[str, Any]], chrome: str) -> str:
    figures = []
    for name in IMAGES:
        item = images[name]
        title = text(item["title"])
        figures.append(
            f"<figure>\n<figcaption><h3>{title}</h3></figcaption>\n"
            f'<a href="{name}"><img src="{name}" width="{item["width"]}" '
            f'height="{item["height"]}" loading="lazy" alt="Captura: {title}"></a>\n</figure>'
        )
    body = "\n".join(figures)
    return f"""<section>
<h2>Capturas</h2>
<p>Tomadas durante el ensayo con Chrome {text(chrome)}. Pulsa una para verla a tamaño
completo.</p>
{body}
</section>"""


def _runs(results: Mapping[str, Any]) -> str:
    by_id = {row["dag_id"]: row for row in results["dags"]}
    rows = [
        (
            f"<code>{dag}</code>",
            "correcto",
            text(utc(by_id[dag]["start_date"])),
            duration(by_id[dag]["seconds"]),
        )
        for dag in DAGS
    ]
    counts = [(f"<code>{name}</code>", number(results["counts"][name])) for name in TABLES]
    return f"""<section>
<h2>Recorrido de los datos</h2>
<p>Airflow ejecutó los DAGs uno tras otro. Se lanzaron a mano para este ensayo, no por
horario.</p>
{table(("DAG", "Resultado", "Inicio", "Duración"), rows, (3,))}
<h3>Filas al terminar</h3>
{table(("Tabla", "Filas"), counts, (1,))}
</section>"""


def _dbt(results: Mapping[str, Any]) -> str:
    dbt = results["dbt"]
    counts = [
        (f"{text(STATUSES.get(status, status))} (<code>{text(status)}</code>)", number(total))
        for status, total in dbt["statuses"].items()
    ]
    warnings = [
        (
            f"<code>{text(item['name'])}</code>",
            NO_DATA if item["failures"] is None else number(item["failures"]),
        )
        for item in dbt["warnings"]
    ]
    detail = ""
    if warnings:
        detail = (
            "\n<h3>Avisos</h3>\n<p>Comprobaciones que encontraron casos que no cumplen. Están "
            "configuradas para avisar sin detener la construcción.</p>\n"
            + table(("Comprobación", "Casos"), warnings, (1,))
        )
    return f"""<section>
<h2>Transformaciones con dbt</h2>
<p>dbt {text(dbt["dbt_version"])} ejecutó {number(dbt["total"])} elementos en
{duration(dbt["seconds"])}.</p>
{table(("Resultado", "Elementos"), counts, (1,))}{detail}
</section>"""


def _quality(results: Mapping[str, Any]) -> str:
    score, rules = results["quality"]["score"], results["quality"]["rules"]
    classes = {"no cumple": "bad", NO_DATA: "unknown", "cumple": "good"}
    rows = []
    for rule in rules:
        result = rule_result(rule)
        # El umbral dice si el valor es un porcentaje o un recuento.
        percent = str(rule["threshold"]).endswith("%")
        unit = "\u00a0%" if percent and rule["value"] != NO_DATA else ""
        rows.append(
            (
                f"{text(rule['rule_id'])} · {code(rule['rule_name'])}",
                text(decimal(rule["value"], percent=percent)) + unit,
                text(rule["threshold"]),
                f'<span class="{classes[result]}">{result}</span>',
                number(rule["rows_evaluated"]),
                text(rule["measured_on"]),
            )
        )
    headers = ("Regla", "Valor", "Umbral", "Resultado", "Filas evaluadas", "Fecha")
    return f"""<section id="calidad">
<h2>Calidad de los datos</h2>
<p>DQ Score: <strong>{text(decimal(score["value"]))}</strong>, en una escala de 0 a 100. Medido el
{text(score["measured_on"])} sobre {number(score["rows_evaluated"])} filas.</p>
<p>Tasa de rechazo: <strong>por medir</strong>. Es la parte de las filas ingeridas que acaba en
cuarentena. Mide la ingesta, no lo publicado, y no forma parte del DQ Score.</p>
<p class="muted">Los datos sintéticos traen errores a propósito, para probar estas reglas. En las
de frescura se cuentan tablas o fuentes en lugar de filas. Los valores se muestran con dos
decimales como máximo, redondeados hacia el lado desfavorable; el resultado sale del valor exacto.</p>
{table(headers, rows, (1, 2, 4))}
</section>"""


def _measures(phases: Sequence[Mapping[str, Any]]) -> str:
    rows = [
        (
            text(PHASES[phase["phase"]]),
            duration(phase["seconds"]),
            disk_values(phase, "used_peak"),
            disk_values(phase, "free_min"),
            mebibytes(phase["host_memory_peak"]),
        )
        for phase in phases
    ]
    growth = []
    for label, first in phases[0]["disks"].items():
        peak = max(phase["disks"][label]["used_peak"] for phase in phases)
        growth.append(gigabytes(peak - first["used_start"]))
    peaks = container_peaks(phases)
    containers = [
        (
            f"<code>{text(name)}</code>",
            mebibytes(peak["anon_peak"]),
            text(PHASES[peak["phase"]]),
        )
        for name, peak in peaks.items()
    ]
    kills = sum(peak["oom_kill"] for peak in peaks.values())
    headers = ("Fase", "Duración", "Disco usado (pico)", "Disco libre (mínimo)", "Memoria (pico)")
    return f"""<section>
<h2>Tiempo, disco y memoria</h2>
<p>Medidas de la máquina de este ensayo, una por segundo. No son un límite ni una garantía:
otra ejecución puede dar cifras distintas. El disco usado incluye lo que la máquina ya traía;
desde el inicio aumentó como máximo {" y ".join(growth)}.</p>
{table(headers, rows, (1, 2, 3, 4))}
<h3>Memoria por contenedor</h3>
<p>Procesos cortados por falta de memoria: {kills}.</p>
{table(("Contenedor", "Memoria (pico)", "Fase del pico"), containers, (1,))}
</section>"""


def render(
    results: Mapping[str, Any],
    phases: Sequence[Mapping[str, Any]],
    images: Mapping[str, Mapping[str, Any]],
    chrome: str,
    repo: str,
) -> str:
    """HTML completo de la prueba técnica."""
    sections = "\n".join(
        (
            _findings(results),
            _captures(images, chrome),
            _runs(results),
            _dbt(results),
            _quality(results),
            _measures(phases),
        )
    )
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ensayo de la plataforma de datos de Nexora</title>
<style>{theme.STYLE}{STYLE}</style>
</head>
<body>
{_header(results, phases, repo)}
{sections}
</main>
</body>
</html>
"""


class _Attributes(HTMLParser):
    """Atributos de todas las etiquetas, con su valor ya sin escapar."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found += [(name, value or "") for name, value in attrs]

    def values(self, *names: str) -> list[str]:
        return [value for name, value in self.found if name in names]


def check_html(html: str, repo: str, name: str) -> None:
    """Solo admite las capturas y los enlaces de esa página, sin código ni rutas locales."""
    images, internal = ALLOWED[name]
    if "/home/" in html:
        raise PageError(f"{name} contiene una ruta local")
    forbidden = "script|link|iframe|object|embed|base|foreignObject|image|use"
    if re.search(rf"<({forbidden})\b|@import|url\(", html, re.I):
        raise PageError(f"{name} carga recursos o código")
    attributes = _Attributes()
    attributes.feed(html)
    attributes.close()
    if events := sorted({key for key, _ in attributes.found if key.startswith("on")}):
        raise PageError(f"{name} ejecuta código en {', '.join(events)}")
    if sorted(attributes.values("src")) != sorted(images):
        raise PageError(f"{name} no usa exactamente sus capturas")
    anchors = {f"#{value}" for value in attributes.values("id")}
    for link in attributes.values("href", "xlink:href"):
        if link not in (*images, *internal) and not link.startswith(f"{repo}/"):
            raise PageError(f"{name} tiene un enlace no previsto: {link}")
        if link.startswith("#") and link not in anchors:
            raise PageError(f"{name} enlaza a {link}, que no existe")


def _check_story(results: Mapping[str, Any]) -> None:
    """Repite las condiciones sobre el bloque guardado: un titular falso no se publica."""
    if problems := story.verdict(results["story"]):
        raise PageError("\n".join(("la historia no se cumple", *problems)))


def repository_url() -> str:
    """Dirección del repositorio en GitHub, para enlazar el commit y la ejecución."""
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    name = os.environ.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"https://[\w.-]+", server) or not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
        raise PageError("falta GITHUB_REPOSITORY")
    return f"{server}/{name}"


def _write(site: Path, pages: Mapping[str, str]) -> None:
    """Escribe todas las páginas o ninguna."""
    try:
        for name, html in pages.items():
            (site / name).write_text(html, encoding="utf-8")
    except OSError:
        for name in pages:
            (site / name).unlink(missing_ok=True)
        raise


def build(repo: str, work_dir: Path = WORK_DIR) -> dict[str, Path]:
    """Comprueba los datos y escribe las dos páginas; si algo falla, no queda ninguna."""
    site = work_dir / "site"
    for name in ALLOWED:
        (site / name).unlink(missing_ok=True)
    try:
        results = _load(work_dir / "results.json")
        _check_results(results)
        _check_story(results)
        phases = [phase for phase in read_phases(work_dir) if phase["phase"] != "page"]
        _check_phases(phases)
        captures = _load(work_dir / "captures.json")
        images = _read_images(site, captures, results["run_id"])
        pages = {
            INDEX: story_page.render(
                results,
                images,
                [rule_result(rule) for rule in results["quality"]["rules"]],
                moment=utc(results["checked_at"]),
                repo=repo,
                technical=TECHNICAL,
            ),
            TECHNICAL: render(results, phases, images, captures["chrome"], repo),
        }
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError) as error:
        raise PageError(f"falta un dato o no es válido: {error!r}") from error
    for name, html in pages.items():
        check_html(html, repo, name)
    _write(site, pages)
    return {name: site / name for name in pages}


def main(argv: Sequence[str] | None = None, *, work_dir: Path = WORK_DIR) -> int:
    argparse.ArgumentParser(description="Genera las páginas del ensayo").parse_args(argv)
    try:
        pages = build(repository_url(), work_dir)
    except (PageError, OSError) as error:
        print(f"page: {error}", file=sys.stderr)
        return 1
    print(f"page: {' y '.join(pages)} con {len(IMAGES)} capturas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
