"""Точка входа командной строки Faultbox."""

from __future__ import annotations

import argparse
import logging

from faultbox.commands.check import check_scenario, configure_check_parser
from faultbox.commands.init import configure_init_parser, init_scenario
from faultbox.commands.reset import configure_reset_parser, reset_state
from faultbox.commands.run import configure_run_parser, run_scenario
from faultbox.commands.verify import configure_verify_parser, verify_count


def main() -> int:
    """Разобрать аргументы и запустить выбранную команду."""
    parser = _build_parser()
    arguments = parser.parse_args()

    if arguments.command == "init":
        return init_scenario(arguments.template)

    if arguments.command == "check":
        return check_scenario(arguments.scenario)

    if arguments.command == "run":
        logging.basicConfig(level=logging.INFO, format="%(message)s")
        return run_scenario(
            arguments.scenario, arguments.port, host=arguments.host, verbose=arguments.verbose
        )

    if arguments.command == "reset":
        return reset_state(arguments.server, arguments.test_case)

    if arguments.command == "verify":
        return verify_count(arguments.server, arguments.route, arguments.count, arguments.test_case)

    parser.print_help()

    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="faultbox",
        description="Simulate external HTTP APIs using TOML scenarios.",
    )
    subparsers = parser.add_subparsers(dest="command")

    configure_init_parser(subparsers.add_parser("init", help="Create a scenario from a template."))
    configure_check_parser(subparsers.add_parser("check", help="Validate a TOML scenario."))
    configure_run_parser(subparsers.add_parser("run", help="Start the local HTTP server."))
    configure_reset_parser(subparsers.add_parser("reset", help="Reset a running server's state."))
    configure_verify_parser(subparsers.add_parser("verify", help="Check a route's assignment count."))

    return parser
