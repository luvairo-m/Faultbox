"""Общие параметры и HTTP-запросы команд управления."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPResponse
from urllib.parse import SplitResult, urlsplit

from faultbox.constants import DEFAULT_PORT, HOST


def configure_server_argument(parser: argparse.ArgumentParser) -> None:
    """Добавить общий параметр адреса сервера."""
    parser.add_argument(
        "--server",
        type=_parse_server,
        default=f"http://{HOST}:{DEFAULT_PORT}",
        metavar="URL",
        help="Base HTTP URL of the running Faultbox server (default: %(default)s).",
    )


def _parse_server(value: str) -> SplitResult:
    message = "expected an HTTP server URL, e.g. http://127.0.0.1:8080"

    try:
        server = urlsplit(value)
        port = server.port
    except ValueError as error:
        raise argparse.ArgumentTypeError(message) from error

    if (
        server.scheme != "http"
        or not server.hostname
        or server.username is not None
        or server.path not in ("", "/")
        or "?" in value
        or "#" in value
        or port == 0
        or any(ord(char) <= 32 or char == "\x7f" for char in value)
    ):
        raise argparse.ArgumentTypeError(message)

    return server


@contextmanager
def post_control(
    server: SplitResult, path: str, payload: dict[str, str]
) -> Iterator[HTTPResponse]:
    """Отправить управляющий JSON и закрыть соединение после чтения ответа."""
    body = json.dumps(payload).encode("utf-8")

    with closing(HTTPConnection(server.netloc, timeout=2.0)) as connection:
        connection.request("POST", path, body=body, headers={"Content-Type": "application/json"})

        with connection.getresponse() as response:
            yield response
