"""Pruebas de la página del ensayo, con resultados de ejemplo y sin red."""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.rehearsal import capture, page
from scripts.rehearsal.checks import DAGS, TABLES
from scripts.rehearsal.page import PageError
from scripts.rehearsal.phase import LIMITS

COMMIT = "0123456789abcdef0123456789abcdef01234567"
REPO = "https://github.com/example/platform"


def _png(width: int = 1600, height: int = 900) -> bytes:
    return page.PNG_SIGNATURE + struct.pack(">I4sII", 13, b"IHDR", width, height)


def _results() -> dict[str, Any]:
    rule = {"rows_evaluated": 49600, "measured_on": "2026-12-28", "dataset_name": "core"}
    return {
        "checked_at": "2026-12-28T14:09:44-05:00",
        "commit": COMMIT,
        "run_id": "7",
        "dags": [
            {
                "dag_id": dag,
                "run_id": "rehearsal_7_1",
                "run_type": "manual",
                "state": "success",
                "start_date": "2026-12-28T18:50:00+00:00",
                "end_date": "2026-12-28T19:04:02+00:00",
                "seconds": 842.0,
            }
            for dag in DAGS
        ],
        "dbt": {
            "generated_at": "2026-12-28T19:00:00Z",
            "dbt_version": "1.12.8",
            "seconds": 150.2,
            "total": 5,
            "statuses": {"pass": 2, "success": 1, "warn": 2},
            "warnings": [
                {"name": "assert_operational_freshness", "failures": 8},
                {"name": "assert_dimension_foreign_keys", "failures": 1333},
            ],
        },
        "counts": {name: 1000 + index for index, name in enumerate(TABLES)},
        "quality": {
            "score": {"value": "80.0000", "measured_on": "2026-12-28", "rows_evaluated": 815916},
            "rules": [
                {
                    **rule,
                    "rule_id": "DQ-001",
                    "rule_name": "`shipment_id` no nulo y <único>",
                    "value": "100.0000",
                    "threshold": "100 %",
                    "alerted": False,
                },
                {
                    **rule,
                    "rule_id": "DQ-004",
                    "rule_name": "`carrier_id` existe",
                    "value": "97.3000",
                    "threshold": "100 %",
                    "alerted": True,
                },
                {
                    **rule,
                    "rule_id": "DQ-006c",
                    "rule_name": "Frescura streaming",
                    "value": "sin dato",
                    "rows_evaluated": 0,
                    "threshold": "100 %",
                    "alerted": False,
                },
            ],
        },
    }


def _phases() -> list[dict[str, Any]]:
    return [
        {
            "phase": name,
            "seconds": 60.0,
            "exit_code": 0,
            "disks": {"docker": {"used_start": 60e9, "used_peak": 70e9 + index, "free_min": 80e9}},
            "host_memory_peak": 4560 * 1024**2,
            "containers": {"nexora-postgres": {"anon_peak": 195 * 1024**2, "oom_kill": 0}},
        }
        for index, name in enumerate(LIMITS)
        if name != "page"
    ]


def _captures() -> dict[str, Any]:
    return {
        "run_id": "rehearsal_7_1",
        "chrome": "146.0.1.2",
        "images": [
            {
                "file": name,
                "title": f"Título {index}",
                "empty_charts": ["DQ Score (sin datos)"] if name == "data-quality.png" else [],
            }
            for index, name in enumerate(page.IMAGES)
        ],
    }


Change = Callable[[dict[str, Any], list[dict[str, Any]], dict[str, Any]], object]


def _write(tmp_path: Path, change: Change = lambda *_: None) -> Path:
    results, phases, captures = _results(), _phases(), _captures()
    change(results, phases, captures)
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    for name in page.IMAGES:
        (site / name).write_bytes(_png())
    (tmp_path / "results.json").write_text(json.dumps(results), encoding="utf-8")
    (tmp_path / "captures.json").write_text(json.dumps(captures), encoding="utf-8")
    lines = "".join(json.dumps(item) + "\n" for item in phases)
    (tmp_path / "phases.jsonl").write_text(lines, encoding="utf-8")
    return site


@pytest.fixture
def html(tmp_path: Path) -> str:
    _write(tmp_path)
    return page.build(REPO, tmp_path).read_text(encoding="utf-8")


def test_page_uses_the_files_that_are_captured() -> None:
    dashboards = [
        capture.read_dashboard(name).file
        for names in capture.SUPERSET_USERS.values()
        for name in names
    ]
    assert list(page.IMAGES) == [*dashboards, capture.AIRFLOW_FILE]
    assert set(page.PHASES) == set(LIMITS) - {"page"}


