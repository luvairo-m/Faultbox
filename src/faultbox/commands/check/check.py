"""Проверка сценария для команды check."""

from __future__ import annotations

import sys
from pathlib import Path

from faultbox.scenario import ScenarioError, load_scenario


def check_scenario(path: Path) -> int:
    """Проверить сценарий и вывести результат в терминал."""
    try:
        load_scenario(path)
    except ScenarioError as error:
        print(f"faultbox: {error}", file=sys.stderr)
        return 1

    print(f"Scenario is valid: {path}")

    return 0
