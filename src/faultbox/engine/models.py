"""Модели запросов и ответов для движка сценариев."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RequestContext:
    """Данные запроса для выбора маршрута и группы теста.

    Точный путь передаётся отдельно от разобранных параметров запроса.
    """

    method: str
    path: str
    headers: dict[str, str] = field(default_factory=dict)
    query: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class AssignedResponse:
    route_id: str
    step_number: int
    assignment_number: int
    status: int
    headers: dict[str, str]
    body: str
    delay_ms: int
    test_case_id: str | None = None
