"""Чтение и проверка счётчика назначений работающего сервера."""

from __future__ import annotations

import json
import sys
from http import HTTPStatus
from http.client import HTTPException
from urllib.parse import SplitResult

from faultbox.commands.control import post_control
from faultbox.constants import VERIFY_PATH


def verify_count(
    server: SplitResult, route_id: str, expected_count: int, test_case_id: str | None
) -> int:
    """Прочитать число назначений и сравнить его с ожидаемым."""
    address = server.geturl()

    try:
        status, body = _request_verify_response(server, route_id, test_case_id)
    except (OSError, HTTPException, UnicodeError) as error:
        detail = "timed out" if isinstance(error, TimeoutError) else str(error)
        print(f"faultbox: verify request to {address} failed: {detail}", file=sys.stderr)
        return 1

    try:
        count = _parse_verify_response(status, body, address)
    except ValueError as error:
        print(f"faultbox: {error}", file=sys.stderr)
        return 1

    return _report_verify_result(route_id, expected_count, count, test_case_id)


def _request_verify_response(
    server: SplitResult, route_id: str, test_case_id: str | None
) -> tuple[int, bytes]:
    payload = {"route_id": route_id}

    if test_case_id is not None:
        payload["test_case_id"] = test_case_id

    with post_control(server, VERIFY_PATH, payload) as response:
        return response.status, response.read()


def _parse_verify_response(status: int, body: bytes, address: str) -> int:
    try:
        data: object = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        data = None

    if status != HTTPStatus.OK:
        detail = f"HTTP {status}"

        if isinstance(data, dict) and isinstance(data.get("error"), str):
            detail = f"{detail}: {data['error']}"

        raise ValueError(f"verify failed at {address}: {detail}")

    count: object = data.get("count") if isinstance(data, dict) else None

    if type(count) is not int or count < 0:
        raise ValueError(f"invalid verify response from {address}")

    return count


def _report_verify_result(
    route_id: str, expected_count: int, count: int, test_case_id: str | None
) -> int:
    group = "all test groups" if test_case_id is None else f"test group {test_case_id!r}"
    message = f"route {route_id!r} ({group}): expected {expected_count}, got {count}"

    if count != expected_count:
        print(f"faultbox: {message}", file=sys.stderr)
        return 1

    print(message)
    return 0
