"""Создание файлов сценария по шаблону."""

from __future__ import annotations

import sys
from contextlib import ExitStack
from errno import EEXIST, ENOTEMPTY
from pathlib import Path


RETRY_SCENARIO = """\
[[routes]]
id = "payments"
method = "POST"
path = "/payments"

[[routes.steps]]
status = 500
body = "Temporary failure"
repeat = 2

[[routes.steps]]
status = 200
body_file = "responses/payment.json"
headers = { "Content-Type" = "application/json; charset=utf-8" }
"""
PAYMENT_RESPONSE = '{"payment_id":"payment-001","status":"accepted"}\n'

TIMEOUT_SCENARIO = """\
[[routes]]
id = "timeout"
method = "GET"
path = "/slow"

[[routes.steps]]
status = 200
body = "Delayed response"
delay_ms = 3000
"""

RATE_LIMIT_SCENARIO = """\
[[routes]]
id = "rate-limit"
method = "GET"
path = "/items"

[[routes.steps]]
status = 429
body = "Too many requests"
headers = { "Retry-After" = "1" }

[[routes.steps]]
status = 200
body = '{"items":[]}'
headers = { "Content-Type" = "application/json; charset=utf-8" }
"""

TEMPLATES = {
    "retry": {"scenario.toml": RETRY_SCENARIO, "responses/payment.json": PAYMENT_RESPONSE},
    "timeout": {"scenario.toml": TIMEOUT_SCENARIO},
    "rate-limit": {"scenario.toml": RATE_LIMIT_SCENARIO},
}


def init_scenario(template: str) -> int:
    """Создать выбранный шаблон в текущем каталоге и сообщить результат."""
    files = TEMPLATES[template]

    try:
        _write_scenario_files(Path.cwd().resolve(), files)
    except OSError as error:
        print(f"faultbox: cannot create {template} scenario: {error}", file=sys.stderr)
        return 1

    print(f"Created {' and '.join(files)}.")

    return 0


def _write_scenario_files(directory: Path, files: dict[str, str]) -> None:
    paths = {directory / name: content for name, content in files.items()}
    subdirectories = {path.parent for path in paths if path.parent != directory}

    for folder in subdirectories:
        if folder.is_symlink() or folder.resolve() != folder:
            raise FileExistsError(f"expected a local directory: {folder}")

    for path in paths:
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"already exists: {path}")

    with ExitStack() as rollback:
        for folder in subdirectories:
            try:
                folder.mkdir()
            except FileExistsError as error:
                if not folder.is_dir():
                    raise FileExistsError(f"expected a directory: {folder}") from error
            else:
                rollback.callback(_remove_empty_directory, folder)

        # В списке шаблонов сценарий указан первым, но записывается после файлов ответов.
        for path, content in reversed(paths.items()):
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                rollback.callback(path.unlink, missing_ok=True)
                stream.write(content)

        rollback.pop_all()


def _remove_empty_directory(directory: Path) -> None:
    """Удалить созданный каталог, если в нём не появились другие файлы."""
    try:
        directory.rmdir()
    except OSError as error:
        if error.errno not in (EEXIST, ENOTEMPTY):
            raise
