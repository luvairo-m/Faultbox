import os
import signal
import socket
import subprocess
import sysconfig
from collections.abc import Iterator
from pathlib import Path
from threading import Thread

import pytest

from faultbox.commands.run import run_scenario
from faultbox.engine import RequestContext, ScenarioEngine
from faultbox.scenario import load_scenario
from faultbox.server import HOST, create_server
from faultbox.server.listener import _LocalHTTPServer


RUN_SCENARIO = """\
[[routes]]
id = "payments"
method = "GET"
path = "/payments"

[[routes.steps]]
status = 200
"""
LONG_TEST_CASE_ID = "retry-" + "a" * 4096


def _run_faultbox(*arguments: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    executable_name = "faultbox.exe" if os.name == "nt" else "faultbox"
    executable = Path(sysconfig.get_path("scripts")) / executable_name

    return subprocess.run(
        [str(executable), *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize("arguments", [(), ("--help",)], ids=["no-arguments", "help-option"])
def test_installed_faultbox_shows_help(arguments: tuple[str, ...]) -> None:
    result = _run_faultbox(*arguments)

    assert result.returncode == 0
    assert "faultbox" in result.stdout
    assert "--help" in result.stdout
    assert "check" in result.stdout
    assert "run" in result.stdout
    assert "reset" in result.stdout
    assert result.stderr == ""


def test_check_accepts_readme_example(tmp_path: Path, readme_scenario_path: Path) -> None:
    working_directory = tmp_path / "working-directory"
    working_directory.mkdir()

    result = _run_faultbox("check", str(readme_scenario_path), cwd=working_directory)

    assert result.returncode == 0
    assert result.stdout.strip() == f"Scenario is valid: {readme_scenario_path}"
    assert result.stderr == ""


def test_check_rejects_invalid_scenario(tmp_path: Path) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text("routes = []\n", encoding="utf-8")

    result = _run_faultbox("check", str(scenario_path))

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip() == f"faultbox: {scenario_path}: routes: expected a non-empty array"


def test_check_requires_scenario_argument() -> None:
    result = _run_faultbox("check")

    assert result.returncode == 2
    assert result.stdout == ""
    assert "required" in result.stderr
    assert "scenario" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.fixture
def occupied_port() -> Iterator[int]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        yield listener.getsockname()[1]


def test_run_shows_help() -> None:
    result = _run_faultbox("run", "--help")

    assert result.returncode == 0
    assert "scenario" in result.stdout
    assert "--port" in result.stdout
    assert "8080" in result.stdout
    assert result.stderr == ""


def test_run_rejects_out_of_range_port() -> None:
    result = _run_faultbox("run", "scenario.toml", "--port", "65536")

    assert result.returncode == 2
    assert "argument --port: must be between 1 and 65535" in result.stderr


def test_run_validates_before_binding(tmp_path: Path, occupied_port: int) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(RUN_SCENARIO + 'body_file = "missing.json"\n', encoding="utf-8")

    result = _run_faultbox("run", str(scenario_path), "--port", str(occupied_port))

    assert result.returncode == 1
    assert result.stdout == ""
    assert "body_file: cannot read 'missing.json'" in result.stderr
    assert "Traceback" not in result.stderr


def test_run_reports_occupied_port(tmp_path: Path, occupied_port: int) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(RUN_SCENARIO, encoding="utf-8")

    result = _run_faultbox("run", str(scenario_path), "--port", str(occupied_port))

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip() == (
        f"faultbox: cannot listen on 127.0.0.1:{occupied_port}: port is already in use"
    )


@pytest.mark.parametrize(
    "test_case",
    [None, LONG_TEST_CASE_ID, ""],
    ids=["all", "one-group", "common-group"],
)
def test_installed_reset_clears_remote_state(
    readme_scenario_path: Path, test_case: str | None
) -> None:
    engine = ScenarioEngine(load_scenario(readme_scenario_path))
    requests = {
        group: RequestContext("POST", "/payments", {"X-Test-Case-ID": group})
        for group in ("", LONG_TEST_CASE_ID, "retry-b")
    }
    for request in requests.values():
        engine.next_response(request)
        engine.next_response(request)

    arguments = () if test_case is None else (f"--test-case={test_case}",)
    with create_server(0, engine) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            result = _run_faultbox("reset", "--server", f"http://{HOST}:{server.server_port}", *arguments)
        finally:
            server.shutdown()
            worker.join()

    assert result.returncode == 0
    assert result.stdout.strip() == "Scenario state reset."
    assert result.stderr == ""

    for group, request in requests.items():
        response = engine.next_response(request)
        assert response is not None
        expected = (500, 1, 1) if test_case in (None, group) else (200, 2, 3)
        assert (response.status, response.step_number, response.assignment_number) == expected


def test_reset_times_out_when_server_does_not_respond(occupied_port: int) -> None:
    server = f"http://{HOST}:{occupied_port}"
    result = _run_faultbox("reset", "--server", server)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip() == f"faultbox: reset request to {server} failed: timed out"


@pytest.mark.parametrize(
    "server",
    ["localhost:8080", "http://localhost:65536"],
)
def test_reset_rejects_invalid_server_address(server: str) -> None:
    result = _run_faultbox("reset", "--server", server)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "argument --server: expected an HTTP server URL" in result.stderr


def test_run_closes_listener_and_restores_signal_handler_on_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(RUN_SCENARIO, encoding="utf-8")
    listeners: list[socket.socket] = []
    previous_sigint = signal.getsignal(signal.SIGINT)
    service_actions = _LocalHTTPServer.service_actions

    def interrupt_during_poll(server: _LocalHTTPServer) -> None:
        signal.raise_signal(signal.SIGINT)
        listeners.append(server.socket)
        service_actions(server)
        pytest.fail("server ignored SIGINT")

    monkeypatch.setattr(_LocalHTTPServer, "service_actions", interrupt_during_poll)

    assert run_scenario(scenario_path, port=0) == 0
    assert signal.getsignal(signal.SIGINT) == previous_sigint
    (listener,) = listeners
    assert listener.fileno() == -1
    assert capsys.readouterr().out.startswith("Listening on http://127.0.0.1:")
