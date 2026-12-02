"""Автопостройщик: план постройки, кодировщик Blueprint-строк и отправка действий в игру через RCON.

Мод ставит только призраков и пометки на снос (игрок видит и может отменить), а не готовые постройки.
Если RCON недоступен, действие не теряется: для призраков и blueprint возвращается Blueprint-строка,
которую игрок импортирует вручную (CLAUDE.md, раздел 4: «Blueprint / Clipboard fallback»).
Разрушающие инструменты (`deconstruct`) в набор для ИИ не регистрируются.
"""

from __future__ import annotations

import base64
import json
import math
import re
import uuid
import zlib
from typing import Annotated, Any, Literal, Protocol, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from backend.ai.models import ToolDefinition
from backend.ai.tools import ToolError, ToolRegistry
from backend.bridge.rcon import RconError, command_fits, remote_call_command

Direction = Literal["north", "east", "south", "west"]
# В blueprint Factorio 2.0 направление — число 0..15 (16 направлений); сущности используют эти четыре.
BLUEPRINT_DIRECTION: dict[str, int] = {"north": 0, "east": 4, "south": 8, "west": 12}

MAX_AREA = 100.0
MAX_PLAN_ACTIONS = 100
MAX_BLUEPRINT_CHARS = 300_000  # совпадает с лимитом мода
MAX_DECOMPRESSED = 5_000_000
DEFAULT_CHUNK_CHARS = 2400
NAME_PATTERN = r"^[A-Za-z0-9_.\-]{1,100}$"
BLUEPRINT_PATTERN = r"^0[A-Za-z0-9+/=]+$"

Coord = Annotated[float, Field(allow_inf_nan=False, ge=-1_000_000, le=1_000_000)]


class BlueprintError(ValueError):
    """Blueprint-строка повреждена или слишком велика."""


# --- действия ----------------------------------------------------------------------------------------


