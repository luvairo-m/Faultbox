"""Точка входа командной строки Faultbox."""

from __future__ import annotations

import argparse

from faultbox.commands.check import check_scenario, configure_check_parser
from faultbox.commands.reset import configure_reset_parser, reset_state
from faultbox.commands.run import configure_run_parser, run_scenario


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

    configure_check_parser(subparsers.add_parser("check", help="Validate a TOML scenario."))
    configure_run_parser(subparsers.add_parser("run", help="Start the local HTTP server."))
    configure_reset_parser(subparsers.add_parser("reset", help="Reset a running server's state."))

    return parser
