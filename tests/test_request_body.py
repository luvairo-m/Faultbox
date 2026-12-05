from http import HTTPStatus
from io import BytesIO
from socket import socket
from unittest.mock import Mock

import pytest

from faultbox.server.request_body import RequestBodyError, read_request_body


def test_read_request_body_stops_at_deadline_with_bytes_still_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = BytesIO(b"ab")
    connection = Mock(spec=socket)
    timeout = 1.0
    now = 0.0

    def read_chunk(size: int) -> bytes:
        nonlocal now
        chunk = stream.read(min(size, 1))
        # Дедлайн истекает после первого байта, пока второй уже доступен для чтения.
        now = timeout
        return chunk

    monkeypatch.setattr(stream, "read1", read_chunk)
    monkeypatch.setattr("faultbox.server.request_body.monotonic", lambda: now)

    with pytest.raises(RequestBodyError) as error:
        read_request_body(stream, connection, length=2, timeout=timeout, preview_bytes=2)

    assert error.value.status == HTTPStatus.REQUEST_TIMEOUT
    assert stream.read() == b"b"
