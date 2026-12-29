"""Capturas de los dashboards y de Airflow con el Chrome de la máquina de GitHub.

Uso, solo en GitHub Actions:
    python -m scripts.rehearsal.capture

Maneja ChromeDriver por HTTP. En Superset entra con usuarios de BI de prueba. Una página
se captura cuando tiene todos sus gráficos, ninguno está cargando ni en error y ninguno
está vacío, salvo los de ``ALLOWED_EMPTY``. Un gráfico con ejes pero sin puntos no se
detecta desde fuera, así que las imágenes las revisa una persona.

El acceso se intenta dos veces como máximo por usuario, y cada fallo queda en el registro. Si
la página avisa de credenciales incorrectas, no se repite.

Antes de cada captura se buscan los secretos del ``.env`` en la página y en sus campos: el
texto de una imagen no se puede buscar después. Si aparece alguno, no se captura.

Las imágenes y ``captures.json`` se escriben solo si están todas. Si falla una página, se
prueban también las demás: en ``diagnostics/`` quedan ``failed-<página>.png``, tras la
misma búsqueda, y las capturas correctas. Al final sale con 1 y lista todos los fallos.
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from scripts.rehearsal.checks import CheckError, rehearsal_run_id
from scripts.rehearsal.environment import DEFAULT_ENV, ROOT, parse, secret_values
from scripts.rehearsal.phase import EXIT_NOT_RUNNER, WORK_DIR, redact

SUPERSET_URL = "http://127.0.0.1:8088"
AIRFLOW_URL = "http://127.0.0.1:8080"
DASHBOARDS = ROOT / "dashboards" / "superset" / "dashboards"
# Usuario de prueba y archivos de los dashboards que abre.
SUPERSET_USERS: dict[str, tuple[str, ...]] = {
    "bi_governance": ("operations_overview", "commercial_profitability", "data_quality"),
    "bi_carrier_alpha": ("my_operations",),
}
# El gráfico está vacío por diseño en el dashboard.
ALLOWED_EMPTY = frozenset({"DQ Score (sin datos)"})
AIRFLOW_DAG = "dag_build_marts"
AIRFLOW_FILE = "airflow-build-marts.png"

WINDOW = (1600, 1000)
MAX_HEIGHT = 8000
READY_SECONDS = 150.0
POLL_SECONDS = 2.0
LOGIN_ATTEMPTS = 2
# Plazo de cada intento de acceso completo, no de cada espera.
LOGIN_SECONDS = 60.0
HTTP_SECONDS = 120.0
ELEMENT_KEY = "element-6066-11e4-a52e-4f735466cecf"
CHROME_ARGS: tuple[str, ...] = (
    "--headless=new",
    # Solo abre páginas locales, en una máquina que se destruye al terminar.
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--hide-scrollbars",
    "--lang=en-US",
    f"--window-size={WINDOW[0]},{WINDOW[1]}",
)

# La versión compilada de Superset no lleva los atributos `data-test`; sí las clases.
DASHBOARD_STATE = """
const all = (selector, root = document) => [...root.querySelectorAll(selector)];
const visible = (node) => node.getClientRects().length > 0;
return {
  containers: all('.chart-container').length,
  loading: all('.loading').length,
  alerts: all('[role=alert]').filter(visible).map((n) => n.textContent.trim().slice(0, 200)),
  charts: all('.chart-slice').map((chart) => ({
    name: chart.getAttribute('data-test-chart-name')
      || (chart.querySelector('.header-title') || chart).textContent.trim().slice(0, 80),
    painted: chart.querySelector('canvas, table, .header-line') !== null,
    empty: chart.querySelector('.ant-empty-description, .no-results-title, .dt-no-results') !== null
      || all('.header-line', chart).some((n) => n.textContent.trim() === 'No data'),
  })),
};
"""
AIRFLOW_STATE = """
const all = (selector, root = document) => [...root.querySelectorAll(selector)];
const card = document.querySelector('[data-testid=header-card]');
return {
  title: card ? card.textContent : '',
  states: card ? all('[data-testid=state-badge]', card).map((n) => n.textContent.trim()) : [],
  tasks: all('tbody [data-testid=state-badge]').length,
  loading: all('[data-testid=skeleton], .chakra-skeleton').length,
  alerts: all('[data-testid=error-alert]').map((n) => n.textContent.trim().slice(0, 200)),
};
"""
LOGGED_IN = "return !location.pathname.includes('/login');"
# Superset guarda el aviso en los datos de la página, que siguen ahí cuando el mensaje visible
# desaparece; Airflow lo escribe en el formulario. Solo devuelve sí o no.
LOGIN_WARNING = """
const texts = [document.body ? document.body.innerText : ''];
const app = document.querySelector('#app[data-bootstrap]');
if (app) {
  try {
    const common = JSON.parse(app.dataset.bootstrap).common || {};
    texts.push(JSON.stringify(common.flash_messages || []));
  } catch (error) {
    // Sin datos legibles queda el texto visible.
  }
}
return /invalid (login|credentials)/i.test(texts.join(' '));
"""
PAGE_CONTENT = """
return [location.href, document.title, document.documentElement.outerHTML,
  document.body ? document.body.innerText : '',
  ...[...document.querySelectorAll('input, textarea, select')].map((n) => n.value || '')];
