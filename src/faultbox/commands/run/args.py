"""Аргументы команды run."""

from __future__ import annotations

import argparse
from pathlib import Path

from faultbox.server import DEFAULT_PORT, HOST


def configure_run_parser(parser: argparse.ArgumentParser) -> None:
    """Добавить путь к сценарию и параметры запуска."""
    parser.add_argument("scenario", type=Path, help="Path to the TOML scenario.")
    parser.add_argument(
        "--host", type=_parse_host, default=HOST, help="IPv4 bind address (default: %(default)s)."
    )
    parser.add_argument(
        "--port",
        type=_parse_port,
        default=DEFAULT_PORT,
        help="Port from 1 to 65535 (default: %(default)s).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Log request headers, query parameters and body previews.",
    )


def _parse_host(value: str) -> str:
    host = value.strip()

    if not host:
        raise argparse.ArgumentTypeError("expected a non-empty address")

    return host


def _parse_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from error

    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be between 1 and 65535")

    return port
