"""Capturas de las dos páginas en móvil y en ordenador, para revisarlas antes de publicar.

Uso, después de generar las páginas:
    python -m scripts.rehearsal.preview

Abre ``site/index.html`` y ``site/rehearsal.html`` desde el disco, a 360 y a 1280 px, con el
ChromeDriver de la máquina. Una página falla si se desborda a lo ancho, si le falta una imagen o
si es demasiado alta.

Deja cuatro PNG y dos PDF en ``preview/``, fuera de ``site/``: no se publican. Solo se escriben
si están todos. Si algo falla, se prueban también las demás páginas, sus imágenes quedan en
``diagnostics/`` y sale con 1.
"""

from __future__ import annotations

import base64
import shutil
import sys
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from scripts.rehearsal.capture import Browser, CaptureError, chromedriver, wait_until
from scripts.rehearsal.page import INDEX, TECHNICAL
from scripts.rehearsal.phase import WORK_DIR

PAGES: tuple[str, ...] = (INDEX, TECHNICAL)
WIDTHS: tuple[int, ...] = (360, 1280)
# Alto inicial de la ventana; después abarca toda la página.
HEIGHT = 900
MAX_HEIGHT = 16_000
READY_SECONDS = 20.0
POLL_SECONDS = 0.1
# A4, en centímetros.
PAPER = {
    "page": {"width": 21.0, "height": 29.7},
    "margin": {"top": 1.2, "bottom": 1.2, "left": 1.2, "right": 1.2},
}

SIZE = """
const root = document.documentElement;
return {viewport: window.innerWidth, width: Math.max(root.scrollWidth, document.body.scrollWidth),
  height: Math.max(root.scrollHeight, document.body.scrollHeight)};
"""
# Imágenes que aún cargan y las que terminaron sin contenido.
PENDING_IMAGES = """
return [...document.images].filter((image) => !image.complete)
  .map((image) => image.getAttribute('src'));
"""
BROKEN_IMAGES = """
return [...document.images].filter((image) => image.naturalWidth === 0)
  .map((image) => image.getAttribute('src'));
"""
# Avisa cuando Chrome ya ha pintado la página con su tamaño nuevo.
PAINTED = """
const done = arguments[arguments.length - 1];
requestAnimationFrame(() => requestAnimationFrame(() => done(true)));
"""


class PageBrowser(Browser):
    """Navegador que fija el ancho de la página y la imprime."""

    def set_size(self, width: int, height: int) -> None:
        """La ventana de Chrome no baja a 360 px: el ancho se fija en la página."""
        self._post(
            "goog/cdp/execute",
            cmd="Emulation.setDeviceMetricsOverride",
            params={"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )

    def wait_painted(self) -> None:
        self._post("execute/async", script=PAINTED, args=[])

    def clear_size(self) -> None:
        self._post("goog/cdp/execute", cmd="Emulation.clearDeviceMetricsOverride", params={})

    def pdf(self) -> bytes:
        return base64.b64decode(self._post("print", **PAPER))


def _check_size(size: dict[str, Any], width: int) -> None:
    if size["viewport"] != width:
        raise CaptureError(f"la ventana mide {size['viewport']} px de ancho")
    if size["width"] > width:
        raise CaptureError(f"la página se desborda: mide {size['width']} px de ancho")
    if size["height"] > MAX_HEIGHT:
        raise CaptureError(f"la página mide {size['height']} px de alto; el máximo es {MAX_HEIGHT}")


def _stable_screenshot(browser: PageBrowser, *, seconds: float, poll: float) -> bytes:
    """Imagen repetida dos veces igual.

    Recién ampliada la ventana, Chrome puede devolver la cabecera repetida en lugar de la página.
    """
    images = [b"", b""]

    def stable() -> bool:
        browser.wait_painted()
        images[:] = images[1], browser.screenshot()
        return images[0] == images[1]

    wait_until(stable, "la página sigue cambiando", seconds=seconds, poll=poll)
    return images[1]


def take(browser: PageBrowser, url: str, width: int, *, seconds: float, poll: float) -> bytes:
    """Imagen de la página completa a un ancho, ya con todas sus imágenes."""
    browser.set_size(width, HEIGHT)
    browser.open(url)
    size = browser.run(SIZE)
    _check_size(size, width)
    # Las imágenes fuera de la vista no se cargan: la ventana tiene que abarcar la página.
    browser.set_size(width, size["height"])
    wait_until(
        lambda: not browser.run(PENDING_IMAGES), "imágenes sin cargar", seconds=seconds, poll=poll
    )
    if broken := browser.run(BROKEN_IMAGES):
        raise CaptureError(f"imágenes que no cargan: {', '.join(broken)}")
    final = browser.run(SIZE)
    _check_size(final, width)
    if final["height"] != size["height"]:
        browser.set_size(width, final["height"])
    return _stable_screenshot(browser, seconds=seconds, poll=poll)


def _save_failure(browser: PageBrowser, folder: Path, name: str) -> None:
    try:
        image = browser.screenshot()
    except CaptureError as error:
        print(f"preview: {name} queda sin imagen: {error}", file=sys.stderr, flush=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(image)


def _review(
    browser: PageBrowser, work_dir: Path, *, seconds: float, poll: float
) -> tuple[dict[str, bytes], list[str]]:
    """Archivos de revisión y fallos de las dos páginas."""
    files: dict[str, bytes] = {}
    failures = []
    for page in PAGES:
        url, stem = (work_dir / "site" / page).resolve().as_uri(), Path(page).stem
        for width in WIDTHS:
            name = f"{stem}-{width}.png"
            try:
                files[name] = take(browser, url, width, seconds=seconds, poll=poll)
                print(f"preview: {name}", flush=True)
            except CaptureError as error:
                failures.append(f"{page} a {width} px: {error}")
                _save_failure(browser, work_dir / "diagnostics", f"failed-{name}")
        try:
            browser.clear_size()
            document = browser.pdf()
            if not document.startswith(b"%PDF-"):
                raise CaptureError("la impresión no es un PDF")
            files[f"{stem}.pdf"] = document
            print(f"preview: {stem}.pdf", flush=True)
        except CaptureError as error:
            failures.append(f"{page} impresa: {error}")
    return files, failures


def capture_pages(
    work_dir: Path = WORK_DIR, *, seconds: float = READY_SECONDS, poll: float = POLL_SECONDS
) -> list[Path]:
    """Revisa las dos páginas y escribe juntos los seis archivos de ``preview/``."""
    folder = work_dir / "preview"
    with suppress(FileNotFoundError):
        shutil.rmtree(folder)
    if missing := [name for name in PAGES if not (work_dir / "site" / name).is_file()]:
        raise CaptureError(f"faltan páginas: {', '.join(missing)}")
    with chromedriver() as driver_url, PageBrowser(driver_url) as browser:
        files, failures = _review(browser, work_dir, seconds=seconds, poll=poll)
    if failures:
        raise CaptureError(f"fallos: {len(failures)}\n" + "\n".join(failures))
    folder.mkdir(parents=True)
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return [folder / name for name in files]


def main(argv: Sequence[str] | None = None, *, work_dir: Path = WORK_DIR) -> int:
    if argv if argv is not None else sys.argv[1:]:
        print("preview: no admite argumentos", file=sys.stderr)
        return 2
    try:
        files = capture_pages(work_dir)
    except (CaptureError, OSError, KeyError) as error:
        print(f"preview: {error}", file=sys.stderr)
        return 1
    print(f"preview: {len(files)} archivos para revisar")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
