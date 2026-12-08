"""Управление соединениями, задержками и остановкой сервера."""

from __future__ import annotations

import sys
from contextlib import suppress
from http.server import ThreadingHTTPServer
from socket import SHUT_RDWR, socket
from threading import TIMEOUT_MAX, Event, Lock
from types import FrameType

from faultbox.constants import HOST
from faultbox.engine import ScenarioEngine
from faultbox.server.handler import _ScenarioHandler


class _LocalHTTPServer(ThreadingHTTPServer):
    server_address: tuple[str, int]
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = False # Потоки сервера делаем foreground, чтобы процесс Python не завершился без них.
    block_on_close = True

    def __init__(self, host: str, port: int, engine: ScenarioEngine, *, verbose: bool) -> None:
        self.engine = engine
        self.verbose = verbose
        self._stopping = Event() # Сигнал остановки сервера. Также используем его для поддержки timeout у сценария.
        self._interrupt_requested = False
        self._connections: set[socket] = set()
        self._connections_lock = Lock()
        super().__init__((host, port), _ScenarioHandler)

    def get_request(self) -> tuple[socket, tuple[str, int]]:
        connection, address = super().get_request()

        with self._connections_lock:
            self._connections.add(connection)

        return connection, address

    # Базовый тип учитывает UDP. Этот сервер принимает только TCP-сокеты.
    def close_request(self, request: socket) -> None:  # type: ignore[override]
        with self._connections_lock:
            self._connections.discard(request)

        super().close_request(request)

    def request_interrupt(self, signum: int, frame: FrameType | None) -> None:
        # Откладываем Ctrl+C до завершения запуска потока.
        self._interrupt_requested = True

    def service_actions(self) -> None:
        if self._interrupt_requested:
            raise KeyboardInterrupt

    def delay_interrupted(self, delay_ms: int) -> bool:
        while delay_ms > 0:
            interval_ms = min(delay_ms, int(TIMEOUT_MAX) * 1000)

            if self._stopping.wait(interval_ms / 1000):
                return True

            # Задержка из TOML может превышать предел тайм-аута Event.wait.
            delay_ms -= interval_ms

        return False

    def server_close(self) -> None:
        self._stopping.set()

        with self._connections_lock:
            for connection in self._connections:
                # shutdown() может вернуть ошибку, если клиент уже отключился.
                with suppress(OSError):
                    connection.shutdown(SHUT_RDWR)

        super().server_close()


def create_server(
    port: int, engine: ScenarioEngine, *, host: str = HOST, verbose: bool = False
) -> _LocalHTTPServer:
    """Открыть HTTP-сокет. Его закрывает вызывающий код."""
    return _LocalHTTPServer(host, port, engine, verbose=verbose)
