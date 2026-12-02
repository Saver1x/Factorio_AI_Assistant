"""Инструменты для ИИ: связывают LLM с WorldModel, ErrorDetector и ProductionCalculator.

Модель получает готовые факты и цифры (CLAUDE.md: математику считает точный код, а не LLM «на глаз»).
Результат инструмента — всегда JSON-строка; ошибка инструмента тоже JSON `{"error": ...}`, чтобы модель
могла исправить вызов, а не обрывала диалог исключением.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from backend.ai.models import ToolCall, ToolDefinition
from backend.analysis.detector import ErrorDetector
from backend.analysis.production import (
    BeaconSetup,
    MachineResult,
    MachineSetup,
    ProductionCalculator,
    ProductionError,
)
from backend.factorio_data.models import PrototypeData
from backend.world.world_model import WorldModel

SYSTEM_PROMPT = (
    "Ты — ИИ-ассистент игрока в Factorio 2.0 / Space Age и отвечаешь в игровом чате: коротко и по делу. "
    "Состояние завода и любые числа (скорости, баланс, потребление) бери только из инструментов — не считай и не "
    "угадывай сам. Если данных нет или инструмент вернул ошибку, так и скажи."
)

MAX_RESULT_CHARS = 8000
MAX_RADIUS = 256
MAX_LIMIT = 100
SEVERITIES = ("error", "warning", "info")

Handler = Callable[..., Any]


class ToolError(Exception):
    """Ошибка использования инструмента (неверные аргументы и т. п.) — текст уходит модели."""


_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "array": (list,),
    "object": (dict,),
}


def validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> str | None:
    """Минимальная проверка по JSON Schema: required, type, enum. Возвращает текст ошибки или None."""
    properties = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in arguments:
            return f"не указан обязательный параметр {name!r}"
    for name, value in arguments.items():
        spec = properties.get(name)
        if spec is None:
            return f"неизвестный параметр {name!r}"
        expected = spec.get("type")
        if expected in _TYPES:
            is_bool = isinstance(value, bool)
            ok = isinstance(value, _TYPES[expected]) and (expected == "boolean" or not is_bool)
            if not ok:
                return f"параметр {name!r} должен быть типа {expected}"
        if "enum" in spec and value not in spec["enum"]:
            return f"параметр {name!r}: допустимо {spec['enum']}"
    return None


class ToolRegistry:
    def __init__(self, *, max_result_chars: int = MAX_RESULT_CHARS) -> None:
        self._tools: dict[str, tuple[ToolDefinition, Handler]] = {}
        self.max_result_chars = max_result_chars

    def register(self, definition: ToolDefinition, handler: Handler) -> None:
        if definition.name in self._tools:
            raise ValueError(f"инструмент {definition.name!r} уже зарегистрирован")
        self._tools[definition.name] = (definition, handler)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def names(self) -> list[str]:
        return list(self._tools)

    def definitions(self) -> list[ToolDefinition]:
        return [definition for definition, _ in self._tools.values()]

    def execute(self, call: ToolCall) -> str:
        """Выполняет вызов и возвращает JSON-строку; исключения наружу не выходят."""
        entry = self._tools.get(call.name)
        if entry is None:
            return self._dump({"error": f"неизвестный инструмент {call.name!r}", "available": self.names()})
        definition, handler = entry
        problem = validate_arguments(definition.parameters, call.arguments)
        if problem:
            return self._dump({"error": problem})
        try:
            return self._dump(handler(**call.arguments))
        except (ToolError, ProductionError) as exc:
            return self._dump({"error": str(exc)})
        except Exception as exc:  # инструмент не должен ронять диалог
            return self._dump({"error": f"внутренняя ошибка инструмента ({type(exc).__name__})"})

    def _dump(self, value: Any) -> str:
        text = json.dumps(value, ensure_ascii=False, default=str)
        if len(text) > self.max_result_chars:
            return json.dumps(
                {"truncated": True, "preview": text[: self.max_result_chars], "hint": "уточните запрос: меньше limit/radius"},
                ensure_ascii=False,
            )
        return text


def _result_dict(result: MachineResult) -> dict[str, Any]:
    return {
        "entity": result.setup.entity,
        "recipe": result.setup.recipe,
        "count": result.setup.count,
        "effects": {k: round(v, 6) for k, v in result.effects.items()},
        "speed_multiplier": round(result.speed_multiplier, 6),
        "consumption_multiplier": round(result.consumption_multiplier, 6),
        "productivity": round(result.productivity, 6),
        "crafts_per_second": round(result.crafts_per_second, 6),
        "inputs_per_second": {k: round(v, 6) for k, v in result.inputs.items()},
        "outputs_per_second": {k: round(v, 6) for k, v in result.outputs.items()},
        "warnings": result.warnings,
    }


def build_world_tools(
    world: WorldModel,
    data: PrototypeData | None = None,
    *,
    stale_ticks: int | None = None,
) -> ToolRegistry:
    """Реестр с инструментами: get_world_summary, detect_errors, find_entities_near и (при наличии
    PrototypeData) calculate_production. `stale_ticks` — параметр ErrorDetector (по умолчанию его значение)."""
    registry = ToolRegistry()
    detector_kwargs = {} if stale_ticks is None else {"stale_ticks": stale_ticks}

    def get_world_summary() -> dict[str, Any]:
        return world.summary().model_dump()

    def detect_errors(min_severity: str = "info", limit: int = 20) -> dict[str, Any]:
        if not 1 <= limit <= MAX_LIMIT:
            raise ToolError(f"limit должен быть от 1 до {MAX_LIMIT}")
        threshold = SEVERITIES.index(min_severity)
        detector = ErrorDetector(world, data, **detector_kwargs)
        findings = [f for f in detector.detect() if SEVERITIES.index(f.severity) <= threshold]
        return {
            "total": len(findings),
            "returned": min(len(findings), limit),
            "findings": [f.model_dump(exclude_none=True) for f in findings[:limit]],
        }

    def find_entities_near(
        x: float,
        y: float,
        radius: float,
        surface: int = 1,
        name: str | None = None,
        type: str | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        if not 0 <= radius <= MAX_RADIUS:
            raise ToolError(f"radius должен быть от 0 до {MAX_RADIUS}")
        if not 1 <= limit <= MAX_LIMIT:
            raise ToolError(f"limit должен быть от 1 до {MAX_LIMIT}")
        found = world.near(x, y, radius, surface=surface, name=name, type=type)
        entities = []
        for entity in found[:limit]:
            item = entity.model_dump(include={"key", "unit", "name", "type", "x", "y", "direction", "recipe", "status", "network"}, exclude_none=True)
            item["distance"] = round(((entity.x - x) ** 2 + (entity.y - y) ** 2) ** 0.5, 2)
            entities.append(item)
        return {"total": len(found), "returned": len(entities), "entities": entities}

    registry.register(
        ToolDefinition(
            name="get_world_summary",
            description="Сводка по известному заводу: число сущностей по типам, электросети (выработка, потребление, "
            "удовлетворённость, обесточенные машины) и счётчики алертов.",
        ),
        get_world_summary,
    )
    registry.register(
        ToolDefinition(
            name="detect_errors",
            description="Список найденных проблем завода (обесточенные машины, дефицит энергии, нет рецепта, "
            "заблокированный выход, алерты), самые серьёзные первыми.",
            parameters={
                "type": "object",
                "properties": {
                    "min_severity": {"type": "string", "enum": list(SEVERITIES), "description": "Минимальная серьёзность"},
                    "limit": {"type": "integer", "description": f"Максимум записей (1–{MAX_LIMIT}), по умолчанию 20"},
                },
            },
        ),
        detect_errors,
    )
    registry.register(
        ToolDefinition(
            name="find_entities_near",
            description="Найти постройки в круге заданного радиуса вокруг точки (ближайшие первыми).",
            parameters={
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "radius": {"type": "number", "description": f"Радиус в тайлах, 0–{MAX_RADIUS}"},
                    "surface": {"type": "integer", "description": "Индекс поверхности, по умолчанию 1"},
                    "name": {"type": "string", "description": "Фильтр по имени прототипа"},
                    "type": {"type": "string", "description": "Фильтр по типу прототипа"},
                    "limit": {"type": "integer", "description": f"Максимум записей (1–{MAX_LIMIT}), по умолчанию 25"},
                },
                "required": ["x", "y", "radius"],
            },
        ),
        find_entities_near,
    )

    if data is not None:
        calculator = ProductionCalculator(data)

        def calculate_production(
            entity: str,
            recipe: str,
            modules: list | None = None,
            beacons: list | None = None,
            count: int = 1,
        ) -> dict[str, Any]:
            placed = []
            for raw in beacons or []:
                if not isinstance(raw, dict) or "beacon" not in raw:
                    raise ToolError("каждый элемент beacons должен быть объектом с полем beacon")
                placed.append(
                    BeaconSetup(beacon=str(raw["beacon"]), count=int(raw.get("count", 1)), modules=tuple(map(str, raw.get("modules", []))))
                )
            setup = MachineSetup(
                entity=entity,
                recipe=recipe,
                modules=tuple(map(str, modules or [])),
                beacons=tuple(placed),
                count=count,
            )
            return _result_dict(calculator.machine(setup))

        registry.register(
            ToolDefinition(
                name="calculate_production",
                description="Точный расчёт производства `count` одинаковых машин по реальным прототипам: скорость, модули, "
                "маяки, продуктивность; возвращает предметы в секунду на входе и выходе.",
                parameters={
                    "type": "object",
                    "properties": {
                        "entity": {"type": "string", "description": "Прототип машины, например assembling-machine-3"},
                        "recipe": {"type": "string"},
                        "modules": {"type": "array", "description": "Имена модулей в машине"},
                        "beacons": {
                            "type": "array",
                            "description": "Маяки: объекты {beacon, count, modules[]}",
                        },
                        "count": {"type": "integer", "description": "Число машин, по умолчанию 1"},
                    },
                    "required": ["entity", "recipe"],
                },
            ),
            calculate_production,
        )
    return registry
