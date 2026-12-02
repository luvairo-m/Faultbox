"""Аргументы команды verify."""

from __future__ import annotations

import argparse

from faultbox.commands.control import configure_server_argument


def configure_verify_parser(parser: argparse.ArgumentParser) -> None:
    """Добавить маршрут, ожидаемое число назначений и фильтр по группе."""
    parser.add_argument("--route", required=True, metavar="ID", help="Route ID to check.")
    parser.add_argument(
        "--count",
        required=True,
        type=_parse_count,
        metavar="N",
        help="Expected number of assignments (non-negative integer).",
    )
    parser.add_argument("--test-case", metavar="ID", help="Count only this test group.")
    configure_server_argument(parser)


def _parse_count(value: str) -> int:
    message = "expected a non-negative integer"

    try:
        count = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(message) from error

    if count < 0:
        raise argparse.ArgumentTypeError(message)

    return count
