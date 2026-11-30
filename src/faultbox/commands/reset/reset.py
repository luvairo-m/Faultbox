"""Сброс состояния работающего сервера для команды reset."""

from __future__ import annotations

import json
import sys
from contextlib import closing
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from urllib.parse import SplitResult

from faultbox.control_paths import RESET_PATH


def reset_state(server: SplitResult, test_case_id: str | None) -> int:
    """Отправить управляющий POST и проверить подтверждение сброса."""
    payload = {} if test_case_id is None else {"test_case_id": test_case_id}
    body = json.dumps(payload).encode("utf-8")
    address = server.geturl()

    try:
        with closing(HTTPConnection(server.netloc, timeout=2.0)) as connection:
            connection.request(
                "POST", RESET_PATH, body=body, headers={"Content-Type": "application/json"}
            )
            with connection.getresponse() as response:
                status = response.status
    except (OSError, HTTPException, UnicodeError) as error:
        detail = "timed out" if isinstance(error, TimeoutError) else str(error)
        print(f"faultbox: reset request to {address} failed: {detail}", file=sys.stderr)
        return 1

    if status != HTTPStatus.NO_CONTENT:
        print(f"faultbox: reset failed at {address}: HTTP {status}", file=sys.stderr)
        return 1

    print("Scenario state reset.")
    return 0
