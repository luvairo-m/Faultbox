import json
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, closing, contextmanager
from http.client import HTTPConnection, HTTPMessage
from pathlib import Path
from socket import SHUT_WR, create_connection, socket
from threading import Event, Thread, current_thread
from urllib.parse import urlsplit

import pytest

from faultbox.commands.reset import reset_state
from faultbox.commands.verify import verify_count
from faultbox.engine import AssignedResponse, RequestContext, ScenarioEngine
from faultbox.scenario import load_scenario
from faultbox.server import HOST, create_server
from faultbox.server import handler as http_handler
from faultbox.server import listener as http_listener
from faultbox.server import request_body


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
DELAY_SCENARIO = EXAMPLES / "delay.toml"
RETRY_SCENARIO = EXAMPLES / "retry.toml"


def _running_server(scenario_path: Path, *, verbose: bool = False) -> AbstractContextManager[int]:
    return _serve_engine(ScenarioEngine(load_scenario(scenario_path)), verbose=verbose)


@contextmanager
def _serve_engine(engine: ScenarioEngine, *, verbose: bool = False) -> Iterator[int]:
    with create_server(0, engine, verbose=verbose) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


def _request(
    port: int,
    method: str,
    target: str,
    *,
    headers: Mapping[str, str | bytes] | None = None,
    body: bytes | None = None,
) -> tuple[int, HTTPMessage, bytes]:
    with closing(HTTPConnection(HOST, port, timeout=2)) as connection:
        connection.request(method, target, body=body, headers=headers or {})

        with connection.getresponse() as response:
            return response.status, response.headers, response.read()


def _raw_request(port: int, request: bytes, *, end_body: bool = False) -> bytes:
    with create_connection((HOST, port), timeout=2) as connection:
        connection.sendall(request)
        if end_body:
            connection.shutdown(SHUT_WR)

        with connection.makefile("rb") as stream:
            return stream.read()


def _run_demo_client(port: int, mode: str, test_case: str) -> subprocess.CompletedProcess[str]:
    script = EXAMPLES / "demo_client.py"

    return subprocess.run(
        [sys.executable, str(script), mode, "--port", str(port), "--test-case", test_case],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_demo_client_retries_until_success() -> None:
    with _running_server(RETRY_SCENARIO) as port:
        result = _run_demo_client(port, "retry", "retry-a")
        assert result.returncode == 0, result.stderr

        address = urlsplit(f"http://{HOST}:{port}")
        assert verify_count(address, "payments", 3, "retry-a") == 0

    first, second, third = result.stdout.splitlines()
    assert first == "1/3 POST /payments: HTTP 500 Temporary failure"
    assert second == "2/3 POST /payments: HTTP 500 Temporary failure"
    response_prefix = "3/3 POST /payments: HTTP 200 "
    assert third.startswith(response_prefix)
    assert json.loads(third.removeprefix(response_prefix)) == {
        "payment_id": "payment-001",
        "status": "accepted",
    }


@pytest.mark.parametrize(
    ("status", "attempts"),
    [(500, 3), (400, 1), (200, 1)],
    ids=["retries-exhausted", "unexpected-error", "early-success"],
)
def test_demo_client_rejects_unexpected_status(tmp_path: Path, status: int, attempts: int) -> None:
    scenario = tmp_path / "scenario.toml"
    scenario.write_text(
        f"""\
[[routes]]
id = "payments"
method = "POST"
path = "/payments"

[[routes.steps]]
status = {status}
""",
        encoding="utf-8",
    )

    with _running_server(scenario) as port:
        result = _run_demo_client(port, "retry", "retry-error")
        assert result.returncode == 1

        address = urlsplit(f"http://{HOST}:{port}")
        assert verify_count(address, "payments", attempts, "retry-error") == 0


def test_health_stays_ready_after_scenario_error(readme_scenario_path: Path) -> None:
    with _running_server(readme_scenario_path) as port:
        address = urlsplit(f"http://{HOST}:{port}")
        assert _request(port, "POST", "/payments")[0] == 500

        status, _, body = _request(port, "GET", "/__faultbox/health")
        assert (status, json.loads(body)) == (200, {"status": "ok"})

        status, headers, _ = _request(port, "POST", "/__faultbox/health")
        assert (status, headers["Allow"]) == (405, "GET")
        assert verify_count(address, "payments", 1, None) == 0
        assert _request(port, "POST", "/payments")[0] == 500


@pytest.mark.parametrize(
    ("request_headers", "expected_status", "message"),
    [
        ({"Expect": "100-continue", "Content-Length": "1"}, 417, "Expect is not supported"),
        ({"Content-Length": "invalid"}, 400, "Invalid Content-Length"),
        ({"Content-Length": "1048577"}, 413, "Request body exceeds 1048576 bytes"),
        ({"Transfer-Encoding": "chunked"}, 501, "Transfer-Encoding is not supported"),
    ],
    ids=["expect", "invalid-length", "oversized-body", "transfer-encoding"],
)
def test_health_rejects_invalid_body_headers(
    readme_scenario_path: Path, request_headers: dict[str, str], expected_status: int, message: str
) -> None:
    with _running_server(readme_scenario_path) as port:
        status, headers, body = _request(port, "GET", "/__faultbox/health", headers=request_headers)

    assert status == expected_status
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"error": message}


