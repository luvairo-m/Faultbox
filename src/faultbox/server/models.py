"""Модели данных HTTP-сервера."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RequestBodyPreview:
    """Сохранённое начало тела запроса для диагностики."""

    data: bytes
    truncated: bool
