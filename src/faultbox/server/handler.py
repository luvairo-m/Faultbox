"""Обработка HTTP-запросов сценария и команд управления."""

from __future__ import annotations

import json
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from logging import getLogger
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from faultbox.constants import CONTROL_PREFIX, RESET_PATH, VERIFY_PATH
from faultbox.engine import AssignedResponse, RequestContext
from faultbox.server.control_routes import ControlOperation, ControlResponse, execute_control_route
from faultbox.server.models import RequestBodyPreview
from faultbox.server.request_body import (
    BODY_PREVIEW_BYTES,
    MAX_REQUEST_BODY_BYTES,
    RequestBodyError,
    read_request_body,
)


if TYPE_CHECKING:
    from faultbox.server.listener import _LocalHTTPServer


logger = getLogger(__name__)


class _ScenarioHandler(BaseHTTPRequestHandler):
    server: _LocalHTTPServer
    timeout = 5.0
    _request_path: str | None = None
    _response_status: int | str | None = None
    _assigned_response: AssignedResponse | None = None

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        # Стандартный обработчик вызывает этот метод до записи в сокет.
        self._response_status = code

        if self._request_path is None:
            logger.info("http rejected status=%s", code)

    def log_error(self, format: str, *args: object) -> None:
        """Скрыть сообщения, которые могут содержать исходную строку запроса."""

    def handle(self) -> None:
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Разрыв соединения не отменяет назначение шага.
            return

    def _handle_request(self) -> None:
        self.request_body_preview = RequestBodyPreview(b"", False)

        # BaseHTTPRequestHandler убирает лишние начальные / из self.path.
        target = self.requestline.split()[1]

        try:
            path, query = self._split_request_target(target)
        except ValueError:
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid request target")
            return

        self._request_path = path
        is_control = path.startswith(CONTROL_PREFIX)

        try:
            if is_control:
                self._handle_control_request(path, query)
            else:
                self._handle_scenario_request(path, query)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            event = "client_disconnected"
        except TimeoutError:
            event = "write_timeout"
        else:
            event = "interrupted" if self._response_status is None else "written"

        if is_control:
            logger.info(
                "admin %s method=%s path=%r status=%s",
                event, self.command, path, self._response_status,
            )
        else:
            self._log_scenario_event(event, path)

    def _log_scenario_event(self, event: str, path: str) -> None:
        response = self._assigned_response

        if response is None:
            logger.info(
                "scenario %s method=%s path=%r status=%s",
                event, self.command, path, self._response_status,
            )
            return

        logger.info(
            "scenario %s method=%s path=%r route_id=%r test_case_id=%r "
            "step=%s assignment=%s status=%s delay_ms=%s",
            event, self.command, path, response.route_id, response.test_case_id,
            response.step_number, response.assignment_number, response.status, response.delay_ms,
        )

    do_GET = _handle_request
    do_POST = _handle_request

    @staticmethod
    def _split_request_target(target: str) -> tuple[str, str]:
        if "#" in target:
            raise ValueError("request target cannot contain a fragment")

        if target.startswith("/"):
            # urlsplit счёл бы часть пути после // адресом узла.
            path, _, query = target.partition("?")
            return path, query

        url = urlsplit(target)

        if url.scheme not in ("http", "https") or not url.netloc:
            raise ValueError("expected a path or an absolute HTTP URL")

        return url.path or "/", url.query

    def _handle_control_request(self, path: str, query: str) -> None:
        if path not in (RESET_PATH, VERIFY_PATH) or query:
            self._send_control_error(HTTPStatus.NOT_FOUND, "Unknown control endpoint")
            return

        operation: ControlOperation

        if path == RESET_PATH:
            operation, action = "reset", "reset state"
        else:
            operation, action = "verify", "verify counts"

        body = self._read_control_body(action)

        if body is None:
            return

        response = execute_control_route(operation, body.data, self.server.engine)
        self._send_control_response(response)

    def _read_control_body(self, action: str) -> RequestBodyPreview | None:
        if self.command != "POST":
            self._send_control_error(HTTPStatus.METHOD_NOT_ALLOWED, f"Use POST to {action}")
            return None

        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()

        if content_type != "application/json":
            self._send_control_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected application/json")
            return None

        return self._read_body(self._send_control_error, preview_bytes=MAX_REQUEST_BODY_BYTES)

    def _send_control_error(self, status: HTTPStatus, message: str) -> None:
        self._send_control_response(ControlResponse(status, {"error": message}))

    def _send_control_response(self, response: ControlResponse) -> None:
        body = None if response.payload is None else json.dumps(response.payload).encode("utf-8")

        self.send_response(response.status)

        if body is not None:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))

        self.send_header("Connection", "close")

        if response.status == HTTPStatus.METHOD_NOT_ALLOWED:
            self.send_header("Allow", "POST")

        self.end_headers()

        if body is not None:
            self.wfile.write(body)

    def _handle_scenario_request(self, path: str, query: str) -> None:
        preview = self._read_body(self.send_error)

        if preview is None:
            return

        self.request_body_preview = preview

        request = RequestContext(
            method=self.command,
            path=path,
            headers={
                name.lower(): self._decode_request_header(value)
                for name, value in self.headers.items()
            },
            query=parse_qs(query, keep_blank_values=True),
        )

        response = self.server.engine.next_response(request)

        if response is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        self._assigned_response = response
        self._log_scenario_event("assigned", path)

        if self.server.delay_interrupted(response.delay_ms):
            return

        self._send_scenario_response(response)

    @staticmethod
    def _decode_request_header(value: str) -> str:
        # Кодировка Latin-1 позволяет восстановить исходные байты заголовка.
        try:
            return value.encode("latin-1").decode("utf-8")
        except UnicodeDecodeError:
            return value

    def _send_scenario_response(self, response: AssignedResponse) -> None:
        body = response.body.encode("utf-8")

        self.log_request(response.status)
        self.send_response_only(response.status)

        if not any(name.lower() == "date" for name in response.headers):
            self.send_header("Date", self.date_time_string())

        for name, value in response.headers.items():
            self.send_header(name, value.encode("utf-8").decode("latin-1"))

        if response.status not in (HTTPStatus.NO_CONTENT, HTTPStatus.NOT_MODIFIED):
            self.send_header("Content-Length", str(len(body)))

        self.send_header("Connection", "close")
        self.end_headers()

        if body:
            self.wfile.write(body)

    def _read_body(
        self,
        send_error: Callable[[HTTPStatus, str], None],
        *,
        preview_bytes: int = BODY_PREVIEW_BYTES,
    ) -> RequestBodyPreview | None:
        try:
            return read_request_body(
                self.headers,
                self.rfile,
                self.connection,
                timeout=self.timeout,
                preview_bytes=preview_bytes,
            )
        except RequestBodyError as error:
            send_error(error.status, str(error))

        return None
