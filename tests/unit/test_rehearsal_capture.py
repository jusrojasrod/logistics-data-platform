"""Pruebas de las capturas con un ChromeDriver simulado por HTTP. No abre ningún navegador."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import nullcontext
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from scripts.rehearsal import capture
from scripts.rehearsal.capture import CaptureError

RUN = "rehearsal_7_1"
BI_PASSWORD = "b" * 32
ADMIN_PASSWORD = "a" * 32
ENV = {
    "SUPERSET_BI_TEST_PASSWORD": BI_PASSWORD,
    "AIRFLOW_ADMIN_USER": "admin",
    "AIRFLOW_ADMIN_PASSWORD": ADMIN_PASSWORD,
}
SECRETS = {name: value for name, value in ENV.items() if name.endswith("PASSWORD")}
HOME = "http://127.0.0.1/inicio/"
IMAGE = b"\x89PNG\r\n\x1a\nimagen"
FILES = [
    "operations-overview.png",
    "commercial-profitability.png",
    "data-quality.png",
    "my-operations.png",
    "airflow-build-marts.png",
]


class FakeDriver:
    """Lo mínimo de ChromeDriver que usa ``capture.py``, con páginas simuladas."""

    def __init__(self) -> None:
        self.orders: list[str] = []
        self.attempts = 0
        self.open_sessions = 0
        self.closed_sessions = 0
        self.url = ""
        self.fields: dict[str, str] = {}
        self.users: list[str] = []
        self.sends: list[str] = []
        self.logged_in = False
        self.warning = False
        self.heights: list[int] = []
        self.shots: list[str] = []
        self.reads = 0
        # Lo que cambia cada prueba.
        self.broken: dict[str, dict[str, Any]] = {}
        self.secret_pages: tuple[str, ...] = ()
        self.loading_reads = 0
        self.rejected_users: tuple[str, ...] = ()
        self.warned_users: tuple[str, ...] = ()
        self.failed_sends: dict[str, int] = {}
        self.late_users: tuple[str, ...] = ()
        self.already_in = False
        self.dies_on = ""
        self.refused_sessions: tuple[int, ...] = ()

    def page(self) -> str:
        if self.url.endswith(RUN):
            return capture.AIRFLOW_FILE
        return next((name for name in FILES if Path(name).stem in self.url), "")

    def dashboard(self) -> dict[str, Any]:
        target = next(
            item
            for names in capture.SUPERSET_USERS.values()
            for item in map(capture.read_dashboard, names)
            if item.url == self.url
        )
        charts = [
            {"name": f"Gráfico {number}", "painted": True, "empty": False}
            for number in range(target.charts)
        ]
        state = {"containers": target.charts, "loading": 0, "alerts": [], "charts": charts}
        self.reads += 1
        if self.reads <= self.loading_reads:
            state["loading"] = 2
        return state | self.broken.get(target.file, {})

    def script(self, script: str) -> Any:
        if script == capture.DASHBOARD_STATE:
            return self.dashboard()
        if script == capture.AIRFLOW_STATE:
            return {
                "title": f"Dag Run {RUN}",
                "states": ["Success"],
                "tasks": 3,
                "loading": 0,
                "alerts": [],
            }
        if script == capture.PAGE_CONTENT:
            # El estilo de la página puede mostrarla en mayúsculas.
            text = ADMIN_PASSWORD.upper() if self.page() in self.secret_pages else "Página"
            return [self.url, "Título", "<html></html>", text, *self.fields.values()]
        if script == capture.PAGE_SIZE:
            return {"needed": 2100, "frame": 87}
        if script == capture.LOGIN_WARNING:
            return self.warning
        if "input[type=password]" in script:
            return "/login" in self.url
        if "location.pathname" in script:
            return "/login" not in self.url
        return True

    def answer(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        order = f"{method} {re.sub('^/session/s1/?', '', path)}"
        self.orders.append(order)
        if (
            self.dies_on
            and self.page() == self.dies_on
            and order not in ("DELETE ", "POST /session")
        ):
            return 404, {"error": "invalid session id", "message": "sesión perdida"}
        match order:
            case "GET /status":
                return 200, {"ready": True}
            case "POST /session":
                self.attempts += 1
                if self.attempts in self.refused_sessions:
                    return 500, {"error": "session not created", "message": "sin Chrome"}
                self.open_sessions += 1
                self.url, self.logged_in = "", self.already_in
                return 200, {"sessionId": "s1", "capabilities": {"browserVersion": "146.0.1.2"}}
            case "DELETE ":
                self.closed_sessions += 1
                self.fields = {}
            case "POST url":
                self.url, self.fields, self.warning = body["url"], {}, False
                if self.logged_in and "/login" in self.url:
                    self.url = HOME
            case "POST window/rect":
                self.heights.append(body["height"])
            case "POST execute/sync":
                return 200, self.script(body["script"])
            case "POST element":
                name = "password" if "password" in body["value"] else "username"
                name = "submit" if "submit" in body["value"] else name
                return 200, {capture.ELEMENT_KEY: name}
            case "POST element/username/value" | "POST element/password/value":
                self.fields[order.split("/")[1]] = body["text"]
            case "POST element/submit/click":
                user, password = self.fields["username"], self.fields["password"]
                expected = ADMIN_PASSWORD if user == "admin" else BI_PASSWORD
                self.sends.append(user)
                self.warning = user in self.warned_users
                blocked = user in (*self.rejected_users, *self.warned_users)
                if self.sends.count(user) <= self.failed_sends.get(user, 0):
                    blocked = True
                if password == expected and not blocked:
                    self.users.append(user)
                    self.logged_in = True
                    if user not in self.late_users:
                        self.url, self.fields = HOME, {}
            case "GET screenshot":
                self.shots.append(self.page() or self.url)
                return 200, base64.b64encode(IMAGE).decode("ascii")
            case _:
                message = f"orden desconocida {order}\nStacktrace"
                return 404, {"error": "unknown command", "message": message}
        return 200, None


@pytest.fixture
def driver() -> Iterator[tuple[FakeDriver, str]]:
    fake = FakeDriver()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            status, value = fake.answer(self.command, self.path, body)
            content = json.dumps({"value": value}).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = do_DELETE = _reply  # noqa: N815

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,))
    thread.start()
    yield fake, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


def _capture(url: str, work_dir: Path, seconds: float = 0.2) -> dict[str, Any]:
    return capture.capture_all(
        url, ENV, SECRETS, RUN, work_dir=work_dir, seconds=seconds, poll=0.001
    )


def _files(work_dir: Path) -> list[str]:
    return sorted(str(path.relative_to(work_dir)) for path in work_dir.rglob("*") if path.is_file())


def test_expected_charts_are_read_from_the_dashboards() -> None:
    targets = [
        capture.read_dashboard(name) for names in capture.SUPERSET_USERS.values() for name in names
    ]
    assert [(item.file, item.charts) for item in targets] == list(
        zip(FILES[:4], (5, 8, 7, 1), strict=True)
    )


def test_all_pages_are_captured_with_their_users(
    driver: tuple[FakeDriver, str], tmp_path: Path
) -> None:
    fake, url = driver
    fake.loading_reads = 4

    result = _capture(url, tmp_path)

    assert fake.users == ["bi_governance", "bi_carrier_alpha", "admin"]
    assert fake.shots == FILES
    assert fake.open_sessions == fake.closed_sessions == 3
    # La ventana crece hasta abarcar el dashboard, más el marco del navegador.
    assert fake.heights == [1000, 2187] * 4 + [1000]
    assert _files(tmp_path) == sorted(["captures.json", *(f"site/{name}" for name in FILES)])
    assert (tmp_path / "site" / FILES[0]).read_bytes() == IMAGE
    assert json.loads((tmp_path / "captures.json").read_text(encoding="utf-8")) == result
    assert (result["chrome"], result["run_id"]) == ("146.0.1.2", RUN)
    assert [set(item) for item in result["images"]] == [{"file", "title"}] * 5


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"loading": 1}, "1 elementos cargando"),
        ({"alerts": ["Unexpected error"]}, "Unexpected error"),
        ({"containers": 7}, "7 gráficos con contenido"),
        ({"charts": []}, "8 gráficos en Comercial y rentabilidad"),
        (
            {"charts": [{"name": "Costo", "painted": True, "empty": True}] * 8},
            "gráficos vacíos: Costo",
        ),
        (
            {"charts": [{"name": "Costo", "painted": False, "empty": False}] * 8},
            "sin dibujar: Costo",
        ),
    ],
    ids=["cargando", "error", "contenedores", "huecos", "vacio", "sin-dibujar"],
)
def test_unready_dashboard_fails_with_its_reason(
    driver: tuple[FakeDriver, str], tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    fake, url = driver
    fake.broken = {"commercial-profitability.png": changes}

    with pytest.raises(CaptureError, match=message):
        _capture(url, tmp_path)

    # La página que falla y todas las correctas, también la anterior; nada para publicar.
    assert _files(tmp_path) == _diagnostics(
        "failed-commercial-profitability.png",
        *(name for name in FILES if name != "commercial-profitability.png"),
    )
    assert fake.open_sessions == fake.closed_sessions == 3


def test_an_empty_dq_score_is_not_allowed(driver: tuple[FakeDriver, str], tmp_path: Path) -> None:
    fake, url = driver
    total = capture.read_dashboard("data_quality").charts
    charts = [{"name": f"G{number}", "painted": True, "empty": False} for number in range(total)]
    charts[-1] = {"name": "DQ Score de la última medición", "painted": True, "empty": True}
    fake.broken = {"data-quality.png": {"charts": charts}}

    with pytest.raises(CaptureError, match="gráficos vacíos: DQ Score de la última medición"):
        _capture(url, tmp_path)

    assert not (tmp_path / "captures.json").exists()


def _diagnostics(*names: str) -> list[str]:
    return sorted(f"diagnostics/{name}" for name in names)


def test_all_failures_are_reported_at_once(
    driver: tuple[FakeDriver, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, url = driver
    fake.broken = {
        "commercial-profitability.png": {"alerts": ["Duplicate column"]},
        "my-operations.png": {"alerts": ["Sin permiso"]},
    }

    with pytest.raises(CaptureError) as error:
        _capture(url, tmp_path)

    assert str(error.value).splitlines() == [
        "fallos: 2",
        "commercial-profitability: la página muestra un error: Duplicate column",
        "my-operations: la página muestra un error: Sin permiso",
    ]
    assert "Duplicate column" in capsys.readouterr().err
    assert _files(tmp_path) == _diagnostics(
        "operations-overview.png",
        "failed-commercial-profitability.png",
        "data-quality.png",
        "failed-my-operations.png",
        "airflow-build-marts.png",
    )


def test_diagnostics_are_saved_as_soon_as_something_fails(
    driver: tuple[FakeDriver, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, url = driver
    fake.broken = {"commercial-profitability.png": {"alerts": ["Error"]}}
    seen: list[list[str]] = []
    original = capture.login

    def login(*args: Any, **wait: float) -> None:
        seen.append(_files(tmp_path))
        original(*args, **wait)

    monkeypatch.setattr(capture, "login", login)
    with pytest.raises(CaptureError):
        _capture(url, tmp_path)

    first = ["operations-overview.png", "failed-commercial-profitability.png", "data-quality.png"]
    assert seen == [[], _diagnostics(*first), _diagnostics(*first, "my-operations.png")]


@pytest.mark.parametrize("page", FILES)
def test_visible_password_is_never_captured(
    driver: tuple[FakeDriver, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    page: str,
) -> None:
    fake, url = driver
    fake.secret_pages = (page,)

    with pytest.raises(CaptureError, match="AIRFLOW_ADMIN_PASSWORD") as error:
        _capture(url, tmp_path)

    # Esa página no deja imagen y se sigue con las demás.
    others = [name for name in FILES if name != page]
    assert fake.shots == others
    assert _files(tmp_path) == _diagnostics(*others)
    assert ADMIN_PASSWORD not in (str(error.value) + "".join(capsys.readouterr())).lower()
    assert fake.open_sessions == fake.closed_sessions == 3


def test_password_in_an_error_message_is_hidden(
    driver: tuple[FakeDriver, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, url = driver
    fake.broken = {FILES[0]: {"alerts": [f"clave {BI_PASSWORD}"]}}

    with pytest.raises(CaptureError, match=r"clave \*\*\*") as error:
        _capture(url, tmp_path)

    assert BI_PASSWORD not in str(error.value) + "".join(capsys.readouterr())


def test_failed_login_only_skips_the_pages_of_that_user(
    driver: tuple[FakeDriver, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, url = driver
    fake.rejected_users = ("bi_governance",)

    with pytest.raises(CaptureError, match="acceso de bi_governance") as error:
        _capture(url, tmp_path)

    skipped = "sin probar: operations-overview, commercial-profitability, data-quality"
    assert skipped in str(error.value)
    # El formulario aún tiene la contraseña escrita: ese fallo no deja imagen.
    assert fake.shots == FILES[3:]
    assert _files(tmp_path) == _diagnostics(*FILES[3:])
    assert BI_PASSWORD not in str(error.value) + "".join(capsys.readouterr())
    assert fake.open_sessions == fake.closed_sessions == 3


def _output(capsys: pytest.CaptureFixture[str]) -> str:
    """Todo el registro, tras comprobar que no lleva ninguna contraseña."""
    text = "".join(capsys.readouterr())
    assert not [name for name, value in SECRETS.items() if value in text]
    return text


def test_login_succeeds_at_the_first_attempt(
    driver: tuple[FakeDriver, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, url = driver
    _capture(url, tmp_path)
    assert fake.sends == ["bi_governance", "bi_carrier_alpha", "admin"]
    assert "intento" not in _output(capsys)


def test_login_succeeds_at_the_second_attempt(
    driver: tuple[FakeDriver, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, url = driver
    fake.failed_sends = {"bi_governance": 1}

    assert len(_capture(url, tmp_path)["images"]) == 5

    assert fake.sends == ["bi_governance"] * 2 + ["bi_carrier_alpha", "admin"]
    lines = [line for line in _output(capsys).splitlines() if "intento" in line]
    assert sorted(lines) == [
        "capture: acceso de bi_governance, intento 1 de 2: "
        "tiempo agotado: acceso de bi_governance",
        "capture: acceso de bi_governance, intento 2 de 2: correcto",
    ]


def test_login_fails_after_two_attempts(
    driver: tuple[FakeDriver, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, url = driver
    fake.rejected_users = ("bi_governance",)

    with pytest.raises(CaptureError, match="fallos: 1") as error:
        _capture(url, tmp_path)

    skipped = "sin probar: operations-overview, commercial-profitability, data-quality"
    assert str(error.value).endswith(skipped)
    assert fake.sends == ["bi_governance"] * 2 + ["bi_carrier_alpha", "admin"]
    text = _output(capsys)
    assert "intento 1 de 2: tiempo agotado" in text
    assert "intento 2 de 2: tiempo agotado" in text
    assert "correcto" not in text


@pytest.mark.parametrize("user", ["bi_governance", "admin"], ids=["superset", "airflow"])
def test_wrong_credentials_are_not_retried(
    driver: tuple[FakeDriver, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    user: str,
) -> None:
    fake, url = driver
    fake.warned_users = (user,)

    with pytest.raises(CaptureError, match=f"credenciales rechazadas en el acceso de {user}"):
        _capture(url, tmp_path)

    assert fake.sends == ["bi_governance", "bi_carrier_alpha", "admin"]
    text = _output(capsys)
    assert f"acceso de {user}, intento 1 de 2: credenciales rechazadas" in text
    assert "intento 2" not in text


@pytest.mark.parametrize("sends", [0, 1], ids=["ya-dentro", "tarde"])
def test_late_login_counts_only_at_the_second_attempt(
    driver: tuple[FakeDriver, str], capsys: pytest.CaptureFixture[str], sends: int
) -> None:
    fake, url = driver
    fake.already_in = sends == 0
    fake.late_users = ("bi_governance",)

    with capture.Browser(url) as browser:
        capture.login(
            browser,
            f"{capture.SUPERSET_URL}/login/",
            "bi_governance",
            BI_PASSWORD,
            seconds=0.2,
            poll=0.001,
        )

    # El primer intento agota su plazo; el segundo encuentra la sesión y no envía nada.
    assert len(fake.sends) == sends
    text = _output(capsys)
    assert "intento 1 de 2: tiempo agotado" in text
    assert "intento 2 de 2: correcto" in text


@pytest.mark.parametrize(("limit", "seconds"), [(0.05, 60.0), (60.0, 0.05)])
def test_login_uses_the_shorter_deadline(
    driver: tuple[FakeDriver, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    limit: float,
    seconds: float,
) -> None:
    fake, url = driver
    fake.rejected_users = ("admin",)
    monkeypatch.setattr(capture, "LOGIN_SECONDS", limit)
    start = time.monotonic()

    with capture.Browser(url) as browser, pytest.raises(CaptureError, match="tiempo agotado"):
        capture.login(browser, "/login", "admin", ADMIN_PASSWORD, seconds=seconds, poll=0.001)

    assert time.monotonic() - start < 10
    assert fake.sends == ["admin"] * 2
    _output(capsys)


def test_login_hides_the_password_in_a_driver_error(
    driver: tuple[FakeDriver, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake, url = driver
    original = fake.answer

    def answer(method: str, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        if path.endswith("element/password/value"):
            message = f"no se puede escribir {body['text']}"
            return 400, {"error": "element not interactable", "message": message}
        return original(method, path, body)

    monkeypatch.setattr(fake, "answer", answer)
    with pytest.raises(CaptureError) as error:
        _capture(url, tmp_path)

    text = _output(capsys) + str(error.value)
    assert text.count("intento 2 de 2: POST value: element not interactable") == 3
    assert "no se puede escribir ***" in text
    assert not [name for name, value in SECRETS.items() if value in text]


def test_fake_browser_answers_the_warning_script(driver: tuple[FakeDriver, str]) -> None:
    fake, url = driver
    with capture.Browser(url) as browser:
        assert browser.run(capture.LOGIN_WARNING) is False
        fake.warning = True
        assert browser.run(capture.LOGIN_WARNING) is True


def test_lost_session_skips_the_rest_of_that_user(
    driver: tuple[FakeDriver, str], tmp_path: Path
) -> None:
    fake, url = driver
    fake.dies_on = "commercial-profitability.png"

    with pytest.raises(CaptureError, match="sesión perdida; sin probar: data-quality"):
        _capture(url, tmp_path)

    assert _files(tmp_path) == _diagnostics(FILES[0], *FILES[3:])
    assert fake.open_sessions == fake.closed_sessions == 3


def test_browser_that_does_not_open_only_skips_that_user(
    driver: tuple[FakeDriver, str], tmp_path: Path
) -> None:
    fake, url = driver
    fake.refused_sessions = (2,)

    with pytest.raises(CaptureError) as error:
        _capture(url, tmp_path)

    assert "acceso-bi_carrier_alpha: no abre el navegador" in str(error.value)
    assert str(error.value).endswith("sin probar: my-operations")
    assert _files(tmp_path) == _diagnostics(*FILES[:3], FILES[4])


def test_a_new_attempt_starts_without_leftovers(
    driver: tuple[FakeDriver, str], tmp_path: Path
) -> None:
    fake, url = driver
    _capture(url, tmp_path)
    fake.broken = {FILES[0]: {"alerts": ["Error"]}}
    with pytest.raises(CaptureError):
        _capture(url, tmp_path)
    assert not (tmp_path / "captures.json").exists()
    assert not (tmp_path / "site").exists()

    fake.broken = {}
    _capture(url, tmp_path)
    assert not (tmp_path / "diagnostics").exists()


def test_failures_end_with_an_error_code(
    driver: tuple[FakeDriver, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake, url = driver
    fake.broken = {FILES[0]: {"alerts": ["Error"]}}
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "7")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setattr(capture, "chromedriver", lambda: nullcontext(url))
    monkeypatch.setattr(capture, "WORK_DIR", tmp_path)
    monkeypatch.setattr(capture, "capture_all", partial(capture.capture_all, seconds=0.2, poll=0))
    env_file = tmp_path / "env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in ENV.items()), encoding="utf-8")

    assert capture.main([], env_file=env_file) == 1
    assert "fallos: 1\noperations-overview: " in capsys.readouterr().err
    assert (tmp_path / "diagnostics" / f"failed-{FILES[0]}").is_file()


def test_session_closes_after_an_unexpected_error(driver: tuple[FakeDriver, str]) -> None:
    fake, url = driver
    with pytest.raises(KeyboardInterrupt), capture.Browser(url):
        raise KeyboardInterrupt
    assert fake.open_sessions == fake.closed_sessions == 1


def test_driver_errors_do_not_repeat_what_was_sent(driver: tuple[FakeDriver, str]) -> None:
    _, url = driver
    with capture.Browser(url) as browser, pytest.raises(capture.DriverError) as error:
        browser._post("element/other/value", text=BI_PASSWORD)
    assert "unknown command" in str(error.value)
    assert BI_PASSWORD not in str(error.value)
    assert "Stacktrace" not in str(error.value)


def test_airflow_run_must_be_loaded_and_successful() -> None:
    ready = {"title": f"Dag Run {RUN}", "states": ["Success"], "tasks": 1, "loading": 0}
    ready["alerts"] = []
    assert capture.airflow_pending(ready, RUN) == ""
    for change in ({"title": "otra"}, {"states": ["Failed"]}, {"loading": 1}, {"tasks": 0}):
        assert capture.airflow_pending({**ready, **change}, RUN)
    with pytest.raises(CaptureError, match="404"):
        capture.airflow_pending({**ready, "alerts": ["404"]}, RUN)


@pytest.mark.parametrize("value", [None, "false", ""])
def test_browser_does_not_start_outside_github(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    else:
        monkeypatch.setenv("GITHUB_ACTIONS", value)
    monkeypatch.setattr(capture, "chromedriver", lambda: pytest.fail("no se debe arrancar"))

    assert capture.main([], env_file=tmp_path / "no-existe") == 2


def test_chromedriver_starts_and_stops(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    server = tmp_path / "server.py"
    program = tmp_path / "chromedriver"
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{server}" "$@"\n', encoding="utf-8")
    server.write_text(
        f"""import os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

Path({str(tmp_path / "pid")!r}).write_text(str(os.getpid()))

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{{"value": {{"ready": true}}}}')

    def log_message(self, *args):
        pass

HTTPServer(("127.0.0.1", int(sys.argv[1].removeprefix("--port="))), Handler).serve_forever()
""",
        encoding="utf-8",
    )
    program.chmod(0o755)
    monkeypatch.setenv("CHROMEWEBDRIVER", str(tmp_path))

    with pytest.raises(CaptureError, match="algo falla"), capture.chromedriver() as url:
        assert url.startswith("http://127.0.0.1:")
        pid = int((tmp_path / "pid").read_text())
        os.kill(pid, 0)
        raise CaptureError("algo falla")

    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_missing_chromedriver_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHROMEWEBDRIVER", raising=False)
    with pytest.raises(CaptureError, match="CHROMEWEBDRIVER"), capture.chromedriver():
        pass
