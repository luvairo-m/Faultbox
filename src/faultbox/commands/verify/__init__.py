"""Команда проверки числа назначений маршрута."""

from faultbox.commands.verify.args import configure_verify_parser
from faultbox.commands.verify.verify import verify_count


__all__ = ["configure_verify_parser", "verify_count"]
