import json
import os
import signal
import socket
import subprocess
import sys
import sysconfig
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from time import monotonic, sleep
from typing import TextIO

import pytest

from faultbox.commands.init import init_scenario
from faultbox.commands.run import run_scenario
from faultbox.engine import RequestContext, ScenarioEngine
from faultbox.scenario import load_scenario
from faultbox.scenario.models import ResponseStep, Route, Scenario
from faultbox.server import HOST
from faultbox.server.listener import _LocalHTTPServer
from tests.http_server import serve_engine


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


@contextmanager
def _running_faultbox(directory: Path, *arguments: str) -> Iterator[str]:
    # ОС назначает свободный порт при запуске, без окна между поиском порта и bind.
    entry_point = """\
from faultbox.cli import main
from faultbox.commands.run import args

args.DEFAULT_PORT = 0
raise SystemExit(main())
"""
    log_path = directory / "run.log"

    with log_path.open("wb") as log:
        server = subprocess.Popen(
            [sys.executable, "-c", entry_point, "run", "scenario.toml", *arguments],
            cwd=directory,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = monotonic() + 5
            while server.poll() is None and monotonic() < deadline:
                with log_path.open(encoding="utf-8") as output:
                    line = output.readline()

                if line.startswith("Listening on ") and line.endswith("\n"):
                    yield line.strip().removeprefix("Listening on ")
                    return

                sleep(0.02)

            pytest.fail(f"Faultbox did not start: {log_path.read_text(encoding='utf-8')}")
        finally:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.parametrize("arguments", [(), ("--help",)], ids=["no-arguments", "help-option"])
def test_installed_faultbox_shows_help(arguments: tuple[str, ...]) -> None:
    result = _run_faultbox(*arguments)

    assert result.returncode == 0
    assert "faultbox" in result.stdout
    assert "--help" in result.stdout
    assert "init" in result.stdout
    assert "check" in result.stdout
    assert "run" in result.stdout
    assert "reset" in result.stdout
    assert "verify" in result.stdout
    assert result.stderr == ""


def test_check_accepts_readme_example(tmp_path: Path) -> None:
    readme_path = Path(__file__).resolve().parents[1] / "README.md"
    readme = readme_path.read_text(encoding="utf-8")
    example_files = [("scenario.toml", "toml"), ("responses/payment.json", "json")]

    for filename, language in example_files:
        _, marker, block = readme.partition(f"<!-- faultbox-example: {filename} -->")
        assert marker, f"README example marker is missing for {filename}"

        opening_fence = f"```{language}\n"
        block = block.lstrip("\n")
        assert block.startswith(opening_fence), f"README example block is missing for {filename}"
        content, closing_fence, _ = block.removeprefix(opening_fence).partition("\n```\n")
        assert closing_fence, f"README example block is not closed for {filename}"

        example_path = tmp_path / filename
        example_path.parent.mkdir(exist_ok=True)
        example_path.write_bytes((content + "\n").encode("utf-8"))

    scenario_path = tmp_path / "scenario.toml"
    working_directory = tmp_path / "working-directory"
    working_directory.mkdir()

    result = _run_faultbox("check", str(scenario_path), cwd=working_directory)

    assert result.returncode == 0
    assert result.stdout.strip() == f"Scenario is valid: {scenario_path}"
    assert result.stderr == ""


def test_check_rejects_invalid_scenario(tmp_path: Path) -> None:
    scenario_path = tmp_path / "scenario.toml"
    scenario_path.write_text(RUN_SCENARIO + "\n[routes.match.query]\nmode = 1\n", encoding="utf-8")

    result = _run_faultbox("check", str(scenario_path))

    assert result.returncode == 1
    assert result.stdout == ""
    (diagnostic,) = result.stderr.splitlines()
    assert diagnostic == (
        f"faultbox: {scenario_path}: routes[1].match.query['mode']: expected a string"
    )


@pytest.mark.parametrize(
    ("arguments", "missing"), [(("check",), "scenario"), (("verify", "--count", "0"), "--route")]
)
def test_cli_reports_missing_argument(arguments: tuple[str, ...], missing: str) -> None:
    result = _run_faultbox(*arguments)

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith(f"usage: faultbox {arguments[0]} ")
    assert f"required: {missing}" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_runs_and_resets_generated_retry_scenario(tmp_path: Path) -> None:
    init = _run_faultbox("init", "retry", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    check = _run_faultbox("check", "scenario.toml", cwd=tmp_path)
    assert check.returncode == 0, check.stderr

    payment_body = (tmp_path / "responses" / "payment.json").read_bytes()
    assert json.loads(payment_body)["status"] == "accepted"

    expected_responses = [(500, b"Temporary failure"), (500, b"Temporary failure"), (200, payment_body)]
    with _running_faultbox(tmp_path) as address:
        with closing(HTTPConnection(address.removeprefix("http://"), timeout=2)) as connection:
            for status, body in expected_responses:
                connection.request("POST", "/payments", headers={"X-Test-Case-ID": "retry-a"})
                with connection.getresponse() as response:
                    assert (response.status, response.read()) == (status, body)

        control = ("--server", address, "--test-case", "retry-a")
        verify = ("verify", *control, "--route", "payments", "--count")
        before = _run_faultbox(*verify, "3", cwd=tmp_path)
        assert before.returncode == 0, before.stderr

        reset = _run_faultbox("reset", *control, cwd=tmp_path)
        assert reset.returncode == 0, reset.stderr

        after = _run_faultbox(*verify, "0", cwd=tmp_path)
        assert after.returncode == 0, after.stderr


def test_run_listens_on_requested_host(tmp_path: Path) -> None:
    (tmp_path / "scenario.toml").write_text(RUN_SCENARIO, encoding="utf-8")

    with _running_faultbox(tmp_path, "--host", "0.0.0.0") as address:
        assert address.startswith("http://0.0.0.0:")


def test_run_rejects_empty_host() -> None:
    result = _run_faultbox("run", "scenario.toml", "--host=")

    assert result.returncode == 2
    assert "argument --host: expected a non-empty address" in result.stderr


@pytest.mark.parametrize(
    ("template", "path", "expected_steps"),
    [
        ("timeout", "/slow", [(200, 3000, None)]),
        ("rate-limit", "/items", [(429, 0, "1"), (200, 0, None)]),
    ],
)
def test_installed_init_creates_single_file_template(
    tmp_path: Path,
    template: str,
    path: str,
    expected_steps: list[tuple[int, int, str | None]],
) -> None:
    result = _run_faultbox("init", template, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    scenario_path = tmp_path / "scenario.toml"
    assert set(tmp_path.iterdir()) == {scenario_path}

    (route,) = load_scenario(scenario_path).routes
    assert (route.id, route.method, route.path) == (template, "GET", path)
    assert [
        (step.status, step.delay_ms, step.headers.get("Retry-After")) for step in route.steps
    ] == expected_steps


@pytest.mark.parametrize("existing", ["scenario.toml", "responses/payment.json", "responses"])
def test_init_retry_rejects_partial_conflict(tmp_path: Path, existing: str) -> None:
    existing_path = tmp_path / existing
    existing_path.parent.mkdir(exist_ok=True)
    existing_path.write_bytes(b"keep this content")
    paths_before = set(tmp_path.rglob("*"))

    result = _run_faultbox("init", "retry", cwd=tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith("faultbox:")
    assert str(existing_path) in result.stderr
    assert existing_path.read_bytes() == b"keep this content"
    assert set(tmp_path.rglob("*")) == paths_before


@pytest.mark.parametrize("another_file", [False, True], ids=["empty", "another-file"])
def test_init_retry_rolls_back_failed_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    another_file: bool,
) -> None:
    responses_dir = tmp_path / "responses"
    scenario_path = tmp_path / "scenario.toml"
    other_path = responses_dir / "other.json"
    original_open = Path.open

    def open_with_write_error(
        path: Path, mode: str, *, encoding: str, newline: str
    ) -> TextIO:
        stream = original_open(path, mode, encoding=encoding, newline=newline)

        if path != scenario_path:
            return stream

        write = stream.write

        def fail_during_write(content: str) -> int:
            write(content[:1])

            if another_file:
                with original_open(other_path, "xb") as other:
                    other.write(b"keep this content")

            raise OSError("disk full")

        write_error.setattr(stream, "write", fail_during_write)

        return stream

    with monkeypatch.context() as write_error:
        write_error.chdir(tmp_path)
        write_error.setattr(Path, "open", open_with_write_error)
        assert init_scenario("retry") == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "faultbox: cannot create retry scenario: disk full"
    assert not scenario_path.exists()
    assert not (responses_dir / "payment.json").exists()

    if another_file:
        assert other_path.read_bytes() == b"keep this content"
    else:
        assert not responses_dir.exists()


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
    assert "1 to 65535" in result.stdout
    assert "--verbose" in result.stdout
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
    (diagnostic,) = result.stderr.splitlines()
    assert diagnostic.startswith(
        f"faultbox: {scenario_path}: routes[1].steps[1].body_file: cannot read 'missing.json':"
    )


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
def test_installed_reset_clears_remote_state(test_case: str | None) -> None:
    steps = [ResponseStep(500, repeat=2), ResponseStep(200)]
    engine = ScenarioEngine(Scenario(routes=[Route("payments", "POST", "/payments", steps)]))
    requests = {
        group: RequestContext("POST", "/payments", {"X-Test-Case-ID": group})
        for group in ("", LONG_TEST_CASE_ID, "retry-b")
    }
    for request in requests.values():
        engine.next_response(request)
        engine.next_response(request)

    arguments = () if test_case is None else (f"--test-case={test_case}",)
    with serve_engine(engine) as port:
        result = _run_faultbox("reset", "--server", f"http://{HOST}:{port}", *arguments)

    assert result.returncode == 0
    assert result.stdout.strip() == "Scenario state reset."
    assert result.stderr == ""

    for group, request in requests.items():
        response = engine.next_response(request)
        assert response is not None
        expected = (500, 1, 1) if test_case in (None, group) else (200, 2, 3)
        assert (response.status, response.step_number, response.assignment_number) == expected


def test_installed_verify_reads_current_counts() -> None:
    scenario = Scenario(
        routes=[
            Route("payments", "POST", "/payments", [ResponseStep(200)]),
            Route("users", "GET", "/users", [ResponseStep(200)]),
        ]
    )
    engine = ScenarioEngine(scenario)

    for group in ("A", "A", "B", ""):
        engine.next_response(RequestContext("POST", "/payments", {"X-Test-Case-ID": group}))

    assert engine.next_response(RequestContext("GET", "/users")) is not None

    with serve_engine(engine) as port:
        address = f"http://{HOST}:{port}"
        verify = ("verify", "--server", address, "--route", "payments")

        mismatch = _run_faultbox(*verify, "--count", "3")
        assert mismatch.returncode == 1
        assert mismatch.stdout == ""
        assert mismatch.stderr.strip() == (
            "faultbox: route 'payments' (all test groups): expected 3, got 4"
        )

        for test_case, count in [(" A ", "2"), ("", "1")]:
            result = _run_faultbox(*verify, "--count", count, f"--test-case={test_case}")
            assert result.returncode == 0, result.stderr
            assert result.stderr == ""

        unknown = _run_faultbox(
            "verify", "--server", address, "--route", "missing", "--count", "0"
        )
        assert unknown.returncode == 1
        assert unknown.stdout == ""
        assert unknown.stderr.strip() == (
            f"faultbox: verify failed at {address}: HTTP 404: Unknown route 'missing'"
        )

        reset = _run_faultbox("reset", "--server", address, "--test-case", "A")
        assert reset.returncode == 0

        remaining = _run_faultbox(*verify, "--count", "2")
        assert remaining.returncode == 0, remaining.stderr

        cleared = _run_faultbox(*verify, "--count", "0", "--test-case", "A")
        assert cleared.returncode == 0, cleared.stderr


@pytest.mark.parametrize("count", ["-1", "1.5"])
def test_verify_rejects_invalid_count(count: str) -> None:
    result = _run_faultbox("verify", "--route", "payments", "--count", count)

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("usage: faultbox verify ")
    assert "argument --count: expected a non-negative integer" in result.stderr


def test_verify_reports_unavailable_server() -> None:
    with socket.socket() as reserved:
        reserved.bind((HOST, 0))
        server = f"http://{HOST}:{reserved.getsockname()[1]}"
        result = _run_faultbox("verify", "--route", "payments", "--count", "0", "--server", server)

    assert result.returncode == 1
    assert result.stdout == ""
    (diagnostic,) = result.stderr.splitlines()
    assert diagnostic.startswith(f"faultbox: verify request to {server} failed: ")


@pytest.mark.parametrize(
    "arguments", [("reset",), ("verify", "--route", "payments", "--count", "0")]
)
def test_control_command_times_out_when_server_does_not_respond(
    arguments: tuple[str, ...], occupied_port: int
) -> None:
    server = f"http://{HOST}:{occupied_port}"
    result = _run_faultbox(*arguments, "--server", server)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip() == f"faultbox: {arguments[0]} request to {server} failed: timed out"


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
    captured = capsys.readouterr()
    assert captured.out.startswith("Listening on http://127.0.0.1:")
    assert captured.err == ""
