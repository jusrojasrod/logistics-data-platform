"""Pruebas de las capturas de revisión con un ChromeDriver simulado. No abre ningún navegador."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from scripts.rehearsal import capture, page, preview
from scripts.rehearsal.capture import CaptureError, DriverError
from scripts.rehearsal.phase import LIMITS, STEPS

PNG = b"\x89PNG\r\n\x1a\n"
FILES = [
    "index-1280.png",
    "index-360.png",
    "index.pdf",
    "rehearsal-1280.png",
    "rehearsal-360.png",
    "rehearsal.pdf",
]


class FakeChrome:
    """Lo que responde Chrome a las órdenes de ``preview.py``."""

    def __init__(self) -> None:
        self.url = ""
        self.size: tuple[int, int] | None = None
        self.sizes: list[tuple[int, int]] = []
        self.shots: list[str] = []
        self.closed = 0
        # Lo que cambia cada prueba, por página y ancho.
        self.height = 5000
        self.grows_to = 0
        self.wide: dict[tuple[str, int], int] = {}
        self.tall: dict[tuple[str, int], int] = {}
        self.broken: dict[tuple[str, int], list[str]] = {}
        self.pending: list[str] = []
        self.ignores_width = False
        self.document = b"%PDF-1.4"
        self.unstable = 0

    @property
    def key(self) -> tuple[str, int]:
        return self.url.rsplit("/", 1)[-1], self.size[0] if self.size else 0

    def script(self, script: str) -> Any:
        assert self.size
        width, height = self.size
        if script == preview.SIZE:
            grown = self.grows_to if self.grows_to and height > preview.HEIGHT else self.height
            return {
                "viewport": 500 if self.ignores_width else width,
                "width": self.wide.get(self.key, width),
                "height": self.tall.get(self.key, grown),
            }
        if script == preview.PENDING_IMAGES:
            # Las imágenes fuera de la vista no se cargan.
            return self.pending or ([] if height >= self.height else ["lejos.png"])
        assert script == preview.BROKEN_IMAGES
        return self.broken.get(self.key, [])

    def answer(self, method: str, path: str, body: Mapping[str, Any]) -> Any:
        order = f"{method} {path.removeprefix('/session/s1').lstrip('/')}"
        match order:
            case "POST session":
                return {"sessionId": "s1", "capabilities": {"browserVersion": "146.0.1.2"}}
            case "DELETE ":
                self.closed += 1
            case "POST url":
                self.url = body["url"]
            case "POST goog/cdp/execute":
                params = body["params"]
                self.size = (params["width"], params["height"]) if params else None
                if self.size:
                    self.sizes.append(self.size)
            case "POST execute/sync":
                return self.script(body["script"])
            case "POST execute/async":
                assert body["script"] == preview.PAINTED
            case "GET screenshot":
                self.shots.append(f"{self.key[0]} {self.size}")
                image = PNG + repr((self.key, self.size)).encode()
                if self.unstable:
                    self.unstable -= 1
                    image += b" sin pintar %d" % self.unstable
                return base64.b64encode(image).decode("ascii")
            case "POST print":
                assert self.size is None
                assert body["page"] == {"width": 21.0, "height": 29.7}
                return base64.b64encode(self.document).decode("ascii")
            case _:
                raise DriverError(f"orden desconocida {order}")
        return None


@pytest.fixture
def chrome(monkeypatch: pytest.MonkeyPatch) -> FakeChrome:
    fake = FakeChrome()
    monkeypatch.setattr(preview, "chromedriver", lambda: nullcontext("http://127.0.0.1:1"))
    monkeypatch.setattr(
        capture.Browser,
        "_request",
        lambda _, method, path, body=None: fake.answer(method, path, body or {}),
    )
    return fake


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    site.mkdir()
    for name in (*preview.PAGES, *page.IMAGES):
        (site / name).write_text(name, encoding="utf-8")
    return tmp_path


def _names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


def _take(work_dir: Path) -> list[Path]:
    return preview.capture_pages(work_dir, seconds=0.05, poll=0.001)


def test_six_files_stay_out_of_the_published_folder(chrome: FakeChrome, work_dir: Path) -> None:
    before = _names(work_dir / "site")
    old = work_dir / "preview" / "anterior.png"
    old.parent.mkdir()
    old.write_bytes(PNG)

    files = _take(work_dir)

    assert sorted(path.name for path in files) == _names(work_dir / "preview") == FILES
    assert _names(work_dir / "site") == before
    assert not (work_dir / "diagnostics").exists()
    assert all(path.read_bytes().startswith((PNG, b"%PDF-")) for path in files)
    assert chrome.closed == 1


def test_each_width_covers_the_whole_page(chrome: FakeChrome, work_dir: Path) -> None:
    _take(work_dir)
    assert preview.WIDTHS == (360, 1280)
    assert chrome.sizes == [(360, 900), (360, 5000), (1280, 900), (1280, 5000)] * 2
    # Dos imágenes iguales seguidas en cada una.
    assert chrome.shots == [
        f"{name} ({width}, 5000)"
        for name in preview.PAGES
        for width in preview.WIDTHS
        for _ in range(2)
    ]


def test_height_is_measured_again_with_the_images(chrome: FakeChrome, work_dir: Path) -> None:
    chrome.grows_to = 6000
    _take(work_dir)
    assert set(chrome.shots) == {
        f"{name} ({width}, 6000)" for name in preview.PAGES for width in preview.WIDTHS
    }


def test_half_painted_image_is_not_kept(chrome: FakeChrome, work_dir: Path) -> None:
    chrome.unstable = 3
    _take(work_dir)
    assert b"sin pintar" not in (work_dir / "preview" / "index-360.png").read_bytes()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"wide": {("index.html", 360): 412}}, "index.html a 360 px: la página se desborda"),
        ({"tall": {("index.html", 360): 16_001}}, "index.html a 360 px: la página mide 16001 px"),
        (
            {"broken": {("index.html", 360): ["data-quality.png"]}},
            "index.html a 360 px: imágenes que no cargan: data-quality.png",
        ),
    ],
    ids=["desborde", "alto", "imagen"],
)
def test_wrong_page_fails_and_leaves_its_image(
    chrome: FakeChrome, work_dir: Path, changes: dict[str, Any], message: str
) -> None:
    vars(chrome).update(changes)

    with pytest.raises(CaptureError, match=message) as error:
        _take(work_dir)

    assert str(error.value).startswith("fallos: 1\n")
    assert _names(work_dir / "diagnostics") == ["failed-index-360.png"]
    assert not (work_dir / "preview").exists()
    # Las demás también se prueban.
    assert any(shot.startswith("rehearsal.html (1280") for shot in chrome.shots)
    assert chrome.closed == 1


def test_tallest_page_and_exact_width_pass(chrome: FakeChrome, work_dir: Path) -> None:
    chrome.height = preview.MAX_HEIGHT
    assert len(_take(work_dir)) == 6


def test_all_failures_are_listed(chrome: FakeChrome, work_dir: Path) -> None:
    chrome.wide = {("index.html", 360): 400, ("rehearsal.html", 1280): 1300}
    with pytest.raises(CaptureError) as error:
        _take(work_dir)
    assert str(error.value).splitlines() == [
        "fallos: 2",
        "index.html a 360 px: la página se desborda: mide 400 px de ancho",
        "rehearsal.html a 1280 px: la página se desborda: mide 1300 px de ancho",
    ]
    assert _names(work_dir / "diagnostics") == ["failed-index-360.png", "failed-rehearsal-1280.png"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"pending": ["data-quality.png"]}, "imágenes sin cargar"),
        ({"ignores_width": True}, "la ventana mide 500 px de ancho"),
        ({"unstable": 10**6}, "la página sigue cambiando"),
        ({"document": b"<html>"}, "la impresión no es un PDF"),
    ],
    ids=["carga", "ancho", "inestable", "pdf"],
)
def test_unreliable_result_fails(
    chrome: FakeChrome, work_dir: Path, changes: dict[str, Any], message: str
) -> None:
    vars(chrome).update(changes)
    with pytest.raises(CaptureError, match=message):
        _take(work_dir)
    assert not (work_dir / "preview").exists()


def test_missing_page_fails(
    chrome: FakeChrome, work_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (work_dir / "site" / "rehearsal.html").unlink()
    assert preview.main([], work_dir=work_dir) == 1
    assert "preview: faltan páginas: rehearsal.html" in capsys.readouterr().err
    assert chrome.shots == []


def test_main_reports_the_result(
    chrome: FakeChrome, work_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert preview.main([], work_dir=work_dir) == 0
    assert "preview: 6 archivos para revisar" in capsys.readouterr().out
    assert preview.main(["x"], work_dir=work_dir) == 2


def test_it_runs_in_the_page_phase_after_the_pages() -> None:
    body = STEPS.read_text(encoding="utf-8").split("phase_page() {")[1].split("}")[0]
    assert [line.split(".")[-1] for line in body.split("\n") if line.strip()] == ["page", "preview"]
    assert LIMITS["page"] == 5
    assert sum(LIMITS.values()) == 250
