"""Единый интерфейс провайдера ИИ и иерархия ошибок."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Sequence

from backend.ai.models import AIResponse, Message, ToolDefinition


class AIError(Exception):
    """Базовая ошибка слоя ИИ."""


class ProviderUnavailable(AIError):
    """Нет связи, таймаут, 429 или 5xx — можно пробовать другого провайдера."""


class ProviderAuthError(AIError):
    """Неверный или отсутствующий ключ (401/403)."""


class ProviderResponseError(AIError):
    """Ответ провайдера неверен: 400/404, битый JSON, пустой ответ, некорректные аргументы инструмента."""


class NoProviderAvailable(AIError):
    """Для выбранного режима нет ни одного допустимого провайдера (например, мало VRAM в local_only)."""


class AllProvidersFailed(AIError):
    """Все допустимые провайдеры отказали. `errors` — пары (провайдер, причина)."""

    def __init__(self, errors: list[tuple[str, str]]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"{name}: {reason}" for name, reason in errors) or "нет провайдеров")


class AIProvider(ABC):
    """Провайдер модели. Синхронный: вызывается из потока (FastAPI запускает sync-обработчики в пуле)."""

    name: str
    model: str
    is_local: bool = False

    @abstractmethod
    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition] | None = None,
        *,
        max_tokens: int = 1024,
        temperature: float | None = None,
    ) -> AIResponse:
        """Один запрос к модели. Ошибки — только подклассы AIError."""

    def is_loaded(self) -> bool:
        """Загружена ли модель в память прямо сейчас (актуально для локальных)."""
        return False

    def unload(self) -> None:
        """Выгрузить модель из памяти (локальные провайдеры)."""

    def close(self) -> None:
        """Освободить ресурсы (HTTP-клиент)."""