def test_demo_client_times_out_after_one_request() -> None:
    with _running_server(DELAY_SCENARIO) as port:
        result = _run_demo_client(port, "timeout", "timeout-a")
        assert result.returncode == 1
        assert result.stderr.strip() == "1/1 GET /slow: timed out after 1 s"

        address = urlsplit(f"http://{HOST}:{port}")
        assert verify_count(address, "slow", 1, "timeout-a") == 0


@pytest.fixture
def request_scenario_path(tmp_path: Path) -> Path:
    scenario_path = tmp_path / "scenario.toml"
    routes = []
    for method in ("GET", "POST"):
        routes.append(
            f'''\
[[routes]]
id = "{method.lower()}-body"
method = "{method}"
path = "/body"

[[routes.steps]]
status = 201
body = "first"

[[routes.steps]]
status = 202
body = "next"
'''
        )

    scenario_path.write_text("\n".join(routes), encoding="utf-8")
    return scenario_path


@pytest.mark.parametrize(
    ("target", "headers", "route_id", "expected_status", "expected_body"),
    [
        (
            "/users?role=guest&%72ole=%61dmin",
            {"x-cLiEnT": "backend"},
            "users-admin",
            200,
            b'{"role":"admin","permissions":["read","write"]}',
        ),
        ("/users?role=guest", {}, "users-guest", 200, b'{"role":"guest","permissions":["read"]}'),
        ("/users?role=admin", {}, "users-fallback", 400, b"Unsupported role or missing X-Client header"),
        (
            "/users", {"X-Client": "backend"}, "users-fallback", 400,
            b"Unsupported role or missing X-Client header",
        ),
    ],
    ids=["admin", "guest", "fallback-missing-header", "fallback-missing-query"],
)
def test_users_match_readme_routes(
    readme_scenario_path: Path,
    target: str,
    headers: dict[str, str],
    route_id: str,
    expected_status: int,
    expected_body: bytes,
) -> None:
    with _running_server(readme_scenario_path) as port:
        status, response_headers, body = _request(
            port, "GET", target, headers={**headers, "X-Test-Case-ID": "matching"}
        )
        address = urlsplit(f"http://{HOST}:{port}")
        for candidate in ("users-admin", "users-guest", "users-fallback"):
            assert verify_count(address, candidate, int(candidate == route_id), "matching") == 0

    assert (status, body) == (expected_status, expected_body)

    if expected_status == 200:
        assert response_headers["Content-Type"] == "application/json"


def test_payments_sequences_are_isolated_and_serve_body_file(readme_scenario_path: Path) -> None:
    payment_file = readme_scenario_path.parent / "responses" / "payment.json"
    payment_body = payment_file.read_bytes()

    with _running_server(readme_scenario_path) as port:
        for method, target in [
            ("GET", "/payments"),
            ("POST", "/payments/"),
        ]:
            status, _, _ = _request(port, method, target, headers={"X-Test-Case-ID": "retry-a"})
            assert status == 404

        for expected_status, expected_body in [
            (500, b"Temporary failure"),
            (500, b"Temporary failure"),
            (200, payment_body),
        ]:
            for test_case in ("retry-a", "retry-b"):
                status, headers, body = _request(
                    port,
                    "POST",
                    "/payments?ignored=1",
                    headers={"x-test-case-id": test_case},
                    body=b"arbitrary request body",
                )

                assert (status, body) == (expected_status, expected_body)
                if expected_status == 200:
                    assert headers["Content-Type"] == "application/json; charset=utf-8"


