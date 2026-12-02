"""Загрузка и валидация prototypes.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from backend.bridge.reader import default_script_output
from backend.factorio_data.models import PrototypeData

SUPPORTED_VERSION = 1


class PrototypesError(Exception):
    """Файл прототипов отсутствует, повреждён или неподдерживаемой версии."""


def default_prototypes_path() -> Path:
    return default_script_output() / "prototypes.json"


def parse_prototypes(payload: Any) -> PrototypeData:
    if not isinstance(payload, dict):
        raise PrototypesError("prototypes.json: очікується JSON-об'єкт")
    try:
        data = PrototypeData.model_validate(payload)
    except ValidationError as exc:
        raise PrototypesError(f"prototypes.json: невалідні дані ({exc.error_count()} помилок): {exc}") from exc
    if data.version != SUPPORTED_VERSION:
        raise PrototypesError(f"prototypes.json: непідтримувана версія {data.version}, потрібна {SUPPORTED_VERSION}")
    return data


def load_prototypes(path: Path | str | None = None) -> PrototypeData:
    target = Path(path) if path is not None else default_prototypes_path()
    try:
        text = target.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise PrototypesError(f"файл прототипів не знайдено: {target}") from exc
    except OSError as exc:
        raise PrototypesError(f"не вдалося прочитати {target}: {exc}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PrototypesError(f"prototypes.json: некоректний JSON: {exc}") from exc
    return parse_prototypes(payload)
