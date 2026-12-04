"""Формат и вывод событий журнала запросов."""

from __future__ import annotations

from http import HTTPStatus
from logging import getLogger

from faultbox.constants import CONTROL_PREFIX, HEALTH_PATH
from faultbox.engine import AssignedResponse
from faultbox.server.models import RequestBodyPreview
from faultbox.server.request_body import BODY_PREVIEW_BYTES


logger = getLogger(__name__)
SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}


def log_request_event(
    event: str,
    status: int,
    *,
    method: str | None,
    path: str | None,
    response: AssignedResponse | None = None,
) -> None:
    """Записать событие без query, тел и произвольных заголовков."""
    if path == HEALTH_PATH and event == "written" and status == HTTPStatus.OK:
        return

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


def log_request_details(
    method: str,
    path: str,
    headers: list[tuple[str, str]],
    query: dict[str, list[str]],
    preview: RequestBodyPreview | None,
) -> None:
    """Записать входящие данные с маскировкой чувствительных заголовков."""
    visible_headers = [
        (name, "[redacted]" if name.lower() in SENSITIVE_HEADERS else value)
        for name, value in headers
    ]
    body = "<unavailable>" if preview is None else _format_body(preview)
    logger.info(
        "request verbose method=%s path=%r headers=%r query=%r body=%s",
        method, path, visible_headers, query, body,
    )


def _format_body(preview: RequestBodyPreview) -> str:
    # У команд управления адаптер хранит всё тело для разбора JSON.
    data = preview.data[:BODY_PREVIEW_BYTES]

    try:
        body = repr(data.decode("utf-8"))
    except UnicodeDecodeError:
        body = repr(data)

    if preview.truncated or len(data) < len(preview.data):
        return f"{body} [truncated]"

    return body
