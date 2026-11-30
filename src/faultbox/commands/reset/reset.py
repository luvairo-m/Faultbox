"""Сброс состояния работающего сервера для команды reset."""

from __future__ import annotations

import sys
from http import HTTPStatus
from http.client import HTTPException
from urllib.parse import SplitResult

from faultbox.commands.control import post_control
from faultbox.constants import RESET_PATH


def reset_state(server: SplitResult, test_case_id: str | None) -> int:
    """Отправить управляющий POST и проверить подтверждение сброса."""
    payload = {} if test_case_id is None else {"test_case_id": test_case_id}
    address = server.geturl()

    try:
        with post_control(server, RESET_PATH, payload) as response:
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
