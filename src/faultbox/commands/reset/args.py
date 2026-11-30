"""Аргументы команды reset."""

from __future__ import annotations

import argparse

from faultbox.commands.control import configure_server_argument


def configure_reset_parser(parser: argparse.ArgumentParser) -> None:
    """Добавить адрес сервера и фильтр по группе теста."""
    configure_server_argument(parser)
    parser.add_argument("--test-case", metavar="ID", help="Reset only this test group.")
