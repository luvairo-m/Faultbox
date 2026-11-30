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
    payload = {"route_id": route_id}

    if test_case_id is not None:
        payload["test_case_id"] = test_case_id

    address = server.geturl()

    try:
        with post_control(server, VERIFY_PATH, payload) as response:
            status = response.status
            body = response.read()
    except (OSError, HTTPException, UnicodeError) as error:
        detail = "timed out" if isinstance(error, TimeoutError) else str(error)
        print(f"faultbox: verify request to {address} failed: {detail}", file=sys.stderr)
        return 1

    try:
        data: object = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        data = None

    if status != HTTPStatus.OK:
        detail = f"HTTP {status}"

        if isinstance(data, dict) and isinstance(data.get("error"), str):
            detail = f"{detail}: {data['error']}"

        print(f"faultbox: verify failed at {address}: {detail}", file=sys.stderr)
        return 1

    count: object = data.get("count") if isinstance(data, dict) else None

    if type(count) is not int or count < 0:
        print(f"faultbox: invalid verify response from {address}", file=sys.stderr)
        return 1

    group = "all test groups" if test_case_id is None else f"test group {test_case_id!r}"
    message = f"route {route_id!r} ({group}): expected {expected_count}, got {count}"

    if count != expected_count:
        print(f"faultbox: {message}", file=sys.stderr)
        return 1

    print(message)
    return 0