def test_notices_date_commit_and_run_are_visible(html: str) -> None:
    visible = re.sub(r"<style>.*?</style>|<[^>]+>", " ", html, flags=re.S)
    for notice in (
        "empresa ficticia",
        "datos sintéticos",
        "ensayo puntual; no es un servicio en marcha",
        "2026-12-28 19:09:44 UTC",
        COMMIT,
    ):
        assert notice in visible
    assert f'href="{REPO}/actions/runs/7"' in html
    assert f'href="{REPO}/commit/{COMMIT}"' in html


def test_unfavourable_results_are_shown(html: str) -> None:
    assert "<strong>2 avisos</strong>" in html
    assert "assert_operational_freshness" in html
    assert "1\u00a0333" in html
    assert "1 de 3 reglas de calidad no cumplen su umbral</strong>: DQ-004." in html
    assert '<span class="bad">no cumple</span>' in html
    assert '<span class="unknown">sin dato</span>' in html
    assert "97.3\u00a0%" in html


def test_score_has_its_date_and_rows_and_the_empty_chart_is_explained(html: str) -> None:
    assert "<strong>80</strong>" in html
    assert "2026-12-28 sobre 815\u00a0916 filas" in html
    assert html.count("«DQ Score (sin datos)» sale vacío a propósito") == 1


def test_rejection_rate_is_next_to_the_score_and_has_no_value(html: str) -> None:
    section = html.split('<section id="calidad">')[1].split("</section>")[0]
    paragraphs = [part.split("</p>")[0] for part in section.split("<p>")[1:]]
    assert paragraphs[0].startswith("DQ Score: ")
    assert "rechazo" not in paragraphs[0]
    assert paragraphs[1].startswith("Tasa de rechazo: <strong>por medir</strong>.")
    assert "no forma parte del DQ Score" in paragraphs[1]
    assert not any(character.isdigit() for character in paragraphs[1])


def test_measures_are_not_a_promise(html: str) -> None:
    assert "No son un límite ni una garantía" in html
    assert "10.00\u00a0GB" in html
    assert "14 GB" not in html
    assert not re.search(r"en producción|24/7|alta disponibilidad", html)


def test_text_is_escaped(tmp_path: Path) -> None:
    def change(results: dict[str, Any], _: object, captures: dict[str, Any]) -> None:
        results["dbt"]["warnings"][0]["name"] = '<script src="//x">'
        captures["images"][0]["title"] = '"><img src=x onerror=alert(1)>'

    _write(tmp_path, change)
    html = page.build(REPO, tmp_path).read_text(encoding="utf-8")

    assert "&lt;script src=&quot;//x&quot;&gt;" in html
    assert "<code>shipment_id</code> no nulo y &lt;único&gt;" in html
    assert "<script" not in html
    assert html.count("<img ") == len(page.IMAGES)


def test_page_has_no_external_resources_and_adapts_to_mobile(html: str) -> None:
    assert re.findall(r'src="([^"]+)"', html) == list(page.IMAGES)
    assert not re.search(r"<script|<link|<iframe|@import|url\(|/home/", html)
    assert 'content="width=device-width, initial-scale=1"' in html
    assert '<html lang="es">' in html
    # Toda tabla se desplaza dentro de su propio marco.
    assert html.count("<table>") == html.count('<div class="scroll"><table>') > 0
    assert html.count('alt="Captura: ') == len(page.IMAGES)


@pytest.mark.parametrize(
    "extra",
    [
        "<script>x()</script>",
        '<img src="https://example.org/x.png">',
        '<a href="https://example.org/">x</a>',
        "<p>/home/user/repo</p>",
        "<style>@import 'x';</style>",
    ],
)
def test_check_rejects_foreign_content(html: str, extra: str) -> None:
    page.check_html(html, REPO)
    with pytest.raises(PageError):
        page.check_html(html + extra, REPO)


MISSING: dict[str, Change] = {
    "commit": lambda r, p, c: r.update(commit=""),
    "fecha": lambda r, p, c: r.pop("checked_at"),
    "sin-zona": lambda r, p, c: r.update(checked_at="2026-12-28T19:09:44"),
    "dag": lambda r, p, c: r["dags"].pop(),
    "dag-programado": lambda r, p, c: r["dags"][0].update(run_type="scheduled"),
    "dbt": lambda r, p, c: r.pop("dbt"),
    "dbt-fallo": lambda r, p, c: r["dbt"].update(statuses={"pass": 4, "error": 1}, warnings=[]),
    "avisos": lambda r, p, c: r["dbt"]["warnings"].pop(),
    "conteo": lambda r, p, c: r["counts"].popitem(),
    "tabla-vacia": lambda r, p, c: r["counts"].update({TABLES[0]: 0}),
    "score": lambda r, p, c: r["quality"].update(score=None),
    "reglas": lambda r, p, c: r["quality"].update(rules=[]),
    "valor-regla": lambda r, p, c: r["quality"]["rules"][0].update(value="alto"),
    "valor-infinito": lambda r, p, c: r["quality"]["rules"][0].update(value="NaN"),
    "fecha-regla": lambda r, p, c: r["quality"]["rules"][0].update(measured_on=None),
    "fase": lambda r, p, c: p.pop(3),
    "fase-fallida": lambda r, p, c: p[-1].update(exit_code=1),
    "disco": lambda r, p, c: p[0].update(disks={}),
    "captura-registro": lambda r, p, c: c["images"].pop(),
    "chrome": lambda r, p, c: c.update(chrome=""),
    "otro-ensayo": lambda r, p, c: c.update(run_id="rehearsal_8_1"),
    "grafico-vacio": lambda r, p, c: c["images"][0].update(empty_charts=["Costo"]),
}


