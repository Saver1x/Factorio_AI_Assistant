"""Инкрементальное чтение журналов моста: script-output/factorio_ai/*.jsonl.

Читатель запоминает смещение в каждом файле и на каждом poll() отдаёт только новые полные строки.
Неполная последняя строка (мод ещё пишет) не потребляется до появления перевода строки.
Битые строки и неизвестные события пропускаются и считаются в skipped — один мусор не останавливает мост.
Если файл стал короче запомненного смещения (игра перезаписала или усекла файл), чтение начинается с начала.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from backend.bridge.events import ChatRequest, SnapshotDelta, event_adapter

log = logging.getLogger(__name__)

JOURNALS = ("requests.jsonl", "snapshots.jsonl")
BridgeEventT = ChatRequest | SnapshotDelta


def default_script_output() -> Path:
    """Папка factorio_ai внутри script-output Factorio на Windows: %APPDATA%\\Factorio\\script-output."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "Factorio" / "script-output" / "factorio_ai"


@dataclass
class JournalReader:
    """Читает журналы из каталога моста и возвращает только новые события."""

    root: Path
    offsets: dict[str, int] = field(default_factory=dict)
    skipped: int = 0

    def poll(self) -> list[BridgeEventT]:
        events: list[BridgeEventT] = []
        for name in JOURNALS:
            events.extend(self._read(self.root / name, name))
        return events

    def _read(self, path: Path, name: str) -> list[BridgeEventT]:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("bridge: не можу відкрити %s: %s", path, exc)
            return []

        offset = self.offsets.get(name, 0)
        if size < offset:
            log.info("bridge: %s стиснуто або перезаписано, читаю з початку", name)
            offset = 0

        if size == offset:
            self.offsets[name] = offset
            return []

        try:
            with path.open("rb") as fh:
                fh.seek(offset)
                chunk = fh.read(size - offset)
        except OSError as exc:
            log.warning("bridge: читання %s: %s", path, exc)
            return []

        # Беремо лише повні рядки; хвіст без \n лишаємо на наступний poll().
        last_newline = chunk.rfind(b"\n")
        if last_newline == -1:
            self.offsets[name] = offset
            return []
        complete = chunk[: last_newline + 1]
        self.offsets[name] = offset + len(complete)

        events: list[BridgeEventT] = []
        for raw in complete.split(b"\n"):
            line = raw.strip()
            if not line:
                continue
            event = self._parse(line)
            if event is not None:
                events.append(event)
        return events

    def _parse(self, line: bytes) -> BridgeEventT | None:
        try:
            payload = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.skipped += 1
            log.warning("bridge: битий JSON пропущено")
            return None
        try:
            return event_adapter.validate_python(payload)
        except ValidationError:
            self.skipped += 1
            log.warning("bridge: невідома або неповна подія пропущена")
            return None
