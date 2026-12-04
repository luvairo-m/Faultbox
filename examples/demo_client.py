"""Показать повторные запросы и тайм-аут на локальном Faultbox."""

from __future__ import annotations

import argparse
import sys
from contextlib import closing
from http.client import HTTPConnection, HTTPException


HOST = "127.0.0.1"
TIMEOUT_SECONDS = 1


def send_request(host: str, port: int, method: str, path: str, test_case: str) -> tuple[int, str]:
    """Отправить один запрос и прочитать ответ."""
    headers = {"X-Test-Case-ID": test_case}
    body = None

    if method == "POST":
        body = b'{"amount":100}'
        headers["Content-Type"] = "application/json"

    with closing(HTTPConnection(host, port, timeout=TIMEOUT_SECONDS)) as connection:
        connection.request(method, path, body=body, headers=headers)

        with connection.getresponse() as response:
            return response.status, response.read().decode("utf-8", errors="replace")


def run_demo(mode: str, host: str, port: int, test_case: str) -> int:
    """Повторить POST при HTTP 500 или один раз запросить медленный ответ."""
    if mode == "retry":
        method, path, expected_statuses = "POST", "/payments", (500, 500, 200)
    else:
        method, path, expected_statuses = "GET", "/slow", (200,)

    for attempt, expected in enumerate(expected_statuses, start=1):
        label = f"{attempt}/{len(expected_statuses)} {method} {path}"

        try:
            status, body = send_request(host, port, method, path, test_case)
        except TimeoutError:
            print(f"{label}: timed out after {TIMEOUT_SECONDS} s", file=sys.stderr)
            return 1
        except (OSError, HTTPException, ValueError) as error:
            print(f"{label}: {error}", file=sys.stderr)
            return 1

        print(f"{label}: HTTP {status} {body.strip()}")

        if status != expected:
            print(f"{label}: expected HTTP {expected}, got {status}", file=sys.stderr)
            return 1

    return 0


def main() -> int:
    """Прочитать параметры примера и запустить клиент."""
    parser = argparse.ArgumentParser(description="Run a demo against local Faultbox.")
    parser.add_argument("mode", choices=("retry", "timeout"))
    parser.add_argument("--host", default=HOST, help="Faultbox host (default: %(default)s).")
    parser.add_argument("--port", type=int, default=8080, help="Faultbox port (default: 8080).")
    parser.add_argument("--test-case", default="demo", help="Value for X-Test-Case-ID (default: demo).")
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    return run_demo(args.mode, args.host, args.port, args.test_case)


if __name__ == "__main__":
    raise SystemExit(main())
