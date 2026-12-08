"""Проверка заголовков и чтение тела HTTP-запроса."""

from __future__ import annotations

from collections.abc import Mapping
from email.message import Message
from http import HTTPStatus
from io import BufferedIOBase
from socket import socket
from time import monotonic

from faultbox.server.models import RequestBodyPreview


MAX_REQUEST_BODY_BYTES = 1024 * 1024
BODY_PREVIEW_BYTES = 4096


class RequestBodyError(Exception):
    """Ошибка чтения тела и соответствующий HTTP-статус."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def read_request_body(
    stream: BufferedIOBase,
    connection: socket,
    *,
    length: int,
    timeout: float,
    preview_bytes: int,
) -> RequestBodyPreview:
    """Прочитать тело до дедлайна и сохранить его начало."""
    try:
        return _read_preview(stream, connection, length, preview_bytes, timeout)
    except EOFError as error:
        raise RequestBodyError(HTTPStatus.BAD_REQUEST, "Incomplete request body") from error
    except TimeoutError as error:
        raise RequestBodyError(HTTPStatus.REQUEST_TIMEOUT, "Timed out reading request body") from error


def get_request_body_length(headers: Message | Mapping[str, str]) -> int:
    """Проверить заголовки тела и вернуть его длину в байтах."""

    # У запроса без версии HTTP заголовки могут быть обычным словарём.
    lengths = [value for name, value in headers.items() if name.lower() == "content-length"]

    # Не поддерживаем получение запроса по частям.
    if "Transfer-Encoding" in headers:
        if lengths:
            raise RequestBodyError(
                HTTPStatus.BAD_REQUEST,
                "Transfer-Encoding and Content-Length cannot be combined",
            )

        raise RequestBodyError(HTTPStatus.NOT_IMPLEMENTED, "Transfer-Encoding is not supported")

    if "Expect" in headers:
        raise RequestBodyError(HTTPStatus.EXPECTATION_FAILED, "Expect is not supported")

    if not lengths:
        return 0

    if len(lengths) != 1:
        raise RequestBodyError(HTTPStatus.BAD_REQUEST, "Multiple Content-Length headers")

    return _parse_content_length(lengths[0])


def _parse_content_length(raw_value: str) -> int:
    value = raw_value.strip(" \t")

    if not value.isascii() or not value.isdecimal():
        raise RequestBodyError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")

    # Убираем ведущие нули перед проверкой числа цифр для int().
    value = value.lstrip("0") or "0"

    if len(value) <= len(str(MAX_REQUEST_BODY_BYTES)):
        length = int(value)

        if length <= MAX_REQUEST_BODY_BYTES:
            return length

    raise RequestBodyError(
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes",
    )


def _read_preview(
    stream: BufferedIOBase,
    connection: socket,
    length: int,
    preview_bytes: int,
    timeout: float,
) -> RequestBodyPreview:
    preview = bytearray()
    remaining = length
    deadline = monotonic() + timeout

    try:
        while remaining:
            wait_seconds = deadline - monotonic()

            if wait_seconds <= 0:
                raise TimeoutError

            connection.settimeout(wait_seconds)

            # read1 читает из сокета не больше одного раза за итерацию.
            chunk = stream.read1(min(remaining, 64 * 1024))

            if not chunk:
                raise EOFError("Incomplete request body")

            remaining -= len(chunk)
            preview.extend(chunk[: preview_bytes - len(preview)])
    finally:
        connection.settimeout(timeout)

    return RequestBodyPreview(bytes(preview), length > preview_bytes)
