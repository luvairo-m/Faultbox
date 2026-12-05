import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from faultbox.commands.verify import verify_count
from faultbox.server import HOST
from tests.http_server import serve_scenario


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _run_demo_client(port: int, mode: str, test_case: str) -> subprocess.CompletedProcess[str]:
    script = EXAMPLES / "demo_client.py"

    return subprocess.run(
        [sys.executable, str(script), mode, "--port", str(port), "--test-case", test_case],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_demo_client_retries_until_success() -> None:
    with serve_scenario(EXAMPLES / "retry.toml") as port:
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

    with serve_scenario(scenario) as port:
        result = _run_demo_client(port, "retry", "retry-error")
        assert result.returncode == 1

        address = urlsplit(f"http://{HOST}:{port}")
        assert verify_count(address, "payments", attempts, "retry-error") == 0


def test_demo_client_times_out_after_one_request() -> None:
    with serve_scenario(EXAMPLES / "delay.toml") as port:
        result = _run_demo_client(port, "timeout", "timeout-a")
        assert result.returncode == 1
        assert result.stderr.strip() == "1/1 GET /slow: timed out after 1 s"

        address = urlsplit(f"http://{HOST}:{port}")
        assert verify_count(address, "slow", 1, "timeout-a") == 0
