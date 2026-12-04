"""Запуск локального HTTP-сервера для команды run."""

from __future__ import annotations

import errno
import signal
import sys
from pathlib import Path
from threading import current_thread, main_thread

from faultbox.engine import ScenarioEngine
from faultbox.scenario import ScenarioError, load_scenario
from faultbox.server import HOST, create_server


def run_scenario(path: Path, port: int, *, host: str = HOST, verbose: bool = False) -> int:
    """Проверить сценарий и запустить сервер до остановки."""
    try:
        scenario = load_scenario(path)
    except ScenarioError as error:
        print(f"faultbox: {error}", file=sys.stderr)
        return 1

    return _serve_locally(port, ScenarioEngine(scenario), host=host, verbose=verbose)


def _serve_locally(port: int, engine: ScenarioEngine, *, host: str, verbose: bool) -> int:
    try:
        server = create_server(port, engine, host=host, verbose=verbose)
    except OSError as error:
        detail = "port is already in use" if error.errno == errno.EADDRINUSE else str(error)
        print(f"faultbox: cannot listen on {host}:{port}: {detail}", file=sys.stderr)
        return 1

    previous_sigint = None
    try:
        with server:
            if current_thread() is main_thread():
                previous_sigint = signal.signal(signal.SIGINT, server.request_interrupt)

            print(f"Listening on http://{server.server_address[0]}:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # Повторный Ctrl+C не должен прервать закрытие сервера.
        if previous_sigint is not None:
            signal.signal(signal.SIGINT, previous_sigint)

    return 0
