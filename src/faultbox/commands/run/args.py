"""Аргументы команды run."""

from __future__ import annotations

import argparse
from pathlib import Path

from faultbox.server import DEFAULT_PORT


def configure_run_parser(parser: argparse.ArgumentParser) -> None:
    """Добавить путь к сценарию и порт сервера."""
    parser.add_argument("scenario", type=Path, help="Path to the TOML scenario.")
    parser.add_argument(
        "--port", type=_parse_port, default=DEFAULT_PORT, help="Port (default: %(default)s)."
    )


def _parse_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from error

    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be between 1 and 65535")

    return port
