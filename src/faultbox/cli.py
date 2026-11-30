"""Точка входа командной строки Faultbox."""

from __future__ import annotations

import argparse
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from faultbox.commands.check import check_scenario
from faultbox.commands.reset import reset_state
from faultbox.commands.run import run_scenario
from faultbox.server import HOST


DEFAULT_PORT = 8080


def main() -> int:
    """Разобрать аргументы и запустить выбранную команду."""
    parser = _build_parser()
    arguments = parser.parse_args()

    if arguments.command == "check":
        return check_scenario(arguments.scenario)

    if arguments.command == "run":
        return run_scenario(arguments.scenario, arguments.port)

    if arguments.command == "reset":
        return reset_state(arguments.server, arguments.test_case)

    parser.print_help()

    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="faultbox",
        description="Simulate external HTTP APIs using TOML scenarios.",
    )
    subparsers = parser.add_subparsers(dest="command")

    _configure_check_parser(subparsers.add_parser("check", help="Validate a TOML scenario."))
    _configure_run_parser(subparsers.add_parser("run", help="Start the local HTTP server."))
    _configure_reset_parser(subparsers.add_parser("reset", help="Reset a running server's state."))

    return parser


def _configure_check_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("scenario", type=Path, help="Path to the TOML scenario.")


def _configure_run_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("scenario", type=Path, help="Path to the TOML scenario.")
    parser.add_argument(
        "--port", type=_parse_port, default=DEFAULT_PORT, help="Port (default: %(default)s)."
    )


def _configure_reset_parser(parser: argparse.ArgumentParser) -> None:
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


def _parse_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from error

    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be between 1 and 65535")

    return port
