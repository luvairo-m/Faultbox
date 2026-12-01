"""Формат и вывод событий журнала запросов."""

from __future__ import annotations

from logging import getLogger

from faultbox.constants import CONTROL_PREFIX
from faultbox.engine import AssignedResponse


logger = getLogger(__name__)


def log_request_event(
    event: str,
    status: int,
    *,
    method: str | None,
    path: str | None,
    response: AssignedResponse | None = None,
) -> None:
    """Записать событие без query, тел и произвольных заголовков."""
    if path is None:
        logger.info("http %s status=%s", event, status)
        return

    if response is None:
        category = "admin" if path.startswith(CONTROL_PREFIX) else "scenario"
        logger.info(
            "%s %s method=%s path=%r status=%s", category, event, method, path, status
        )
        return

    logger.info(
        "scenario %s method=%s path=%r route_id=%r test_case_id=%r "
        "step=%s assignment=%s status=%s delay_ms=%s",
        event, method, path, response.route_id, response.test_case_id,
        response.step_number, response.assignment_number, status, response.delay_ms,
    )