"""
PAGE_SIZE = """
return {
  needed: Math.max(document.documentElement.scrollHeight, document.body.scrollHeight),
  frame: Math.max(0, window.outerHeight - window.innerHeight),
};
"""


class CaptureError(RuntimeError):
    """No se puede tomar una captura fiable."""


class SecretVisibleError(CaptureError):
    """La página contiene un secreto: no se captura, tampoco como diagnóstico."""


class LoginRejectedError(CaptureError):
    """La página avisa de credenciales incorrectas: repetir no serviría."""


class DriverError(CaptureError):
    """ChromeDriver ha rechazado una orden."""


@dataclass(frozen=True)
class Target:
    """Una página que se captura y cómo saber que está lista."""

    file: str
    title: str
    url: str
    charts: int = 0
    run_id: str = ""


@dataclass(frozen=True)
class Access:
    """Un usuario y las páginas que abre en su propia sesión del navegador."""

    step: str
    login_url: str
    user: str
    password: str = field(repr=False)
    targets: tuple[Target, ...]

    @staticmethod
    def pages(targets: Sequence[Target]) -> str:
        return ", ".join(Path(target.file).stem for target in targets)


def read_dashboard(name: str) -> Target:
    """Dirección, título y número de gráficos, leídos del YAML del dashboard."""
    text = (DASHBOARDS / f"{name}.yaml").read_text(encoding="utf-8")
    slug = re.search(r"^slug: (\S+)$", text, re.M)
    title = re.search(r"^dashboard_title: (.+)$", text, re.M)
    charts = len(re.findall(r"^\s+chartId: \d+$", text, re.M))
    if slug is None or title is None or charts == 0:
        raise CaptureError(f"{name}.yaml no tiene slug, título o gráficos")
    return Target(
        file=f"{slug[1]}.png",
        title=title[1],
        url=f"{SUPERSET_URL}/superset/dashboard/{slug[1]}/?standalone=1",
        charts=charts,
    )


def airflow_target(run_id: str) -> Target:
    return Target(
        file=AIRFLOW_FILE,
        title=f"Ejecución de {AIRFLOW_DAG} en Airflow",
        url=f"{AIRFLOW_URL}/dags/{AIRFLOW_DAG}/runs/{quote(run_id, safe='')}",
        run_id=run_id,
    )


# --- Navegador ------------------------------------------------------------------------


class Browser:
    """Una sesión de Chrome, que se cierra siempre al salir del bloque ``with``."""

    def __init__(self, driver_url: str) -> None:
        self._driver_url = driver_url
        self._http = requests.Session()
        self._http.trust_env = False
        self._session = ""
        self.version = ""

    def __enter__(self) -> Browser:
        options = {"args": list(CHROME_ARGS)}
        capabilities = {"browserName": "chrome", "goog:chromeOptions": options}
        value = self._request("POST", "/session", {"capabilities": {"alwaysMatch": capabilities}})
        self._session = f"/session/{value['sessionId']}"
        self.version = str(value["capabilities"].get("browserVersion", ""))
        return self

    def __exit__(self, *_: object) -> None:
        try:
            self._request("DELETE", self._session)
        except CaptureError as error:
            print(f"capture: no se cerró la sesión del navegador: {error}", file=sys.stderr)
        finally:
            self._http.close()

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        # Los mensajes nombran la orden, nunca su contenido: puede llevar una contraseña.
        action = path.rsplit("/", 1)[-1]
        try:
            response = self._http.request(
                method,
                self._driver_url + path,
                json=dict(body or {}) if method == "POST" else None,
                timeout=HTTP_SECONDS,
            )
            value = response.json()["value"]
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            raise DriverError(f"{method} {action}: {type(error).__name__}") from None
        if response.status_code != 200:
            detail = value if isinstance(value, dict) else {}
            message = (str(detail.get("message", "")).splitlines() or [""])[0]
            raise DriverError(f"{method} {action}: {detail.get('error')}: {message}")
        return value

    def _post(self, command: str, **body: Any) -> Any:
        return self._request("POST", f"{self._session}/{command}", body)

    def open(self, url: str) -> None:
        self._post("url", url=url)

    def run(self, script: str) -> Any:
        return self._post("execute/sync", script=script, args=[])

    def _element(self, selector: str) -> str:
        value = self._post("element", using="css selector", value=selector)
        return f"element/{value[ELEMENT_KEY]}"

    def type(self, selector: str, text: str) -> None:
        self._post(f"{self._element(selector)}/value", text=text)

    def click(self, selector: str) -> None:
        self._post(f"{self._element(selector)}/click")

    def resize(self, height: int) -> None:
        self._post("window/rect", width=WINDOW[0], height=height)

    def alive(self) -> bool:
        """Si la sesión sigue respondiendo."""
        try:
            return self.run("return true;") is True
        except DriverError:
            return False

    def screenshot(self) -> bytes:
        return base64.b64decode(self._request("GET", f"{self._session}/screenshot"))


def wait_until(
    probe: Callable[[], bool],
    what: str,
    *,
    seconds: float,
    poll: float,
) -> None:
    """Repite ``probe`` hasta que sea cierto; tolera errores mientras la página navega."""
    deadline = time.monotonic() + seconds
    last = ""
    while True:
        try:
            if probe():
                return
        except DriverError as error:
            last = f" ({error})"
        if time.monotonic() >= deadline:
            raise CaptureError(f"tiempo agotado: {what}{last}")
        time.sleep(poll)


def _attempt_login(
    browser: Browser,
    url: str,
    user: str,
    password: str,
    *,
    seconds: float,
    poll: float,
    retry: bool,
) -> None:
    """Un intento de acceso, con un solo plazo para todas sus esperas."""
    deadline = time.monotonic() + seconds

    def wait(probe: Callable[[], bool], what: str) -> None:
        wait_until(probe, what, seconds=deadline - time.monotonic(), poll=poll)

    def late() -> bool:
        # El acceso del intento anterior pudo completarse después de su plazo.
        return retry and browser.run(LOGGED_IN)

    def accepted() -> bool:
        if browser.run(LOGGED_IN):
            return True
        if browser.run(LOGIN_WARNING):
            raise LoginRejectedError(f"credenciales rechazadas en el acceso de {user}")
        return False

    submit = "button[type=submit]"
    form = (
        "return document.querySelector('input[type=password]') !== null "
        f"&& document.querySelector('{submit}') !== null;"
    )
    browser.open(url)
    wait(lambda: late() or browser.run(form), "formulario de acceso")
    if late():
        return
    browser.type("input[name=username], input#username", user)
    browser.type("input[type=password]", password)
    wait(
        lambda: browser.run(f"return document.querySelector('{submit}:not([disabled])') !== null;"),
        "botón de acceso",
    )
    browser.click(submit)
    wait(accepted, f"acceso de {user}")


def login(
    browser: Browser, url: str, user: str, password: str, *, seconds: float, poll: float
) -> None:
    """Entra con el formulario de acceso; si falla, lo recarga y prueba una vez más.

    No repite si la página avisa de credenciales incorrectas. Cada intento fallido queda en
    el registro, y ningún mensaje lleva la contraseña.
    """
    limit = min(seconds, LOGIN_SECONDS)
    for attempt in range(1, LOGIN_ATTEMPTS + 1):
        label = f"capture: acceso de {user}, intento {attempt} de {LOGIN_ATTEMPTS}"
        try:
            _attempt_login(
                browser, url, user, password, seconds=limit, poll=poll, retry=attempt > 1
            )
        except CaptureError as error:
            message = redact(str(error), (password,))
            print(f"{label}: {message}", file=sys.stderr, flush=True)
            if isinstance(error, LoginRejectedError) or attempt == LOGIN_ATTEMPTS:
                raise type(error)(message) from None
        else:
            if attempt > 1:
                print(f"{label}: correcto", flush=True)
            return


# --- Estado de la página --------------------------------------------------------------


def dashboard_pending(state: Mapping[str, Any], expected: int) -> str:
    """Qué le falta al dashboard para estar listo; vacío si no le falta nada."""
    if state["alerts"]:
        raise CaptureError(f"la página muestra un error: {state['alerts'][0]}")
    found = (state["containers"], len(state["charts"]))
    if found != (expected, expected):
        return f"{found[0]} gráficos con contenido y {found[1]} huecos; se esperan {expected}"
    if state["loading"]:
        return f"{state['loading']} elementos cargando"
    blank = [chart["name"] for chart in state["charts"] if not (chart["painted"] or chart["empty"])]
    return f"sin dibujar: {', '.join(blank)}" if blank else ""


def airflow_pending(state: Mapping[str, Any], run_id: str) -> str:
    """Qué le falta a la ejecución de Airflow para estar lista."""
    if state["alerts"]:
        raise CaptureError(f"la página muestra un error: {state['alerts'][0]}")
    if run_id not in state["title"]:
        return "no aparece la ejecución"
    if [text.lower() for text in state["states"]] != ["success"]:
        return f"estado {state['states']}"
    if state["loading"]:
        return f"{state['loading']} elementos cargando"
    return "" if state["tasks"] else "no aparecen las tareas"


def empty_charts(state: Mapping[str, Any]) -> list[str]:
    """Gráficos sin datos; falla si alguno no está entre los admitidos."""
    empty = [chart["name"] for chart in state["charts"] if chart["empty"]]
    unexpected = [name for name in empty if name not in ALLOWED_EMPTY]
    if unexpected:
        raise CaptureError(f"gráficos vacíos: {', '.join(unexpected)}")
    return empty


def wait_ready(browser: Browser, target: Target, *, seconds: float, poll: float) -> dict[str, Any]:
    """Espera dos lecturas seguidas iguales y listas, para que acaben las animaciones."""
    deadline = time.monotonic() + seconds
    previous: dict[str, Any] | None = None
    while True:
        try:
            if target.run_id:
                state = browser.run(AIRFLOW_STATE)
                pending = airflow_pending(state, target.run_id)
            else:
                state = browser.run(DASHBOARD_STATE)
                pending = dashboard_pending(state, target.charts)
        except DriverError as error:
            state, pending = {}, str(error)
        if not pending and state == previous:
            return state
        previous = None if pending else state
        if time.monotonic() >= deadline:
            raise CaptureError(f"tiempo agotado: {pending or 'la página sigue cambiando'}")
        time.sleep(poll)


def check_no_secrets(browser: Browser, secrets: Mapping[str, str]) -> None:
    """Falla si un secreto está en la página o en sus campos; nombra solo la variable."""
    if not secrets:
        raise SecretVisibleError("no hay secretos que buscar")
    # Sin distinguir mayúsculas: el estilo de la página puede cambiarlas.
    content = "\n".join(browser.run(PAGE_CONTENT)).casefold()
    found = sorted(name for name, value in secrets.items() if value.casefold() in content)
    if found:
        raise SecretVisibleError(f"la página contiene {', '.join(found)}; no se captura")


def safe_screenshot(browser: Browser, secrets: Mapping[str, str]) -> bytes:
    check_no_secrets(browser, secrets)
    return browser.screenshot()


def capture_target(
    browser: Browser, target: Target, secrets: Mapping[str, str], *, seconds: float, poll: float
) -> tuple[bytes, list[str]]:
    """Imagen de una página lista y nombres de sus gráficos vacíos admitidos."""
    browser.resize(WINDOW[1])
    browser.open(target.url)
    if target.run_id:
        wait_ready(browser, target, seconds=seconds, poll=poll)
        return safe_screenshot(browser, secrets), []
    # Los gráficos fuera de la vista no se cargan: la ventana tiene que abarcarlos todos.
    wait_until(
        lambda: len(browser.run(DASHBOARD_STATE)["charts"]) == target.charts,
        f"{target.charts} gráficos en {target.title}",
        seconds=seconds,
        poll=poll,
    )
    size = browser.run(PAGE_SIZE)
    height = max(WINDOW[1], size["needed"] + size["frame"])
    if height > MAX_HEIGHT:
        raise CaptureError(f"la página mide {height} px; el máximo es {MAX_HEIGHT}")
    browser.resize(height)
    state = wait_ready(browser, target, seconds=seconds, poll=poll)
    return safe_screenshot(browser, secrets), empty_charts(state)


class Progress:
    """Capturas y fallos hasta el momento.

    Lo que sirve para diagnosticar se guarda al instante: la fase puede agotar su tiempo.
    """

    def __init__(self, folder: Path, secrets: Mapping[str, str]) -> None:
        self.taken: list[tuple[Target, bytes, list[str]]] = []
        self.failures: list[str] = []
        self._folder = folder
        self._secrets = secrets

    def add(self, target: Target, image: bytes, empty: list[str]) -> None:
        self.taken.append((target, image, empty))
        print(f"capture: {target.file}", flush=True)
        if self.failures:
            self._save(target.file, image)

    def fail(self, step: str, error: CaptureError, browser: Browser | None = None) -> None:
        """Anota el fallo y guarda su imagen, si la página no contiene ningún secreto."""
        message = redact(f"{step}: {error}", self._secrets.values())
        print(f"capture: {message}", file=sys.stderr, flush=True)
        if not self.failures:
            for target, image, _ in self.taken:
                self._save(target.file, image)
        self.failures.append(message)
        if browser is None:
            return
        try:
            self._save(f"failed-{step}.png", safe_screenshot(browser, self._secrets))
        except CaptureError as reason:
            print(f"capture: {step} queda sin imagen: {reason}", file=sys.stderr, flush=True)

    def _save(self, name: str, image: bytes) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        (self._folder / name).write_bytes(image)


def capture_session(
    browser: Browser, access: Access, progress: Progress, secrets: Mapping[str, str], **wait: float
) -> None:
    """Páginas de un usuario. Un fallo en una no impide probar las siguientes."""
    try:
        login(browser, access.login_url, access.user, access.password, **wait)
    except CaptureError as error:
        skipped = CaptureError(f"{error}; sin probar: {access.pages(access.targets)}")
        progress.fail(access.step, skipped, browser)
        return
    for position, target in enumerate(access.targets, start=1):
        try:
            progress.add(target, *capture_target(browser, target, secrets, **wait))
        except CaptureError as error:
            progress.fail(Path(target.file).stem, error, browser)
            pending = access.targets[position:]
            if pending and not browser.alive():
                lost = CaptureError(f"sesión perdida; sin probar: {access.pages(pending)}")
                progress.fail(access.step, lost)
                return


def clear_images(folder: Path) -> None:
    """Quita las imágenes de un intento anterior y la carpeta, si queda vacía."""
    for path in folder.glob("*.png"):
        path.unlink()
    with suppress(OSError):
        folder.rmdir()


def capture_all(
    driver_url: str,
    env: Mapping[str, str],
    secrets: Mapping[str, str],
    run_id: str,
    *,
    work_dir: Path = WORK_DIR,
    seconds: float = READY_SECONDS,
    poll: float = POLL_SECONDS,
) -> dict[str, Any]:
    """Toma las cinco capturas y las escribe juntas, con ``captures.json``.

    Si falla alguna, prueba también las demás y termina con un error que las lista todas.
    """
    site, record = work_dir / "site", work_dir / "captures.json"
    record.unlink(missing_ok=True)
    clear_images(site)
    clear_images(work_dir / "diagnostics")
    accesses = [
        Access(
            step=f"acceso-{user}",
            login_url=f"{SUPERSET_URL}/login/",
            user=user,
            password=env["SUPERSET_BI_TEST_PASSWORD"],
            targets=tuple(read_dashboard(name) for name in names),
        )
        for user, names in SUPERSET_USERS.items()
    ]
    accesses.append(
        Access(
            step="acceso-airflow",
            login_url=f"{AIRFLOW_URL}/auth/login",
            user=env["AIRFLOW_ADMIN_USER"],
            password=env["AIRFLOW_ADMIN_PASSWORD"],
            targets=(airflow_target(run_id),),
        )
    )
    progress = Progress(work_dir / "diagnostics", secrets)
    version = ""
    for access in accesses:
        try:
            with Browser(driver_url) as browser:
                version = browser.version
                capture_session(browser, access, progress, secrets, seconds=seconds, poll=poll)
        except CaptureError as error:
            pages = access.pages(access.targets)
            progress.fail(
                access.step, CaptureError(f"no abre el navegador: {error}; sin probar: {pages}")
            )
    if progress.failures:
        raise CaptureError(f"fallos: {len(progress.failures)}\n" + "\n".join(progress.failures))

    site.mkdir(parents=True, exist_ok=True)
    for target, image, _ in progress.taken:
        (site / target.file).write_bytes(image)
    result = {
        "run_id": run_id,
        "chrome": version,
        "images": [
            {"file": target.file, "title": target.title, "empty_charts": empty}
            for target, _, empty in progress.taken
        ],
    }
    record.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


# --- ChromeDriver ---------------------------------------------------------------------


@contextmanager
def chromedriver(seconds: float = 30.0) -> Iterator[str]:
    """Arranca el ChromeDriver de la máquina en un puerto libre y lo detiene al salir."""
    folder = os.environ.get("CHROMEWEBDRIVER", "")
    program = Path(folder) / "chromedriver"
    if not folder or not program.is_file():
        raise CaptureError("CHROMEWEBDRIVER no apunta a una carpeta con chromedriver")
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    process = subprocess.Popen(
        [str(program), f"--port={port}"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + seconds
        with requests.Session() as http:
            http.trust_env = False
            while True:
                if process.poll() is not None:
                    raise CaptureError(f"chromedriver terminó con {process.returncode}")
                try:
                    if http.get(f"{url}/status", timeout=5).json()["value"]["ready"]:
                        break
                except (requests.RequestException, ValueError, KeyError, TypeError):
                    pass
                if time.monotonic() >= deadline:
                    raise CaptureError("chromedriver no responde")
                time.sleep(0.2)
        yield url
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main(argv: Sequence[str] | None = None, *, env_file: Path = DEFAULT_ENV) -> int:
    if argv if argv is not None else sys.argv[1:]:
        print("capture: no admite argumentos", file=sys.stderr)
        return 2
    # Entra en los servicios con los puertos del entorno local: fuera de GitHub no hace nada.
    if os.environ.get("GITHUB_ACTIONS") != "true":
        print("capture: solo se ejecuta en GitHub Actions", file=sys.stderr)
        return EXIT_NOT_RUNNER
    secrets: dict[str, str] = {}
    try:
        env = parse(env_file.read_text(encoding="utf-8"))
        secrets = secret_values(env_file)
        run_id = rehearsal_run_id()
        with chromedriver() as driver_url:
            result = capture_all(driver_url, env, secrets, run_id, work_dir=WORK_DIR)
    except (CaptureError, CheckError, OSError, KeyError) as error:
        print(f"capture: {redact(str(error), secrets.values())}", file=sys.stderr)
        return 1
    print(f"capture: {len(result['images'])} capturas con Chrome {result['chrome']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
