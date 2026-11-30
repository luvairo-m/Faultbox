"""Аргументы команды check."""

from __future__ import annotations

import argparse
from pathlib import Path


def configure_check_parser(parser: argparse.ArgumentParser) -> None:
    """Добавить путь к проверяемому сценарию."""
    parser.add_argument("scenario", type=Path, help="Path to the TOML scenario.")
