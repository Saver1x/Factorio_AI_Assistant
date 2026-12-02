"""AIRouter: выбор провайдера по режиму (local_only / cloud_only / hybrid) и контролю VRAM.

hybrid: локальная модель, если она уже в памяти или свободно `required + reserve_mb` VRAM; при нехватке
памяти или ошибке локальной модели — облако по порядку (при ошибке одного облака — следующее).
Если локальная модель загружена, а свободной VRAM осталось меньше `critical_free_mb` (Factorio просит
память), модель выгружается (Ollama keep_alive=0), и запрос идёт в облако.
local_only при нехватке VRAM не рискует OOM, а отвечает NoProviderAvailable.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Sequence

from backend.ai.base import (
    AIError,
    AIProvider,
    AllProvidersFailed,
    NoProviderAvailable,
)
from backend.ai.models import AIResponse, Message, RoutingMode, ToolDefinition
from backend.ai.tools import ToolRegistry
from backend.hardware.vram import DEFAULT_RESERVE_MB, VramMonitor

log = logging.getLogger(__name__)

DEFAULT_CRITICAL_FREE_MB = 600


@dataclass
class RouteTrace:
    """Что произошло при последнем запросе: кто ответил, кого пропустили и почему, какие были ошибки."""

    mode: RoutingMode
    provider: str | None = None
    model: str | None = None
    skipped: list[tuple[str, str]] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)

    @property
    def used_fallback(self) -> bool:
        return bool(self.skipped or self.errors)


@dataclass
class ToolRun:
    response: AIResponse
    messages: list[Message]  # полный диалог, включая вызовы и результаты инструментов
    steps: int  # число запросов к модели


class AIRouter:
    def __init__(
        self,
        *,
        local: AIProvider | None = None,
        cloud: Sequence[AIProvider] = (),
        mode: RoutingMode = RoutingMode.HYBRID,
        vram: VramMonitor | None = None,
        local_vram_mb: int | None = None,
        reserve_mb: int = DEFAULT_RESERVE_MB,
        critical_free_mb: int = DEFAULT_CRITICAL_FREE_MB,
        unknown_vram_ok: bool = False,
    ) -> None:
        self.local = local
        self.cloud = list(cloud)
        self.mode = RoutingMode(mode)
        self.vram = vram
        self.local_vram_mb = local_vram_mb
        self.reserve_mb = reserve_mb
        self.critical_free_mb = critical_free_mb
        self.unknown_vram_ok = unknown_vram_ok
        self.last_trace: RouteTrace | None = None

    # --- выбор провайдеров ----------------------------------------------------------------------

    def _required_vram_mb(self) -> int:
        if self.local_vram_mb is not None:
            return self.local_vram_mb
        return getattr(self.local, "required_vram_mb", None) or 0

    def _local_allowed(self, trace: RouteTrace) -> bool:
        local = self.local
        if local is None:
            trace.skipped.append(("local", "локальная модель не настроена"))
            return False
        if self.vram is None:
            return True

        info = self.vram.query()
        try:
            loaded = local.is_loaded()
        except AIError:
            loaded = False

        if loaded:
            if info.available and info.free_mb < self.critical_free_mb:
                try:
                    local.unload()
                except AIError as exc:
                    log.warning("не удалось выгрузить %s: %s", local.name, exc)
                trace.skipped.append((local.name, f"VRAM критична ({info.free_mb} МБ свободно), модель выгружена"))
                return False
            return True  # уже в памяти — новая загрузка не нужна

        required = self._required_vram_mb()
        if info.can_load(required, self.reserve_mb, unknown_ok=self.unknown_vram_ok):
            return True
        reason = info.error or f"свободно {info.free_mb} МБ, нужно {required} + резерв {self.reserve_mb}"
        trace.skipped.append((local.name, f"мало VRAM: {reason}"))
        return False

    def _candidates(self, trace: RouteTrace) -> list[AIProvider]:
        if self.mode is RoutingMode.LOCAL_ONLY:
            if self._local_allowed(trace):
                return [self.local]  # type: ignore[list-item]
            raise NoProviderAvailable("; ".join(f"{n}: {r}" for n, r in trace.skipped) or "нет локальной модели")
        if self.mode is RoutingMode.CLOUD_ONLY:
            if not self.cloud:
                raise NoProviderAvailable("облачные провайдеры не настроены")
            return list(self.cloud)
        candidates: list[AIProvider] = [self.local] if self._local_allowed(trace) else []  # type: ignore[list-item]
        candidates += self.cloud
        if not candidates:
            raise NoProviderAvailable(
                "; ".join(f"{n}: {r}" for n, r in trace.skipped) or "нет доступных провайдеров"
            )
        return candidates

    # --- запросы --------------------------------------------------------------------------------

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition] | None = None,
        *,
        max_tokens: int = 1024,
        temperature: float | None = None,
    ) -> AIResponse:
        trace = RouteTrace(mode=self.mode)
        self.last_trace = trace
        for provider in self._candidates(trace):
            try:
                response = provider.complete(messages, tools, max_tokens=max_tokens, temperature=temperature)
            except AIError as exc:
                trace.errors.append((provider.name, str(exc)))
                log.warning("провайдер %s отказал: %s", provider.name, exc)
                continue
            trace.provider, trace.model = provider.name, provider.model
            return response
        raise AllProvidersFailed(trace.errors)

    def chat_with_tools(
        self,
        messages: Sequence[Message],
        registry: ToolRegistry,
        *,
        max_steps: int = 6,
        max_tokens: int = 1024,
        temperature: float | None = None,
    ) -> ToolRun:
        """Цикл «модель → вызовы инструментов → результаты → модель» до ответа без вызовов."""
        transcript = list(messages)
        definitions = registry.definitions()
        for step in range(1, max_steps + 1):
            response = self.complete(transcript, definitions, max_tokens=max_tokens, temperature=temperature)
            if not response.tool_calls:
                return ToolRun(response=response, messages=transcript, steps=step)
            transcript.append(Message.assistant(response.text, response.tool_calls))
            for call in response.tool_calls:
                transcript.append(Message.tool_result(call, registry.execute(call)))
        raise AIError(f"модель не завершила диалог за {max_steps} шагов инструментов")

    def close(self) -> None:
        for provider in ([self.local] if self.local else []) + self.cloud:
            provider.close()
