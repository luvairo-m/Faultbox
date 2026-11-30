"""Аргументы команды reset."""

from __future__ import annotations

import argparse
from urllib.parse import SplitResult, urlsplit

from faultbox.server import DEFAULT_PORT, HOST


def configure_reset_parser(parser: argparse.ArgumentParser) -> None:
    """Добавить адрес сервера и фильтр по группе теста."""
    parser.add_argument(
        "--server",
        type=_parse_server,
        default=f"http://{HOST}:{DEFAULT_PORT}",
        metavar="URL",
        help="Server address (default: %(default)s).",
    )
    parser.add_argument("--test-case", metavar="ID", help="Reset only this test group.")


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
