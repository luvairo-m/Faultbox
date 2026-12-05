"""Запуск локального HTTP-сервера в тестах."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from threading import Thread

from faultbox.engine import ScenarioEngine
from faultbox.scenario import load_scenario
from faultbox.server import create_server


def serve_scenario(scenario_path: Path, *, verbose: bool = False) -> AbstractContextManager[int]:
    """Загрузить сценарий для нового тестового сервера."""
    return serve_engine(ScenarioEngine(load_scenario(scenario_path)), verbose=verbose)


@contextmanager
def serve_engine(engine: ScenarioEngine, *, verbose: bool = False) -> Iterator[int]:
    """Запустить сервер с подготовленным движком и вернуть назначенный порт."""
    with create_server(0, engine, verbose=verbose) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()

        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()