def test_request_log_shows_selected_route_without_request_data(
    readme_scenario_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="faultbox.server.request_log")

    with _running_server(readme_scenario_path) as port:
        status, _, _ = _request(
            port,
            "GET",
            "/users?role=admin&token=query-marker",
            headers={
                "X-Client": "backend",
                "X-Test-Case-ID": "  case-a  ",
                "Authorization": "Bearer header-marker",
            },
            body=b"body-marker",
        )
        missing, _, _ = _request(port, "GET", "/missing?token=query-marker")
        invalid = _raw_request(port, b"GET /users?token=query-marker HTTP/2.0\r\n\r\n")

    assert (status, missing) == (200, 404)
    assert b"505" in invalid
    details = (
        "method=GET path='/users' route_id='users-admin' test_case_id='case-a' "
        "step=1 assignment=1 status=200 delay_ms=0"
    )
    expected_messages = [
        f"scenario assigned {details}",
        f"scenario written {details}",
        "scenario written method=GET path='/missing' status=404",
        "http written status=505",
    ]
    assert sorted(caplog.messages) == sorted(expected_messages)


@pytest.mark.parametrize(
    ("method", "request_body", "logged_body"),
    [
        ("GET", '{\n  "message": "Привет"\n}'.encode("utf-8"), repr('{\n  "message": "Привет"\n}')),
        ("POST", b"\xff\x00\x1b", "b'\\xff\\x00\\x1b'"),
        ("POST", b"x" * 4096, repr("x" * 4096)),
        ("POST", b"x" * 1048576, repr("x" * 4096) + " [truncated]"),
        ("POST", b"x" * 4095 + "é".encode("utf-8"), repr(b"x" * 4095 + b"\xc3") + " [truncated]"),
    ],
    ids=["utf8-json", "binary", "preview-limit", "body-limit", "split-utf8"],
)
def test_verbose_logs_body_without_affecting_scenario_response(
    request_scenario_path: Path, caplog: pytest.LogCaptureFixture,
    method: str, request_body: bytes, logged_body: str,
) -> None:
    caplog.set_level("INFO", logger="faultbox.server.request_log")

    with _running_server(request_scenario_path, verbose=True) as port:
        status, _, body = _request(port, method, "/body", body=request_body)

    assert (status, body) == (201, b"first")
    details = [message for message in caplog.messages if message.startswith("request verbose ")]
    assert len(details) == 1
    assert details[0].endswith(f" body={logged_body}")


def test_verbose_logs_query_and_masks_sensitive_headers(
    readme_scenario_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="faultbox.server.request_log")
    sensitive = ["aUtHoRiZaTiOn", "Proxy-Authorization", "Cookie", "Set-Cookie", "X-API-Key"]
    headers = {name: "header-marker" for name in sensitive}
    headers["X-Client"] = "backend"
    target = "/users?role=guest&role=%61dmin&blank="

    with _running_server(readme_scenario_path) as port:
        quiet_status, quiet_headers, quiet_body = _request(port, "GET", target, headers=headers)

    assert all(not message.startswith("request verbose ") for message in caplog.messages)
    caplog.clear()

    with _running_server(readme_scenario_path, verbose=True) as port:
        status, response_headers, body = _request(port, "GET", target, headers=headers)

    assert (status, body) == (200, b'{"role":"admin","permissions":["read","write"]}')
    assert (status, response_headers["Content-Type"], body) == (
        quiet_status, quiet_headers["Content-Type"], quiet_body
    )
    details = [message for message in caplog.messages if message.startswith("request verbose ")]
    assert len(details) == 1
    assert "method=GET path='/users'" in details[0]
    assert "query={'role': ['guest', 'admin'], 'blank': ['']} body=''" in details[0]
    assert "('X-Client', 'backend')" in details[0]
    assert "header-marker" not in caplog.text
    for name in sensitive:
        assert f"({name!r}, '[redacted]')" in details[0]


