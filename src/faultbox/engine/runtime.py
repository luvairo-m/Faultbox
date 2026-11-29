"""Назначение ответов сценария без ввода и вывода."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import repeat
from threading import Lock

from faultbox.engine.models import AssignedResponse, RequestContext
from faultbox.scenario.models import ResponseStep, Route, Scenario


@dataclass
class _RouteState:
    responses: Iterator[tuple[int, ResponseStep]]
    assignment_count: int = 0


class ScenarioEngine:
    """Отдельные последовательности ответов для маршрутов и групп тестов.

    Загруженный сценарий используется только для чтения.
    """

    def __init__(self, scenario: Scenario) -> None:
        self._routes_by_method_and_path: dict[tuple[str, str], list[Route]] = {}
        self._states: dict[tuple[str, str | None], _RouteState] = {}
        self._state_lock = Lock()

        for route in scenario.routes:
            key = (route.method, route.path)
            self._routes_by_method_and_path.setdefault(key, []).append(route)

    def next_response(self, request: RequestContext) -> AssignedResponse | None:
        """Атомарно назначить шаг или вернуть None, если маршрут не найден."""
        headers = {name.lower(): value for name, value in request.headers.items()}
        route = self._select_route(request, headers)

        if route is None:
            return None

        test_case_id = headers.get("x-test-case-id", "").strip(" \t") or None
        state_key = (route.id, test_case_id)

        with self._state_lock:
            state = self._states.get(state_key)
            if state is None:
                state = _RouteState(self._generate_numbered_responses(route.steps))
                self._states[state_key] = state

            # Другой поток не должен вклиниться между выбором шага и ростом счётчика.
            step_number, step = next(state.responses)
            state.assignment_count += 1
            assignment_number = state.assignment_count

        body = step.body
        assert body is not None, "ScenarioEngine requires loaded response bodies"

        return AssignedResponse(
            route_id=route.id,
            step_number=step_number,
            assignment_number=assignment_number,
            status=step.status,
            headers=step.headers.copy(),
            body=body,
            delay_ms=step.delay_ms,
        )

    def _select_route(self, request: RequestContext, headers: dict[str, str]) -> Route | None:
        candidates = self._routes_by_method_and_path.get((request.method, request.path))

        if candidates is None:
            return None

        for route in candidates:
            if not all(
                headers.get(name.lower()) == value for name, value in route.match.headers.items()
            ):
                continue

            if all(value in request.query.get(name, ()) for name, value in route.match.query.items()):
                return route

        return None

    @staticmethod
    def _generate_numbered_responses(
        steps: list[ResponseStep],
    ) -> Iterator[tuple[int, ResponseStep]]:
        """Выдавать шаги с номерами от 1 и бессрочно повторять последний."""
        for step_number, step in enumerate(steps, start=1):
            for _ in range(step.repeat):
                yield step_number, step

        yield from repeat((len(steps), steps[-1]))
