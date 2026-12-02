"""AssistantService: единый цикл ассистента.

Шаг `step()`: читает журналы моста → обновляет WorldModel → отвечает на запросы `/ai` через
AIRouter.chat_with_tools (ответ режется на части под чат) → шлёт проактивные подсказки.
Ответы уходят в игру через RCON; если связи нет, они ждут в ограниченной очереди и уходят при первой
возможности. Запросы, оставшиеся в журнале от прошлого запуска, по умолчанию не отвечаются (иначе при
каждом старте приложение отвечало бы на давние вопросы): `answer_backlog=True` меняет это.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from backend.agent.builder import Builder, register_build_tools
from backend.agent.proactive import ProactiveMonitor
from backend.ai.base import AIError
from backend.ai.models import Message
from backend.ai.router import AIRouter
from backend.ai.tools import SYSTEM_PROMPT, ToolRegistry, build_world_tools
from backend.bridge.events import ChatRequest, SnapshotDelta
from backend.bridge.rcon import RconError
from backend.bridge.reader import JournalReader
from backend.factorio_data.models import PrototypeData
from backend.world.world_model import WorldModel

log = logging.getLogger(__name__)

ASSISTANT_PROMPT = (
    SYSTEM_PROMPT
    + " Строить можно только инструментами place_ghost и set_recipe, и только по просьбе игрока; призраки игрок "
    "достраивает сам. Говори о постройке как о выполненной только если инструмент вернул ok=true; если "
    "delivered=false — связи с игрой нет, и постройка не размещена."
)

DEFAULT_REPLY_LIMIT = 220  # символов в одной строке чата
DEFAULT_MAX_PARTS = 6
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class Sender(Protocol):
    def reply(self, text: str) -> None: ...


def _pack(text: str, limit: int) -> list[str]:
    """Жадная упаковка слов в строки не длиннее limit; абзацы начинаются с новой строки."""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split()
        current = ""
        for word in words:
            while len(word) > limit:  # слово длиннее строки — режем жёстко
                if current:
                    lines.append(current)
                    current = ""
                lines.append(word[:limit])
                word = word[limit:]
            candidate = f"{current} {word}" if current else word
            if len(candidate) <= limit:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


def split_reply(text: str, limit: int = DEFAULT_REPLY_LIMIT, max_parts: int = DEFAULT_MAX_PARTS) -> list[str]:
    """Режет ответ на строки чата (≤ limit символов). Если частей больше одной, они нумеруются «(i/n) »;
    сверх max_parts ответ обрезается с «…». Управляющие символы удаляются."""
    if limit < 20 or max_parts < 1:
        raise ValueError("limit должен быть не меньше 20, max_parts — не меньше 1")
    text = _CONTROL.sub("", text or "").replace("\r", "")
    single = _pack(text, limit)
    if len(single) <= 1:
        return single
    prefix = len(f"({max_parts}/{max_parts}) ")
    parts = _pack(text, limit - prefix)
    truncated = len(parts) > max_parts
    parts = parts[:max_parts]
    if truncated:
        last = parts[-1]
        parts[-1] = (last[: limit - prefix - 1] if len(last) >= limit - prefix else last) + "…"
    total = len(parts)
    return [f"({i}/{total}) {part}" for i, part in enumerate(parts, start=1)]


@dataclass
class StepResult:
    deltas: int = 0
    requests: int = 0
    replies: int = 0  # строк чата, доставленных в игру
    proactive: int = 0  # проактивных сообщений поставлено в очередь
    skipped_backlog: int = 0
    errors: list[str] = field(default_factory=list)


class AssistantService:
    def __init__(
        self,
        *,
        journal_dir: Path | str,
        router: AIRouter,
        rcon: Sender | None = None,
        data: PrototypeData | None = None,
        world: WorldModel | None = None,
        monitor: ProactiveMonitor | None = None,
        proactive: bool = True,
        builder: Builder | None = None,
        allow_build: bool = True,
        max_build_actions: int = 20,
        answer_backlog: bool = False,
        reply_limit: int = DEFAULT_REPLY_LIMIT,
        max_reply_parts: int = DEFAULT_MAX_PARTS,
        history_turns: int = 4,
        max_tokens: int = 700,
        max_tool_steps: int = 6,
        outbox_limit: int = 50,
        system_prompt: str = ASSISTANT_PROMPT,
    ) -> None:
        self.reader = JournalReader(Path(journal_dir))
        self.router = router
        self.rcon = rcon
        self.data = data
        self.world = world or WorldModel()
        self.monitor = monitor if monitor is not None else (ProactiveMonitor(self.world, data) if proactive else None)
        self.answer_backlog = answer_backlog
        self.reply_limit = reply_limit
        self.max_reply_parts = max_reply_parts
        self.history_turns = history_turns
        self.max_tokens = max_tokens
        self.max_tool_steps = max_tool_steps
        self.system_prompt = system_prompt
        self.last_blueprint: str | None = None  # blueprint недоставленных призраков, ждёт ручного импорта

        self.registry: ToolRegistry = build_world_tools(self.world, data)
        self.builder = builder if builder is not None else Builder(rcon if hasattr(rcon, "execute") else None)  # type: ignore[arg-type]
        self._guard = register_build_tools(self.registry, self.builder, max_actions=max_build_actions) if allow_build else None

        self._outbox: deque[str] = deque(maxlen=outbox_limit)
        self._history: dict[str, deque[Message]] = {}
        self._primed = False

    # --- один шаг цикла ---------------------------------------------------------------------------

    def step(self) -> StepResult:
        result = StepResult()
        self._flush(result)

        events = self.reader.poll()
        requests: list[ChatRequest] = []
        for event in events:
            if isinstance(event, SnapshotDelta):
                self.world.apply(event)
                result.deltas += 1
            elif isinstance(event, ChatRequest):
                requests.append(event)

        if not self._primed:
            self._primed = True
            if not self.answer_backlog:
                result.skipped_backlog = len(requests)
                requests = []

        for request in requests:
            self._handle(request, result)

        if self.monitor is not None:
            for notice in self.monitor.poll():
                self._say(notice.text, result)
                result.proactive += 1
        return result

    def serve(self, stop: threading.Event | None = None, interval: float = 1.0) -> None:
        """Блокирующий цикл; останавливается по `stop.set()`. Ошибка шага не роняет цикл."""
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.step()
            except Exception:
                log.exception("ошибка шага AssistantService")
            stop.wait(interval)

    # --- запросы игрока --------------------------------------------------------------------------------

    def _handle(self, request: ChatRequest, result: StepResult) -> None:
        result.requests += 1
        try:
            text = self._answer(request)
        except AIError as exc:
            text = f"ИИ сейчас недоступен: {str(exc)[:160]}"
            log.warning("запрос %s: %s", request.id, exc)
        except Exception:
            log.exception("запрос %s: внутренняя ошибка", request.id)
            text = "Внутренняя ошибка ассистента, подробности в журнале приложения."
        self._say(text, result)

    def _context(self, request: ChatRequest) -> str:
        position = self.world.players.get(request.player)
        where = f"; позиция x={position.x:.0f}, y={position.y:.0f}, поверхность {position.surface}" if position else ""
        return f"[Игрок {request.player or 'консоль'}{where}] {request.text}"

    def _answer(self, request: ChatRequest) -> str:
        if self._guard is not None:
            self._guard.reset()
        history = self._history.setdefault(request.player, deque(maxlen=self.history_turns * 2))
        messages = [Message.system(self.system_prompt), *history, Message.user(self._context(request))]
        run = self.router.chat_with_tools(messages, self.registry, max_steps=self.max_tool_steps, max_tokens=self.max_tokens)

        reply = run.response.text.strip() or "Не удалось сформулировать ответ."
        history.append(Message.user(request.text))
        history.append(Message.assistant(reply))

        if self.builder.undelivered:
            self.last_blueprint = self.builder.fallback_blueprint(label="Wingman")
            self.builder.clear_undelivered()
            reply += " (Нет связи с игрой: призраки не размещены, blueprint для ручного импорта сохранён в приложении.)"
        return reply

    # --- доставка в игру -----------------------------------------------------------------------------------

    def _say(self, text: str, result: StepResult) -> None:
        self._outbox.extend(split_reply(text, self.reply_limit, self.max_reply_parts))
        self._flush(result)

    def _flush(self, result: StepResult) -> None:
        if self.rcon is None:
            return
        while self._outbox:
            try:
                self.rcon.reply(self._outbox[0])
            except RconError as exc:
                close = getattr(self.rcon, "close", None)
                if callable(close):
                    close()  # следующая попытка переподключится
                result.errors.append(f"RCON: {exc}")
                return
            self._outbox.popleft()
            result.replies += 1

    @property
    def pending_replies(self) -> int:
        return len(self._outbox)
