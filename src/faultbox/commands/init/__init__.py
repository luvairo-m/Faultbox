"""Команда создания сценария по шаблону."""

from faultbox.commands.init.args import configure_init_parser
from faultbox.commands.init.init import init_scenario


__all__ = ["configure_init_parser", "init_scenario"]