def test_verbose_limits_body_logged_for_control_request(
    request_scenario_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="faultbox.server.request_log")
    prefix = b" " * 4096

    with _running_server(request_scenario_path, verbose=True) as port:
        status, _, _ = _request(
            port, "POST", "/__faultbox/reset",
            headers={"Content-Type": "application/json"}, body=prefix + b"{}",
        )

    assert status == 204
    details = [message for message in caplog.messages if message.startswith("request verbose ")]
    assert len(details) == 1
    assert details[0].endswith(f" body={prefix.decode()!r} [truncated]")


@pytest.mark.parametrize(
    ("method", "target", "content_type", "payload", "status", "error"),
    [
        ("GET", "/__faultbox/reset", "application/json", b"{}", 405, "Use POST to reset state"),
        ("POST", "/__faultbox/unknown", "application/json", b"{}", 404, "Unknown control endpoint"),
        ("POST", "/__faultbox/reset", "text/plain", b"{}", 415, "Expected application/json"),
        ("POST", "/__faultbox/reset", "application/json", b"{", 400, "Invalid reset payload"),
        (
            "POST", "/__faultbox/verify", "application/json",
            b'{"route_id":"post-body","test_case_id":null}',
            400, "Invalid verify payload",
        ),
    ],
    ids=["get", "unknown-path", "wrong-media-type", "malformed-json", "null-verify-group"],
)
def test_rejected_control_request_leaves_scenario_state(
    request_scenario_path: Path,
    method: str,
    target: str,
    content_type: str,
    payload: bytes,
    status: int,
    error: str,
) -> None:
    with _running_server(request_scenario_path) as port:
        assert _request(port, "POST", "/body")[0] == 201
        actual_status, headers, body = _request(
            port, method, target, headers={"Content-Type": content_type}, body=payload
        )
        next_status, _, next_body = _request(port, "POST", "/body")

    assert actual_status == status
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"error": error}
    if method == "GET":
        assert headers["Allow"] == "POST"

    assert (next_status, next_body) == (202, b"next")


def test_other_requests_finish_while_first_step_is_delayed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting = Event()
    release = Event()
    intervals: list[float | None] = []

    class ControlledWait(Event):
        def wait(self, timeout: float | None = None) -> bool:
            intervals.append(timeout)
            waiting.set()
            assert release.wait(timeout=5)
            return False

    monkeypatch.setattr(http_listener, "Event", ControlledWait)
    monkeypatch.setattr(http_listener, "TIMEOUT_MAX", 2)

    with _running_server(DELAY_SCENARIO) as port:
        with closing(HTTPConnection(HOST, port, timeout=2)) as first:
            first.request("GET", "/slow")

            try:
                assert waiting.wait(timeout=2)
                status, _, body = _request(port, "GET", "/slow")
                assert (status, body) == (200, b"Next response")
                status, _, body = _request(port, "GET", "/fast")
                assert (status, body) == (200, b"Ready")
            finally:
                release.set()

            with first.getresponse() as response:
                assert (response.status, response.read()) == (200, b"Delayed response")

    assert intervals == [2.0, 1.0]


