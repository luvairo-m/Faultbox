"""Обработка HTTP-запросов сценария и команд управления."""

from __future__ import annotations

import json
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from faultbox.constants import CONTROL_PREFIX, RESET_PATH, VERIFY_PATH
from faultbox.engine import AssignedResponse, RequestContext
from faultbox.server.models import RequestBodyPreview


if TYPE_CHECKING:
    from faultbox.server.listener import _LocalHTTPServer


MAX_REQUEST_BODY_BYTES = 1024 * 1024
BODY_PREVIEW_BYTES = 4096


class _ScenarioHandler(BaseHTTPRequestHandler):
    server: _LocalHTTPServer
    timeout = 5.0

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

        if path.startswith(CONTROL_PREFIX):
            self._handle_control_request(path, query)
            return

        self._handle_scenario_request(path, query)

    do_GET = _handle_request
    do_POST = _handle_request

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

        if self.server.delay_interrupted(response.delay_ms):
            return

        self._send_scenario_response(response)

    def _handle_control_request(self, path: str, query: str) -> None:
        if path not in (RESET_PATH, VERIFY_PATH) or query:
            self._send_control_error(HTTPStatus.NOT_FOUND, "Unknown control endpoint")
            return

        if self.command != "POST":
            action = "reset state" if path == RESET_PATH else "verify counts"
            self._send_control_error(HTTPStatus.METHOD_NOT_ALLOWED, f"Use POST to {action}")
            return

        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()

        if content_type != "application/json":
            self._send_control_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected application/json")
            return

        body = self._read_body(self._send_control_error, preview_bytes=MAX_REQUEST_BODY_BYTES)

        if body is None:
            return

        command = "reset" if path == RESET_PATH else "verify"
        invalid_payload = f"Invalid {command} payload"

        try:
            payload, test_case_id = self._parse_control_payload(body.data)
        except (ValueError, RecursionError):
            self._send_control_error(HTTPStatus.BAD_REQUEST, invalid_payload)
            return

        if path == RESET_PATH and not payload:
            self._reset_state(test_case_id)
            return

        route_id = payload.get("route_id")

        if path == VERIFY_PATH and payload.keys() == {"route_id"} and isinstance(route_id, str):
            self._send_assignment_count(route_id, test_case_id)
            return

        self._send_control_error(HTTPStatus.BAD_REQUEST, invalid_payload)

    @staticmethod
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

    def _reset_state(self, test_case_id: str | None) -> None:
        self.server.engine.reset(test_case_id)
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Connection", "close")
        self.end_headers()

    def _send_assignment_count(self, route_id: str, test_case_id: str | None) -> None:
        count = self.server.engine.count_assignments(route_id, test_case_id)

        if count is None:
            self._send_control_error(HTTPStatus.NOT_FOUND, f"Unknown route {route_id!r}")
            return

        self._send_control_json(HTTPStatus.OK, {"count": count})

    def _send_control_error(self, status: HTTPStatus, message: str) -> None:
        self._send_control_json(status, {"error": message})

    def _send_control_json(self, status: HTTPStatus, payload: dict[str, str | int]) -> None:
        body = json.dumps(payload).encode("utf-8")

        self.send_response(status)

        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")

        if status == HTTPStatus.METHOD_NOT_ALLOWED:
            self.send_header("Allow", "POST")

        self.end_headers()
        self.wfile.write(body)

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

    @staticmethod
    def _decode_request_header(value: str) -> str:
        # Кодировка Latin-1 позволяет восстановить исходные байты заголовка.
        try:
            return value.encode("latin-1").decode("utf-8")
        except UnicodeDecodeError:
            return value

    def _read_body(
        self,
        send_error: Callable[[HTTPStatus, str], None],
        *,
        preview_bytes: int = BODY_PREVIEW_BYTES,
    ) -> RequestBodyPreview | None:
        body_length = self._request_body_length(send_error)
        if body_length is None:
            return None

        try:
            return self._read_request_body(body_length, preview_bytes)
        except EOFError:
            send_error(HTTPStatus.BAD_REQUEST, "Incomplete request body")
        except TimeoutError:
            send_error(HTTPStatus.REQUEST_TIMEOUT, "Timed out reading request body")

        return None

    def _request_body_length(self, send_error: Callable[[HTTPStatus, str], None]) -> int | None:
        # У запроса без версии HTTP заголовки могут быть обычным словарём.
        lengths = [value for name, value in self.headers.items() if name.lower() == "content-length"]

        if "Transfer-Encoding" in self.headers:
            if lengths:
                send_error(
                    HTTPStatus.BAD_REQUEST,
                    "Transfer-Encoding and Content-Length cannot be combined",
                )
            else:
                send_error(HTTPStatus.NOT_IMPLEMENTED, "Transfer-Encoding is not supported")

            return None

        if "Expect" in self.headers:
            send_error(HTTPStatus.EXPECTATION_FAILED, "Expect is not supported")
            return None

        if not lengths:
            return 0

        if len(lengths) != 1:
            send_error(HTTPStatus.BAD_REQUEST, "Multiple Content-Length headers")
            return None

        value = lengths[0].strip(" \t")

        if not value.isascii() or not value.isdecimal():
            send_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")
            return None

        # Убираем ведущие нули перед проверкой числа цифр для int().
        value = value.lstrip("0") or "0"

        if len(value) <= len(str(MAX_REQUEST_BODY_BYTES)):
            length = int(value)
            if length <= MAX_REQUEST_BODY_BYTES:
                return length

        send_error(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes",
        )
        return None

    def _read_request_body(self, length: int, preview_bytes: int) -> RequestBodyPreview:
        preview = bytearray()
        remaining = length
        deadline = monotonic() + self.timeout

        try:
            while remaining:
                wait_seconds = deadline - monotonic()

                if wait_seconds <= 0:
                    raise TimeoutError

                self.connection.settimeout(wait_seconds)

                # read1 читает из сокета не больше одного раза за итерацию.
                chunk = self.rfile.read1(min(remaining, 64 * 1024))

                if not chunk:
                    raise EOFError("Incomplete request body")

                remaining -= len(chunk)
                preview.extend(chunk[: preview_bytes - len(preview)])
        finally:
            self.connection.settimeout(self.timeout)

        return RequestBodyPreview(bytes(preview), length > preview_bytes)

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