@pytest.mark.parametrize("change", MISSING.values(), ids=MISSING.keys())
def test_missing_data_leaves_no_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: Change
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/platform")
    site = _write(tmp_path, change)
    (site / "index.html").write_text("anterior", encoding="utf-8")

    assert page.main([], work_dir=tmp_path) == 1
    assert not (site / "index.html").exists()


@pytest.mark.parametrize(
    "name", ["results.json", "phases.jsonl", "captures.json", "site/my-operations.png"]
)
def test_missing_file_leaves_no_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/platform")
    site = _write(tmp_path)
    (tmp_path / name).unlink()

    assert page.main([], work_dir=tmp_path) == 1
    assert not (site / "index.html").exists()


@pytest.mark.parametrize("content", [b"", b"<html>no es una imagen de verdad</html>"])
def test_invalid_image_leaves_no_page(tmp_path: Path, content: bytes) -> None:
    site = _write(tmp_path)
    (site / "data-quality.png").write_bytes(content)
    with pytest.raises(PageError, match="no es una imagen PNG"):
        page.build(REPO, tmp_path)
    assert not (site / "index.html").exists()


def test_unlisted_file_is_rejected(tmp_path: Path) -> None:
    site = _write(tmp_path)
    (site / "images.log").write_text("registro", encoding="utf-8")
    with pytest.raises(PageError, match="images.log"):
        page.build(REPO, tmp_path)
    assert not (site / "index.html").exists()


def test_repository_comes_from_github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write(tmp_path)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert page.main([], work_dir=tmp_path) == 1

    monkeypatch.delenv("GITHUB_SERVER_URL", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/platform")
    assert page.main([], work_dir=tmp_path) == 0
    assert REPO in (tmp_path / "site" / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        # Valores del ensayo del 2026-12-28.
        ("100.0000000000000000", "100"),
        ("99.6653225806451613", "99.66"),
        ("99.6633064516129032", "99.66"),
        ("67.2364672364672365", "67.23"),
        ("98.0189897251062456", "98.01"),
        ("100", "100"),
        ("0", "0"),
        ("80.0000", "80"),
        ("sin dato", "sin dato"),
        # Casos límite.
        ("99.999", "99.99"),
        ("99.9999999999999999", "99.99"),
        ("99.50", "99.5"),
        ("0.0000", "0"),
        ("1E+2", "100"),
        (97.3, "97.3"),
    ],
)
def test_percentages_have_two_decimals_at_most(value: object, shown: str) -> None:
    assert page.decimal(value) == shown


def test_counts_are_rounded_up() -> None:
    values = ("0", "0.0000", "0.0001", "3", "2.001")
    assert [page.decimal(value, percent=False) for value in values] == [
        "0",
        "0",
        "0.01",
        "3",
        "2.01",
    ]


def test_a_failed_rule_never_looks_met(tmp_path: Path) -> None:
    def change(results: dict[str, Any], *_: object) -> None:
        percent, _, count = results["quality"]["rules"]
        percent.update(value="99.9999999999999999", alerted=True)
        count.update(value="0.0001", threshold="0", rows_evaluated=700, alerted=True)

    _write(tmp_path, change)
    html = page.build(REPO, tmp_path).read_text(encoding="utf-8")

    cells = r'<td class="number">([^<]*)</td>'
    rows = re.findall(rf"{cells}{cells}<td><span class=\"bad\">no cumple</span>", html)
    assert rows == [("99.99\u00a0%", "100 %"), ("97.3\u00a0%", "100 %"), ("0.01", "0")]


def test_durations_do_not_show_sixty_seconds() -> None:
    assert [page.duration(value) for value in (1.7, 60, 119.7, 842)] == [
        "1.7 s",
        "1 min 0 s",
        "2 min 0 s",
        "14 min 2 s",
    ]
