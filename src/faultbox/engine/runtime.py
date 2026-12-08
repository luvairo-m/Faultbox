"""Назначение ответов и управление состоянием сценария."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import repeat
from logging import getLogger
from threading import Lock

from faultbox.constants import TEST_CASE_HEADER
from faultbox.engine.models import AssignedResponse, RequestContext
from faultbox.scenario.models import ResponseStep, Route, Scenario


logger = getLogger(__name__)


def _normalize_test_case_id(test_case_id: str) -> str | None:
    """Получить ключ группы. Пустое значение обозначает общую группу."""
    return test_case_id.strip(" \t") or None


@dataclass
class _RouteState:
    responses: Iterator[tuple[int, ResponseStep]]
    assignment_count: int = 0


class ScenarioEngine:
    """Отдельные последовательности ответов для маршрутов и групп тестов.

    Загруженный сценарий используется только для чтения.
    """

    def __init__(self, scenario: Scenario) -> None:
        self._route_ids = {route.id for route in scenario.routes}
        self._routes_by_method_and_path: dict[tuple[str, str], list[Route]] = {}
        self._states_by_test_case: dict[str | None, dict[str, _RouteState]] = {}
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

        test_case_id = _normalize_test_case_id(headers.get(TEST_CASE_HEADER, ""))

        with self._state_lock:
            route_states = self._states_by_test_case.setdefault(test_case_id, {})
            state = route_states.get(route.id)

            if state is None:
                state = _RouteState(self._generate_numbered_responses(route.steps))
                route_states[route.id] = state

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
            test_case_id=test_case_id,
        )

    def count_assignments(self, route_id: str, test_case_id: str | None = None) -> int | None:
        """Снять счётчик под блокировкой или вернуть None для неизвестного маршрута."""

        if route_id not in self._route_ids:
            return None

        with self._state_lock:
            if test_case_id is None:
                return sum(
                    route_states[route_id].assignment_count
                    for route_states in self._states_by_test_case.values()
                    if route_id in route_states
                )

            group = _normalize_test_case_id(test_case_id)
            state = self._states_by_test_case.get(group, {}).get(route_id)

            return 0 if state is None else state.assignment_count

    def reset(self, test_case_id: str | None = None) -> None:
        """Атомарно сбросить состояние всех групп или одной группы теста."""
        with self._state_lock:
            if test_case_id is None:
                scope = "all"
                self._states_by_test_case.clear()
            else:
                scope = "test_case"
                test_case_id = _normalize_test_case_id(test_case_id)
                self._states_by_test_case.pop(test_case_id, None)

        logger.info("reset scope=%s test_case_id=%r", scope, test_case_id)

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