def test_filtered_reset_during_delayed_request(monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = Event()
    release = Event()
    delayed_workers: list[Thread] = []

    class ControlledWait(Event):
        def wait(self, timeout: float | None = None) -> bool:
            # Удерживаем только старый ответ, пока остальные запросы проходят.
            if not waiting.is_set():
                delayed_workers.append(current_thread())
                waiting.set()
                assert release.wait(timeout=5)

            return False

    monkeypatch.setattr(http_listener, "Event", ControlledWait)
    group_a = {"X-Test-Case-ID": "a"}
    group_b = {"X-Test-Case-ID": "b"}

    with _running_server(DELAY_SCENARIO) as port:
        address = urlsplit(f"http://{HOST}:{port}")
        with closing(HTTPConnection(HOST, port, timeout=2)) as old_request:
            old_request.request("GET", "/slow", headers=group_a)

            try:
                assert waiting.wait(timeout=2)
                status, _, body = _request(port, "GET", "/slow", headers=group_b)
                assert (status, body) == (200, b"Delayed response")
                assert verify_count(address, "slow", 2, None) == 0

                assert reset_state(address, "a") == 0
                assert verify_count(address, "slow", 0, "a") == 0
                assert verify_count(address, "slow", 1, "b") == 0

                status, _, body = _request(port, "GET", "/slow", headers=group_a)
                assert (status, body) == (200, b"Delayed response")
            finally:
                release.set()

            with old_request.getresponse() as response:
                assert (response.status, response.read()) == (200, b"Delayed response")

        # Чтение ответа само по себе не означает, что поток уже завершился.
        (old_worker,) = delayed_workers
        old_worker.join(timeout=2)
        assert not old_worker.is_alive()
        assert verify_count(address, "slow", 1, "a") == 0
        assert verify_count(address, "slow", 2, None) == 0


def test_reset_preserves_in_flight_response_and_loaded_body(
    readme_scenario_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="faultbox")
    payment_file = readme_scenario_path.parent / "responses" / "payment.json"
    original_body = payment_file.read_bytes()
    engine = ScenarioEngine(load_scenario(readme_scenario_path))
    request = RequestContext("POST", "/payments")
    send_response = http_handler._ScenarioHandler._send_scenario_response
    restarted: AssignedResponse | None = None

    def reset_before_send(handler: http_handler._ScenarioHandler, response: AssignedResponse) -> None:
        nonlocal restarted
        payment_file.write_bytes(b'{"status":"changed"}')
        status, headers, body = _request(
            handler.server.server_port,
            "POST",
            "/__faultbox/reset",
            headers={"Content-Type": "application/json"},
            body=b"{}",
        )
        assert (status, body) == (204, b"")
        assert "Content-Length" not in headers

        restarted = engine.next_response(request)
        send_response(handler, response)

    monkeypatch.setattr(http_handler._ScenarioHandler, "_send_scenario_response", reset_before_send)
    for _ in range(2):
        engine.next_response(request)

    with _serve_engine(engine) as port:
        status, _, body = _request(port, "POST", "/payments")

    assert (status, body) == (200, original_body)
    assert restarted is not None
    assert restarted.assignment_number == 1

    continued = engine.next_response(request)
    file_response = engine.next_response(request)

    assert continued is not None
    assert continued.assignment_number == 2
    assert file_response is not None
    assert file_response.body.encode("utf-8") == original_body

    admin_event = "admin written method=POST path='/__faultbox/reset' status=204"
    assert admin_event in caplog.messages
    assigned, reset, written = [message for message in caplog.messages if message != admin_event]
    assert assigned.startswith("scenario assigned ")
    assert reset == "reset scope=all test_case_id=None"
    assert written == assigned.replace("scenario assigned ", "scenario written ", 1)


def test_timed_out_client_does_not_undo_assignment(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="faultbox.server.request_log")
    wait_started = Event()
    client_closed = Event()
    write_started = Event()
    assignment_numbers: list[int] = []

    class ControlledWait(Event):
        def wait(self, timeout: float | None = None) -> bool:
            wait_started.set()
            assert client_closed.wait(timeout=5)
            return False

    send_response = http_handler._ScenarioHandler._send_scenario_response

    first_assignment = (
        "method=GET path='/slow' route_id='slow' test_case_id=None "
        "step=1 assignment=1 status=200 delay_ms=3000"
    )

    def send_with_disconnect(
        handler: http_handler._ScenarioHandler, response: AssignedResponse
    ) -> None:
        assignment_numbers.append(response.assignment_number)
        # TCP не всегда сообщает о разрыве при первой записи.
        if len(assignment_numbers) == 1:
            write_started.set()
            raise BrokenPipeError("client disconnected")

        send_response(handler, response)

    def read_count(port: int) -> int:
        status, _, body = _request(
            port,
            "POST",
            "/__faultbox/verify",
            headers={"Content-Type": "application/json"},
            body=b'{"route_id":"slow"}',
        )
        assert status == 200
        return json.loads(body)["count"]

    monkeypatch.setattr(http_listener, "Event", ControlledWait)
    monkeypatch.setattr(http_handler._ScenarioHandler, "_send_scenario_response", send_with_disconnect)

    with _running_server(DELAY_SCENARIO) as port:
        try:
            with create_connection((HOST, port), timeout=2) as client:
                client.sendall(b"GET /slow HTTP/1.0\r\n\r\n")
                assert wait_started.wait(timeout=2)
                assert caplog.messages == [f"scenario assigned {first_assignment}"]
                assert read_count(port) == 1
                client.settimeout(0.1)

                with pytest.raises(TimeoutError):
                    client.recv(1)
        finally:
            client_closed.set()

        assert write_started.wait(timeout=2)
        assert read_count(port) == 1
        status, _, body = _request(port, "GET", "/slow")

    assert (status, body) == (200, b"Next response")
    assert assignment_numbers == [1, 2]
    first_request_events = [
        message for message in caplog.messages if message.endswith(first_assignment)
    ]
    assert first_request_events == [
        f"scenario assigned {first_assignment}",
        f"scenario client_disconnected {first_assignment}",
    ]
    assert "Traceback" not in capsys.readouterr().err


def test_server_close_interrupts_delay_and_joins_active_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wait_started = Event()
    idle_connected = Event()
    workers: list[Thread] = []
    delay_results: list[bool] = []

    class ObservedWait(Event):
        def wait(self, timeout: float | None = None) -> bool:
            wait_started.set()
            interrupted = super().wait(timeout)
            delay_results.append(interrupted)
            return interrupted

    setup = http_handler._ScenarioHandler.setup

    def record_worker(handler: http_handler._ScenarioHandler) -> None:
        setup(handler)
        workers.append(current_thread())
        if len(workers) == 2:
            idle_connected.set()

    monkeypatch.setattr(http_listener, "Event", ObservedWait)
    monkeypatch.setattr(http_handler._ScenarioHandler, "setup", record_worker)

    with socket() as client, socket() as idle:
        with _running_server(DELAY_SCENARIO) as port:
            client.connect((HOST, port))
            client.sendall(b"GET /slow HTTP/1.0\r\n\r\n")
            assert wait_started.wait(timeout=2)

            idle.connect((HOST, port))
            assert idle_connected.wait(timeout=2)

        assert delay_results == [True]
        assert all(not worker.is_alive() for worker in workers)
        client.settimeout(2)
        idle.settimeout(2)
        assert client.recv(1) == b""
        assert idle.recv(1) == b""


def test_exact_path_and_blank_query_with_utf8_response(tmp_path: Path) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(
        """\
[[routes]]
id = "exact-path"
method = "GET"
path = "//items/a%2Fb"
match = { query = { filter = "" } }

[[routes.steps]]
status = 201
body = "Готово"
headers = { "X-Result" = "Готово" }

[[routes.steps]]
status = 200
""",
        encoding="utf-8",
    )

    expected_body = "Готово".encode("utf-8")
    with _running_server(scenario_path) as port:
        for target in ("//items/a%2Fb", "/items/a%2Fb?filter=", "//items/a/b?filter="):
            status, _, _ = _request(port, "GET", target)
            assert status == 404

        status, headers, body = _request(port, "GET", "//items/a%2Fb?filter=")

    assert (status, body) == (201, expected_body)
    assert headers["Content-Length"] == str(len(expected_body))
    assert headers["X-Result"].encode("latin-1") == expected_body


@pytest.mark.parametrize("header_value", ["café".encode("utf-8"), b"caf\xe9"])
def test_matches_non_ascii_header(tmp_path: Path, header_value: bytes) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(
        """\
[[routes]]
id = "items"
method = "GET"
path = "/items"
match = { headers = { "X-Label" = "café" } }

[[routes.steps]]
status = 200
""",
        encoding="utf-8",
    )

    with _running_server(scenario_path) as port:
        status, _, _ = _request(port, "GET", "/items", headers={"x-lAbEl": header_value})

    assert status == 200


def test_invalid_targets_do_not_consume_root_response(tmp_path: Path) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(
        """\
[[routes]]
id = "root"
method = "GET"
path = "/"

[[routes.steps]]
status = 201

[[routes.steps]]
status = 200
""",
        encoding="utf-8",
    )

    with _running_server(scenario_path) as port:
        for target in ("http://", "http://localhost/#fragment", "*"):
            status, _, _ = _request(port, "GET", target)
            assert status == 400

        status, _, _ = _request(port, "GET", f"http://{HOST}:{port}")
        assert status == 201

        status, _, _ = _request(port, "GET", "/")
        assert status == 200


@pytest.mark.parametrize(
    ("status_code", "length_headers"),
    [(200, [b"content-length: 0"]), (204, []), (205, [b"content-length: 0"]), (304, [])],
)
def test_sends_empty_responses_without_incorrect_length(
    tmp_path: Path, status_code: int, length_headers: list[bytes]
) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(
        f"""\
[[routes]]
id = "empty"
method = "GET"
path = "/empty"

[[routes.steps]]
status = {status_code}
""",
        encoding="utf-8",
    )

    with _running_server(scenario_path) as port:
        with create_connection((HOST, port), timeout=2) as connection:
            connection.sendall(b"GET /empty HTTP/1.1\r\nHost: localhost\r\n\r\n")
            with connection.makefile("rb") as stream:
                response = stream.read()

    headers, separator, body = response.partition(b"\r\n\r\n")
    assert int(headers.split()[1]) == status_code
    assert separator and body == b""
    assert [
        line for line in headers.lower().splitlines() if line.startswith(b"content-length:")
    ] == length_headers
    assert b"connection: close" in headers.lower().splitlines()
    assert not any(line.startswith(b"transfer-encoding:") for line in headers.lower().splitlines())


def test_serves_loaded_file_bytes_and_custom_headers(tmp_path: Path) -> None:
    response_body = '{"message": "Ошибка 🌍",\ninvalid JSON'.encode("utf-8")
    response_path = tmp_path / "response.txt"
    response_path.write_bytes(response_body)

    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(
        """\
[[routes]]
id = "raw"
method = "GET"
path = "/raw"

[[routes.steps]]
status = 200
body_file = "response.txt"
headers = { "Content-Type" = "application/json", "dAtE" = "Thu, 01 Jan 1970 00:00:00 GMT" }
""",
        encoding="utf-8",
    )

    with _running_server(scenario_path) as port:
        response_path.unlink()
        status, headers, body = _request(port, "GET", "/raw")

    assert (status, body) == (200, response_body)
    assert headers.get_all("Content-Length") == [str(len(body))]
    assert headers.get_all("Date") == ["Thu, 01 Jan 1970 00:00:00 GMT"]
    assert headers.get_all("Content-Type") == ["application/json"]
    assert headers.get_all("Connection") == ["close"]
    assert headers.get_all("Transfer-Encoding") is None


@pytest.mark.parametrize(
    ("request_headers", "expected_status", "message"),
    [
        (b"Content-Length: -1\r\n", 400, b"Invalid Content-Length"),
        (b"Content-Length: +1\r\n", 400, b"Invalid Content-Length"),
        (b"Content-Length: \r\n", 400, b"Invalid Content-Length"),
        (b"Content-Length: 1, 1\r\n", 400, b"Invalid Content-Length"),
        (b"Content-Length: \xb2\r\n", 400, b"Invalid Content-Length"),
        (b"Content-Length: 1\r\ncOnTeNt-LeNgTh: 1\r\n", 400, b"Multiple Content-Length"),
        (b"Transfer-Encoding: chunked\r\n", 501, b"Transfer-Encoding is not supported"),
        (
            b"transfer-encoding: chunked\r\nContent-Length: 1\r\n",
            400,
            b"Transfer-Encoding and Content-Length cannot be combined",
        ),
        (b"Content-Length: 1048577\r\n", 413, b"Request body exceeds 1048576 bytes"),
        pytest.param(
            b"Content-Length: " + b"9" * 5000 + b"\r\n",
            413,
            b"Request body exceeds 1048576 bytes",
            id="oversized-number",
        ),
        (b"Expect: 100-continue\r\nContent-Length: 1\r\n", 417, b"Expect is not supported"),
    ],
)
def test_rejects_unsupported_body_framing_before_reading_or_assigning(
    request_scenario_path: Path, request_headers: bytes, expected_status: int, message: bytes
) -> None:
    request = b"POST /body HTTP/1.1\r\nHost: localhost\r\n" + request_headers + b"\r\n"
    with _running_server(request_scenario_path) as port:
        response = _raw_request(port, request)
        status, _, body = _request(port, "POST", "/body")

    headers, separator, error_body = response.partition(b"\r\n\r\n")
    assert int(headers.split()[1]) == expected_status
    assert b"connection: close" in headers.lower().splitlines()
    assert separator == b"\r\n\r\n" and message in error_body
    assert (status, body) == (201, b"first")


@pytest.mark.parametrize("failure", ["timeout", "early-eof", "deadline"])
def test_incomplete_body_does_not_consume_a_step(
    request_scenario_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    caplog.set_level("INFO", logger="faultbox.server.request_log")
    monkeypatch.setattr(http_handler._ScenarioHandler, "timeout", 0.1)

    if failure == "deadline":
        # Общий тайм-аут действует, даже если данные продолжают поступать.
        read_times = iter([0.0, 0.0, 1.0])
        monkeypatch.setattr(request_body, "monotonic", lambda: next(read_times, 1.0))

    request = b"POST /body HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4097\r\n\r\n"
    request += b"x" * 4096
    end_body = failure == "early-eof"
    with _running_server(request_scenario_path, verbose=True) as port:
        response = _raw_request(port, request, end_body=end_body)
        status, _, body = _request(port, "POST", "/body")

    assert int(response.split()[1]) == (400 if end_body else 408)
    message = b"Incomplete request body" if end_body else b"Timed out reading request body"
    assert message in response
    assert (status, body) == (201, b"first")
    assert sum(line.endswith(" body=<unavailable>") for line in caplog.messages) == 1


@pytest.mark.parametrize("method", ["PUT", "HEAD"])
def test_unsupported_methods_return_501(request_scenario_path: Path, method: str) -> None:
    with _running_server(request_scenario_path) as port:
        status, headers, _ = _request(port, method, "/body")
        next_status, _, next_body = _request(port, "POST", "/body")

    assert status == 501
    assert headers["Connection"] == "close"
    assert (next_status, next_body) == (201, b"first")


def test_missing_length_means_empty_body(request_scenario_path: Path) -> None:
    request = b"POST /body HTTP/1.1\r\nHost: localhost\r\n\r\n"
    with _running_server(request_scenario_path) as port:
        response = _raw_request(port, request)

    headers, _, body = response.partition(b"\r\n\r\n")
    assert int(headers.split()[1]) == 201
    assert body == b"first"


def test_headerless_get_still_serves_response(request_scenario_path: Path) -> None:
    with _running_server(request_scenario_path) as port:
        response = _raw_request(port, b"GET /body\r\n\r\n")

    assert response == b"first"


def test_content_length_accepts_leading_zeros(request_scenario_path: Path) -> None:
    request = b"POST /body HTTP/1.1\r\nHost: localhost\r\nContent-Length: "
    request += b"0" * 5000 + b"1\r\n\r\nx"
    with _running_server(request_scenario_path) as port:
        response = _raw_request(port, request)

    headers, _, body = response.partition(b"\r\n\r\n")
    assert int(headers.split()[1]) == 201
    assert body == b"first"


def test_closes_after_one_request_even_with_keep_alive(request_scenario_path: Path) -> None:
    first_request = (
        b"POST /body HTTP/1.1\r\nHost: localhost\r\n"
        b"Content-Length: 4\r\nConnection: keep-alive\r\n\r\ndata"
    )
    second_request = b"POST /body HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n"
    with _running_server(request_scenario_path) as port:
        response = _raw_request(port, first_request + second_request)
        next_status, _, next_body = _request(port, "POST", "/body")

    headers, _, body = response.partition(b"\r\n\r\n")
    assert int(headers.split()[1]) == 201
    assert b"connection: close" in headers.lower().splitlines()
    assert body == b"first"
    assert (next_status, next_body) == (202, b"next")
