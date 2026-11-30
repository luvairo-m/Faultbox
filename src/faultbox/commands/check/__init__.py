"""Команда проверки сценария."""

from faultbox.commands.check.args import configure_check_parser
from faultbox.commands.check.check import check_scenario


__all__ = ["check_scenario", "configure_check_parser"]
