"""Аргументы команды init."""

from __future__ import annotations

import argparse

from faultbox.commands.init.init import TEMPLATES


def configure_init_parser(parser: argparse.ArgumentParser) -> None:
    """Добавить выбор шаблона сценария."""
    parser.add_argument("template", choices=tuple(TEMPLATES), help="Scenario template to create.")