class _Action(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlaceGhost(_Action):
    action: Literal["place_ghost"] = "place_ghost"
    name: str = Field(pattern=NAME_PATTERN)
    x: Coord
    y: Coord
    direction: Direction = "north"
    recipe: str | None = Field(default=None, pattern=NAME_PATTERN)
    surface: int = Field(default=1, ge=1)


class SetRecipe(_Action):
    action: Literal["set_recipe"] = "set_recipe"
    unit: int = Field(ge=0)
    recipe: str = Field(pattern=NAME_PATTERN)


class Area(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x1: Coord
    y1: Coord
    x2: Coord
    y2: Coord

    @model_validator(mode="after")
    def _limit_size(self) -> "Area":
        if abs(self.x2 - self.x1) > MAX_AREA or abs(self.y2 - self.y1) > MAX_AREA:
            raise ValueError(f"область больше {MAX_AREA:g} тайлов по стороне")
        return self


class Deconstruct(_Action):
    action: Literal["deconstruct"] = "deconstruct"
    unit: int | None = Field(default=None, ge=0)
    area: Area | None = None
    surface: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _exactly_one_target(self) -> "Deconstruct":
        if (self.unit is None) == (self.area is None):
            raise ValueError("укажите ровно одно: unit или area")
        return self


class PlaceBlueprint(_Action):
    action: Literal["place_blueprint"] = "place_blueprint"
    blueprint: str = Field(max_length=MAX_BLUEPRINT_CHARS)
    x: Coord
    y: Coord
    direction: Direction = "north"
    surface: int = Field(default=1, ge=1)

    @field_validator("blueprint")
    @classmethod
    def _looks_like_blueprint(cls, value: str) -> str:
        value = "".join(value.split())  # строку часто копируют с переносами
        if not re.match(BLUEPRINT_PATTERN, value):
            raise ValueError("не похоже на Blueprint-строку (должна начинаться с 0)")
        return value


BuildAction = Annotated[Union[PlaceGhost, SetRecipe, Deconstruct, PlaceBlueprint], Field(discriminator="action")]


class BuildPlan(BaseModel):
    actions: list[BuildAction] = Field(max_length=MAX_PLAN_ACTIONS)
    note: str = ""


# --- Blueprint-строки ----------------------------------------------------------------------------------


def factorio_version_number(major: int, minor: int, patch: int, build: int = 0) -> int:
    """Версия игры в виде 64-битного числа, как в поле `version` blueprint."""
    return (major << 48) | (minor << 32) | (patch << 16) | build


DEFAULT_BLUEPRINT_VERSION = factorio_version_number(2, 0, 0)


class BlueprintEntity(BaseModel):
    name: str = Field(pattern=NAME_PATTERN)
    x: Coord
    y: Coord
    direction: Direction = "north"
    recipe: str | None = Field(default=None, pattern=NAME_PATTERN)


def encode_blueprint_json(data: dict[str, Any]) -> str:
    """Blueprint-строка Factorio: '0' + base64(zlib(json))."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "0" + base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def decode_blueprint(text: str) -> dict[str, Any]:
    """Обратное преобразование; проверяет префикс, base64, размер распакованных данных и JSON."""
    text = "".join(text.split())
    if not text.startswith("0") or len(text) < 2:
        raise BlueprintError("Blueprint-строка должна начинаться с 0")
    try:
        packed = base64.b64decode(text[1:], validate=True)
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(packed, MAX_DECOMPRESSED)
        if decompressor.unconsumed_tail:
            raise BlueprintError("распакованный blueprint слишком велик")
        data = json.loads(raw.decode("utf-8"))
    except BlueprintError:
        raise
    except (ValueError, zlib.error) as exc:
        raise BlueprintError("Blueprint-строка повреждена") from exc
    if not isinstance(data, dict):
        raise BlueprintError("в Blueprint-строке ожидается JSON-объект")
    return data


def encode_blueprint(
    entities: Sequence[BlueprintEntity],
    *,
    label: str | None = None,
    version: int = DEFAULT_BLUEPRINT_VERSION,
) -> str:
    """Blueprint из списка сущностей. Координаты сдвигаются к началу (целочисленный сдвиг сохраняет
    чётность клеток), чтобы строка не зависела от места на карте."""
    if not entities:
        raise BlueprintError("в blueprint нет сущностей")
    origin_x = math.floor(min(e.x for e in entities))
    origin_y = math.floor(min(e.y for e in entities))
    items = []
    for number, entity in enumerate(entities, start=1):
        item: dict[str, Any] = {
            "entity_number": number,
            "name": entity.name,
            "position": {"x": entity.x - origin_x, "y": entity.y - origin_y},
        }
        if entity.direction != "north":
            item["direction"] = BLUEPRINT_DIRECTION[entity.direction]
        if entity.recipe:
            item["recipe"] = entity.recipe
        items.append(item)
    body: dict[str, Any] = {"item": "blueprint", "entities": items, "version": version}
    if label:
        body["label"] = label
    return encode_blueprint_json({"blueprint": body})


def ghosts_to_blueprint(ghosts: Sequence[PlaceGhost], *, label: str | None = None) -> str:
    return encode_blueprint(
        [BlueprintEntity(name=g.name, x=g.x, y=g.y, direction=g.direction, recipe=g.recipe) for g in ghosts],
        label=label,
    )


# --- результат и отправка ------------------------------------------------------------------------------


class BuildResult(BaseModel):
    action: str
    ok: bool  # игра приняла и выполнила действие
    delivered: bool  # команда дошла до игры (False — RCON недоступен)
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    blueprint: str | None = None  # fallback: строка для ручного импорта


class PlanResult(BaseModel):
    results: list[BuildResult]
    blueprint: str | None = None  # общий blueprint для всех недоставленных призраков плана

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results)

    @property
    def delivered(self) -> bool:
        return all(r.delivered for r in self.results)


class Executor(Protocol):
    def execute(self, action: dict[str, Any] | str) -> str: ...


def parse_game_reply(action: str, text: str) -> BuildResult:
    """Ответ мода: JSON {"ok":..., "error":...} либо строки "ok" / "error: ..."."""
    text = (text or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return BuildResult(action=action, ok=False, delivered=True, message="игра вернула некорректный ответ")
        details = {k: v for k, v in data.items() if k not in ("ok", "error")}
        return BuildResult(action=action, ok=bool(data.get("ok")), delivered=True, message=str(data.get("error", "")), details=details)
    if text == "ok":
        return BuildResult(action=action, ok=True, delivered=True)
    if text.startswith("error:"):
        return BuildResult(action=action, ok=False, delivered=True, message=text[6:].strip())
    return BuildResult(action=action, ok=False, delivered=True, message=f"неожиданный ответ игры: {text[:100]}")


class Builder:
    """Отправляет действия построщика в игру; без связи копит призраков для blueprint-fallback."""

    def __init__(self, rcon: Executor | None = None, *, chunk_chars: int = DEFAULT_CHUNK_CHARS) -> None:
        self.rcon = rcon
        self.chunk_chars = chunk_chars
        self.undelivered: list[PlaceGhost] = []

    # --- публичное API ---

    def apply(self, action: BuildAction) -> BuildResult:
        return self._apply(action, rcon_down=False)[0]

    def apply_plan(self, plan: BuildPlan) -> PlanResult:
        results: list[BuildResult] = []
        down = False
        before = len(self.undelivered)
        for action in plan.actions:
            result, down = self._apply(action, rcon_down=down)
            results.append(result)
        fresh = self.undelivered[before:]
        blueprint = ghosts_to_blueprint(fresh, label=plan.note or None) if fresh else None
        return PlanResult(results=results, blueprint=blueprint)

    def fallback_blueprint(self, label: str | None = None) -> str | None:
        """Один blueprint из всех призраков, которые не удалось доставить."""
        return ghosts_to_blueprint(self.undelivered, label=label) if self.undelivered else None

    def clear_undelivered(self) -> None:
        self.undelivered.clear()

    # --- внутреннее ---

    def _apply(self, action: BuildAction, *, rcon_down: bool) -> tuple[BuildResult, bool]:
        if self.rcon is None:
            return self._fallback(action, "RCON не настроен"), True
        if rcon_down:
            return self._fallback(action, "нет связи с RCON"), True
        try:
            if isinstance(action, PlaceBlueprint):
                return self._send_blueprint(action), False
            reply = self.rcon.execute(action.model_dump(exclude_none=True))
        except RconError as exc:
            close = getattr(self.rcon, "close", None)
            if callable(close):
                close()  # следующий вызов переподключится
            return self._fallback(action, str(exc)), True
        return parse_game_reply(action.action, reply), False

    def _send_blueprint(self, action: PlaceBlueprint) -> BuildResult:
        assert self.rcon is not None
        base = {"action": "place_blueprint", "x": action.x, "y": action.y, "direction": action.direction, "surface": action.surface}
        chunks = self._split(action.blueprint, base)
        session = uuid.uuid4().hex[:16]
        result = BuildResult(action="place_blueprint", ok=False, delivered=True)
        for index, chunk in enumerate(chunks, start=1):
            payload = {**base, "blueprint": chunk}
            if len(chunks) > 1:
                payload.update(session=session, part=index, parts=len(chunks))
            result = parse_game_reply("place_blueprint", self.rcon.execute(payload))
            if not result.ok:
                return result
        result.details.setdefault("chunks", len(chunks))
        return result

    def _split(self, text: str, base: dict[str, Any]) -> list[str]:
        size = max(1, self.chunk_chars)
        while True:
            chunks = [text[i : i + size] for i in range(0, len(text), size)]
            probe = {**base, "blueprint": chunks[0], "session": "x" * 16, "part": 999, "parts": 999}
            if command_fits(remote_call_command("execute", json.dumps(probe, ensure_ascii=False))):
                return chunks
            if size == 1:
                raise RconError("часть blueprint не помещается в RCON-пакет")
            size = max(1, size // 2)

    def _fallback(self, action: BuildAction, reason: str) -> BuildResult:
        name = action.action
        if isinstance(action, PlaceGhost):
            self.undelivered.append(action)
            return BuildResult(
                action=name,
                ok=False,
                delivered=False,
                message=f"{reason}: призрак не размещён; импортируйте blueprint вручную",
                blueprint=ghosts_to_blueprint([action]),
            )
        if isinstance(action, PlaceBlueprint):
            return BuildResult(
                action=name,
                ok=False,
                delivered=False,
                message=f"{reason}: blueprint не размещён; импортируйте строку вручную",
                blueprint=action.blueprint,
            )
        return BuildResult(action=name, ok=False, delivered=False, message=f"{reason}: действие требует связи с игрой, выполните вручную")


# --- инструменты для ИИ ----------------------------------------------------------------------------------


class BuildGuard:
    """Ограничивает число действий построщика за один запрос игрока (защита от «разбега» модели)."""

    def __init__(self, max_actions: int = 20) -> None:
        self.max_actions = max_actions
        self.used = 0

    def reset(self) -> None:
        self.used = 0

    def take(self) -> None:
        if self.used >= self.max_actions:
            raise ToolError(f"лимит {self.max_actions} построек за один запрос исчерпан")
        self.used += 1


def _validation_message(exc: ValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    return f"{where}: {first['msg']}" if where else first["msg"]


def _tool_result(result: BuildResult) -> dict[str, Any]:
    data = result.model_dump(exclude={"blueprint"}, exclude_defaults=False)
    if result.blueprint:
        data["fallback"] = "blueprint сохранён в приложении для ручного импорта"
    return data


def register_build_tools(registry: ToolRegistry, builder: Builder, *, max_actions: int = 20) -> BuildGuard:
    """Регистрирует place_ghost и set_recipe. Сноса (deconstruct) среди инструментов ИИ нет намеренно."""
    guard = BuildGuard(max_actions)

    def place_ghost(name: str, x: float, y: float, direction: str = "north", recipe: str | None = None, surface: int = 1) -> dict[str, Any]:
        try:
            action = PlaceGhost(name=name, x=x, y=y, direction=direction, recipe=recipe, surface=surface)  # type: ignore[arg-type]
        except ValidationError as exc:
            raise ToolError(_validation_message(exc)) from exc
        guard.take()
        return _tool_result(builder.apply(action))

    def set_recipe(unit: int, recipe: str) -> dict[str, Any]:
        try:
            action = SetRecipe(unit=unit, recipe=recipe)
        except ValidationError as exc:
            raise ToolError(_validation_message(exc)) from exc
        guard.take()
        return _tool_result(builder.apply(action))

    registry.register(
        ToolDefinition(
            name="place_ghost",
            description="Поставить призрак постройки на карту (игрок достроит его ботами или вручную). "
            "Реальных построек не создаёт. Не утверждай, что постройка размещена, пока ok не равно true.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Имя прототипа, например assembling-machine-2"},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "direction": {"type": "string", "enum": ["north", "east", "south", "west"]},
                    "recipe": {"type": "string", "description": "Рецепт для сборочной машины"},
                    "surface": {"type": "integer", "description": "Индекс поверхности, по умолчанию 1"},
                },
                "required": ["name", "x", "y"],
            },
        ),
        place_ghost,
    )
    registry.register(
        ToolDefinition(
            name="set_recipe",
            description="Сменить рецепт существующей машины игрока по unit_number (его даёт find_entities_near). "
            "Меняет реальную постройку: содержимое машины может быть возвращено.",
            parameters={
                "type": "object",
                "properties": {"unit": {"type": "integer"}, "recipe": {"type": "string"}},
                "required": ["unit", "recipe"],
            },
        ),
        set_recipe,
    )
    return guard
