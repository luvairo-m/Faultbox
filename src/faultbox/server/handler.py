"""Обработка HTTP-запросов сценария и команд управления."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from faultbox.constants import CONTROL_PREFIX, HEALTH_PATH, RESET_PATH, VERIFY_PATH
from faultbox.engine import AssignedResponse, RequestContext
from faultbox.server.control_routes import ControlOperation, ControlResponse, execute_control_route
from faultbox.server.models import RequestBodyPreview
from faultbox.server.request_body import (
    BODY_PREVIEW_BYTES,
    MAX_REQUEST_BODY_BYTES,
    RequestBodyError,
    get_request_body_length,
    read_request_body,
)
from faultbox.server.request_log import log_request_details, log_request_event


if TYPE_CHECKING:
    from faultbox.server.listener import _LocalHTTPServer


CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class _ScenarioHandler(BaseHTTPRequestHandler):
    server: _LocalHTTPServer
    timeout = 5.0
    _request_path: str | None = None

    def log_message(self, format: str, *args: object) -> None:
        """Скрыть стандартные сообщения, которые могут содержать query."""

    def handle(self) -> None:
        try:
            super().handle()
        except CLIENT_DISCONNECT_ERRORS:
            # Соединение может закрыться ещё во время чтения запроса.
            return

    def _handle_request(self) -> None:
        # BaseHTTPRequestHandler убирает лишние начальные / из self.path.
        target = self.requestline.split()[1]

        try:
            path, query_string = self._split_request_target(target)
        except ValueError:
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid request target")
            return

        self._request_path = path

        is_control = path.startswith(CONTROL_PREFIX)
        query = parse_qs(query_string, keep_blank_values=True)

        try:
            body_length = get_request_body_length(self.headers)

            if is_control:
                body = self._handle_control_request(path, query_string, body_length)
            else:
                body = self._handle_scenario_request(path, query, body_length)
        except RequestBodyError as error:
            if is_control:
                self._send_control_error(error.status, str(error))
            else:
                self.send_error(error.status, str(error))

            body = None

        if self.server.verbose:
            headers = [
                (name, self._decode_request_header(value)) for name, value in self.headers.items()
            ]
            log_request_details(self.command, path, headers, query, body)

    do_GET = _handle_request
    do_POST = _handle_request
    do_PUT = _handle_request
    do_PATCH = _handle_request
    do_DELETE = _handle_request

    @contextmanager
    def _log_response_write(
        self, status: int, response: AssignedResponse | None = None
    ) -> Iterator[None]:
        try:
            yield
        except CLIENT_DISCONNECT_ERRORS:
            event = "client_disconnected"
        except TimeoutError:
            event = "write_timeout"
        else:
            event = "written"

        self._log_request_event(event, status, response)

    def _log_request_event(
        self, event: str, status: int, response: AssignedResponse | None = None
    ) -> None:
        log_request_event(
            event, status, method=self.command, path=self._request_path, response=response
        )

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        with self._log_response_write(code):
            super().send_error(code, message, explain)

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

    def _handle_control_request(
        self, path: str, query: str, body_length: int
    ) -> RequestBodyPreview | None:
        if path not in (HEALTH_PATH, RESET_PATH, VERIFY_PATH) or query:
            self._send_control_error(HTTPStatus.NOT_FOUND, "Unknown control endpoint")
            return None

        if path == HEALTH_PATH:
            if self.command != "GET":
                self._send_control_error(
                    HTTPStatus.METHOD_NOT_ALLOWED, "Use GET to check readiness", allow="GET"
                )
            else:
                self._send_control_response(ControlResponse(HTTPStatus.OK, {"status": "ok"}))

            return None

        operation: ControlOperation

        if path == RESET_PATH:
            operation, action = "reset", "reset state"
        else:
            operation, action = "verify", "verify counts"

        body = self._read_control_body(action, body_length)

        if body is None:
            return None

        response = execute_control_route(operation, body.data, self.server.engine)
        self._send_control_response(response)

        return body

    def _read_control_body(self, action: str, body_length: int) -> RequestBodyPreview | None:
        if self.command != "POST":
            self._send_control_error(
                HTTPStatus.METHOD_NOT_ALLOWED, f"Use POST to {action}", allow="POST"
            )
            return None

        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()

        if content_type != "application/json":
            self._send_control_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected application/json")
            return None

        return self._read_body(body_length, preview_bytes=MAX_REQUEST_BODY_BYTES)

    def _send_control_error(
        self, status: HTTPStatus, message: str, *, allow: str | None = None
    ) -> None:
        self._send_control_response(ControlResponse(status, {"error": message}), allow=allow)

    def _send_control_response(self, response: ControlResponse, *, allow: str | None = None) -> None:
        body = None if response.payload is None else json.dumps(response.payload).encode("utf-8")

        with self._log_response_write(response.status):
            self.send_response(response.status)

            if body is not None:
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))

            self.send_header("Connection", "close")

            if allow is not None:
                self.send_header("Allow", allow)

            self.end_headers()

            if body is not None:
                self.wfile.write(body)

    def _handle_scenario_request(
        self, path: str, query: dict[str, list[str]], body_length: int
    ) -> RequestBodyPreview:
        preview_bytes = BODY_PREVIEW_BYTES if self.server.verbose else 0
        preview = self._read_body(body_length, preview_bytes=preview_bytes)

        request = RequestContext(
            method=self.command,
            path=path,
            headers={
                name.lower(): self._decode_request_header(value)
                for name, value in self.headers.items()
            },
            query=query,
        )

        response = self.server.engine.next_response(request)

        if response is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return preview

        self._log_request_event("assigned", response.status, response)

        if self.server.delay_interrupted(response.delay_ms):
            self._log_request_event("interrupted", response.status, response)
            return preview

        with self._log_response_write(response.status, response):
            self._send_scenario_response(response)

        return preview

    @staticmethod
    def _decode_request_header(value: str) -> str:
        # Кодировка Latin-1 позволяет восстановить исходные байты заголовка.
        try:
            return value.encode("latin-1").decode("utf-8")
        except UnicodeDecodeError:
            return value

    def _send_scenario_response(self, response: AssignedResponse) -> None:
        body = response.body.encode("utf-8")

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

    def _read_body(self, body_length: int, *, preview_bytes: int) -> RequestBodyPreview:
        return read_request_body(
            self.rfile,
            self.connection,
            length=body_length,
            timeout=self.timeout,
            preview_bytes=preview_bytes,
        )
