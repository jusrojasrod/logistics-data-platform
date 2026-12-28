"""Pruebas de las capturas con un ChromeDriver simulado por HTTP. No abre ningún navegador."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from scripts.rehearsal import capture
from scripts.rehearsal.capture import CaptureError, SecretVisibleError

RUN = "rehearsal_7_1"
BI_PASSWORD = "b" * 32
ADMIN_PASSWORD = "a" * 32
ENV = {
    "SUPERSET_BI_TEST_PASSWORD": BI_PASSWORD,
    "AIRFLOW_ADMIN_USER": "admin",
    "AIRFLOW_ADMIN_PASSWORD": ADMIN_PASSWORD,
}
SECRETS = {name: value for name, value in ENV.items() if name.endswith("PASSWORD")}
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
        self.open_sessions = 0
        self.closed_sessions = 0
        self.url = ""
        self.fields: dict[str, str] = {}
        self.users: list[str] = []
        self.heights: list[int] = []
        self.shots: list[str] = []
        self.reads = 0
        # Lo que cambia cada prueba.
        self.broken_page = ""
        self.changes: dict[str, Any] = {}
        self.loading_reads = 0
        self.text = "Página"
        self.reject_login = False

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
        if target.file == "data-quality.png":
            charts[-1] = {"name": "DQ Score (sin datos)", "painted": True, "empty": True}
        state = {"containers": target.charts, "loading": 0, "alerts": [], "charts": charts}
        self.reads += 1
        if self.reads <= self.loading_reads:
            state["loading"] = 2
        if target.file == self.broken_page:
            state |= self.changes
        return state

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
            text = self.text if self.page() == self.broken_page else "Página"
            return [self.url, "Título", "<html></html>", text, *self.fields.values()]
        if script == capture.PAGE_SIZE:
            return {"needed": 2100, "frame": 87}
        if "location.pathname" in script:
            return "/login" not in self.url
        return True

    def answer(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        order = f"{method} {re.sub('^/session/s1/?', '', path)}"
        self.orders.append(order)
        match order:
            case "GET /status":
                return 200, {"ready": True}
            case "POST /session":
                self.open_sessions += 1
                return 200, {"sessionId": "s1", "capabilities": {"browserVersion": "146.0.1.2"}}
            case "DELETE ":
                self.closed_sessions += 1
                self.fields = {}
            case "POST url":
                self.url, self.fields = body["url"], {}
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
                if password == expected and not self.reject_login:
                    self.users.append(user)
                    self.url, self.fields = "http://127.0.0.1/inicio/", {}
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
        zip(FILES[:4], (5, 8, 6, 1), strict=True)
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
    assert [item["empty_charts"] for item in result["images"]] == [
        [],
        [],
        ["DQ Score (sin datos)"],
        [],
        [],
    ]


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
def test_unready_dashboard_fails_and_leaves_only_a_diagnostic(
    driver: tuple[FakeDriver, str], tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    fake, url = driver
    fake.broken_page, fake.changes = "commercial-profitability.png", changes

    with pytest.raises(CaptureError, match=message):
        _capture(url, tmp_path)

    assert _files(tmp_path) == ["diagnostics/commercial-profitability.png"]
    assert fake.open_sessions == fake.closed_sessions == 1


@pytest.mark.parametrize("page", ["data-quality.png", "airflow-build-marts.png"])
def test_visible_password_is_never_captured(
    driver: tuple[FakeDriver, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    page: str,
) -> None:
    fake, url = driver
    # El estilo de la página puede mostrarla en mayúsculas.
    fake.broken_page, fake.text = page, f"usuario {ADMIN_PASSWORD.upper()}"

    with pytest.raises(SecretVisibleError, match="AIRFLOW_ADMIN_PASSWORD") as error:
        _capture(url, tmp_path)

    assert page not in fake.shots
    assert _files(tmp_path) == []
    assert ADMIN_PASSWORD not in str(error.value) + "".join(capsys.readouterr())
    assert fake.open_sessions == fake.closed_sessions


def test_failed_login_does_not_capture_the_typed_password(
    driver: tuple[FakeDriver, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake, url = driver
    fake.reject_login = True

    with pytest.raises(CaptureError, match="acceso de bi_governance") as error:
        _capture(url, tmp_path)

    assert fake.shots == []
    assert _files(tmp_path) == []
    assert BI_PASSWORD not in str(error.value) + "".join(capsys.readouterr())
    assert fake.open_sessions == fake.closed_sessions == 1


def test_a_failure_removes_the_previous_record(
    driver: tuple[FakeDriver, str], tmp_path: Path
) -> None:
    fake, url = driver
    _capture(url, tmp_path)
    fake.reject_login = True

    with pytest.raises(CaptureError):
        _capture(url, tmp_path)

    assert not (tmp_path / "captures.json").exists()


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
