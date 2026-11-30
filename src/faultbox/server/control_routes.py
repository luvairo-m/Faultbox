"""Разбор и выполнение команд управления сценарием."""

from __future__ import annotations

import json
from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal

from faultbox.engine import ScenarioEngine


ControlOperation = Literal["reset", "verify"]


@dataclass(frozen=True)
class ControlResponse:
    """Результат команды управления для HTTP-обработчика."""

    status: HTTPStatus
    payload: dict[str, str | int] | None = None


def execute_control_route(
    operation: ControlOperation, body: bytes, engine: ScenarioEngine
) -> ControlResponse:
    """Разобрать JSON и выполнить выбранную команду."""
    try:
        payload, test_case_id = _parse_control_payload(body)
    except (ValueError, RecursionError):
        return _invalid_payload(operation)

    if operation == "reset":
        if payload:
            return _invalid_payload(operation)

        engine.reset(test_case_id)
        return ControlResponse(HTTPStatus.NO_CONTENT)

    route_id = payload.get("route_id")

    if payload.keys() != {"route_id"} or not isinstance(route_id, str):
        return _invalid_payload(operation)

    count = engine.count_assignments(route_id, test_case_id)

    if count is None:
        return ControlResponse(HTTPStatus.NOT_FOUND, {"error": f"Unknown route {route_id!r}"})

    return ControlResponse(HTTPStatus.OK, {"count": count})


def _parse_control_payload(body: bytes) -> tuple[dict[str, object], str | None]:
    payload: object = json.loads(body.decode("utf-8"))

    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object")

    if "test_case_id" not in payload:
        return payload, None

    test_case_id = payload.pop("test_case_id")

    if not isinstance(test_case_id, str):
        raise ValueError("expected a string test_case_id")

    return payload, test_case_id


def _invalid_payload(operation: ControlOperation) -> ControlResponse:
    return ControlResponse(HTTPStatus.BAD_REQUEST, {"error": f"Invalid {operation} payload"})
