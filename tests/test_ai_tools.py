import json
from pathlib import Path

import pytest

from backend.ai import AIError, AIRouter, Message, ToolCall, ToolDefinition, ToolRegistry, build_world_tools
from backend.ai.base import AIProvider
from backend.ai.models import AIResponse
from backend.ai.tools import validate_arguments
from backend.bridge import SnapshotDelta
from backend.factorio_data import load_prototypes
from backend.world import WorldModel

FIXTURE = Path(__file__).parent / "fixtures" / "prototypes_factorio_2_0.json"


def run(registry: ToolRegistry, tool: str, /, **arguments) -> dict:
    return json.loads(registry.execute(ToolCall(id="c1", name=tool, arguments=arguments)))


def ent(key, x=0.0, y=0.0, name="assembling-machine-3", type_="assembling-machine", **extra):
    unit = int(key[1:])
    return {"key": key, "unit": unit, "name": name, "type": type_, "surface": 1, "x": x, "y": y, **extra}


@pytest.fixture
def world() -> WorldModel:
    model = WorldModel()
    model.apply(
        SnapshotDelta.model_validate(
            {
                "kind": "snapshot_delta",
                "tick": 600,
                "player": "P",
                "center": {"x": 0, "y": 0},
                "radius": 64,
                "upserts": [
                    ent("u1", 1, 0, recipe="electronic-circuit", status="no_power", network=7),
                    ent("u2", 5, 0, recipe="electronic-circuit", status="working", network=7),
                    ent("u3", 30, 0, name="inserter", type_="inserter"),
                    ent("u4", 2, 0, status="full_output", recipe="electronic-circuit"),
                ],
                "networks": [{"id": 7, "generation": 30, "consumption": 100}],
                "alerts": [{"type": "no_storage", "unit": 4}],
            }
        )
    )
    return model


@pytest.fixture
def registry(world) -> ToolRegistry:
    return build_world_tools(world, load_prototypes(FIXTURE))


# --- ToolRegistry -------------------------------------------------------------------------------


def test_registry_lists_the_four_world_tools(registry):
    assert registry.names() == ["get_world_summary", "detect_errors", "find_entities_near", "calculate_production"]
    assert all(d.parameters["type"] == "object" for d in registry.definitions())


def test_calculate_production_is_absent_without_prototypes(world):
    registry = build_world_tools(world)

    assert "calculate_production" not in registry and "detect_errors" in registry


def test_unknown_tool_returns_error_listing_available(registry):
    result = run(registry, "drop_database")

    assert "неизвестный инструмент" in result["error"] and "detect_errors" in result["available"]


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"x": 0, "y": 0}, "radius"),  # нет обязательного
        ({"x": "0", "y": 0, "radius": 5}, "типа number"),
        ({"x": True, "y": 0, "radius": 5}, "типа number"),  # bool — не число
        ({"x": 0, "y": 0, "radius": 5, "bogus": 1}, "неизвестный параметр"),
        ({"x": 0, "y": 0, "radius": 5, "limit": 2.5}, "типа integer"),
        ({"x": 0, "y": 0, "radius": 999}, "radius должен быть"),
        ({"x": 0, "y": 0, "radius": 5, "limit": 0}, "limit должен быть"),
    ],
)
def test_bad_arguments_become_error_results(registry, arguments, message):
    assert message in run(registry, "find_entities_near", **arguments)["error"]


def test_handler_exceptions_do_not_escape_and_do_not_leak_details():
    registry = ToolRegistry()

    def boom():
        raise RuntimeError("секретный путь C:\\Users\\x")

    registry.register(ToolDefinition(name="boom", description="d"), boom)

    result = run(registry, "boom")

    assert result == {"error": "внутренняя ошибка инструмента (RuntimeError)"}


def test_duplicate_registration_is_rejected():
    registry = ToolRegistry()
    registry.register(ToolDefinition(name="t", description="d"), lambda: 1)

    with pytest.raises(ValueError):
        registry.register(ToolDefinition(name="t", description="d"), lambda: 2)


def test_huge_results_are_truncated_with_hint():
    registry = ToolRegistry(max_result_chars=100)
    registry.register(ToolDefinition(name="big", description="d"), lambda: {"data": "я" * 1000})

    result = run(registry, "big")

    assert result["truncated"] is True and len(result["preview"]) == 100 and "limit" in result["hint"]


def test_validate_arguments_enum():
    schema = {"type": "object", "properties": {"s": {"type": "string", "enum": ["a", "b"]}}}

    assert validate_arguments(schema, {"s": "a"}) is None
    assert "допустимо" in validate_arguments(schema, {"s": "c"})


# --- инструменты мира ---------------------------------------------------------------------------


def test_get_world_summary(registry):
    result = run(registry, "get_world_summary")

    assert result["entities"] == 4 and result["by_type"] == {"assembling-machine": 3, "inserter": 1}
    network = result["networks"][0]
    assert network["id"] == 7 and network["no_power"] == 1 and network["satisfaction"] == pytest.approx(0.3)
    assert result["alerts"] == {"no_storage": 1}


def test_detect_errors_returns_sorted_findings_and_respects_filters(registry):
    everything = run(registry, "detect_errors")
    errors_only = run(registry, "detect_errors", min_severity="error")
    limited = run(registry, "detect_errors", limit=1)

    codes = [f["code"] for f in everything["findings"]]
    assert {"NO_POWER", "POWER_DEFICIT", "OUTPUT_BLOCKED", "ALERT"} <= set(codes)
    assert everything["total"] == everything["returned"] == len(codes)
    assert all(f["severity"] == "error" for f in errors_only["findings"]) and errors_only["total"] < everything["total"]
    assert limited["returned"] == 1 and limited["total"] == everything["total"]
    assert everything["findings"][0]["severity"] == "error"


def test_detect_errors_rejects_bad_enum_value(registry):
    assert "допустимо" in run(registry, "detect_errors", min_severity="fatal")["error"]


def test_find_entities_near_sorted_with_distance_and_filters(registry):
    result = run(registry, "find_entities_near", x=0, y=0, radius=10)

    assert [e["key"] for e in result["entities"]] == ["u1", "u4", "u2"]
    assert [e["distance"] for e in result["entities"]] == [1.0, 2.0, 5.0]
    assert result["entities"][0]["status"] == "no_power" and result["entities"][0]["recipe"] == "electronic-circuit"
    assert result["entities"][0]["unit"] == 1  # unit_number нужен для set_recipe/deconstruct
    assert "surface" not in result["entities"][0]  # остальное — компактный вывод

    assert [e["key"] for e in run(registry, "find_entities_near", x=0, y=0, radius=100, name="inserter")["entities"]] == ["u3"]
    assert run(registry, "find_entities_near", x=0, y=0, radius=10, limit=2)["returned"] == 2
    assert run(registry, "find_entities_near", x=0, y=0, radius=10, limit=2)["total"] == 3
    assert run(registry, "find_entities_near", x=500, y=500, radius=5)["entities"] == []


def test_calculate_production_matches_the_calculator(registry):
    plain = run(registry, "calculate_production", entity="assembling-machine-3", recipe="electronic-circuit")
    modded = run(
        registry,
        "calculate_production",
        entity="assembling-machine-3",
        recipe="electronic-circuit",
        modules=["productivity-module-3"] * 4,
        beacons=[{"beacon": "beacon", "count": 2, "modules": ["speed-module-3", "speed-module-3"]}],
        count=2,
    )

    assert plain["crafts_per_second"] == pytest.approx(2.5)
    assert plain["outputs_per_second"] == {"electronic-circuit": pytest.approx(2.5)}
    assert plain["inputs_per_second"]["copper-cable"] == pytest.approx(7.5)
    # скорость: 1 - 0.6 (модули) + 2.1213 (маяки) = 2.5213; продуктивность 0.4; машин 2
    assert modded["speed_multiplier"] == pytest.approx(1 - 0.6 + 2.1213, abs=1e-3)
    assert modded["productivity"] == pytest.approx(0.4)
    assert modded["crafts_per_second"] == pytest.approx(2 * 1.25 * modded["speed_multiplier"] / 0.5)


def test_calculate_production_errors_are_returned_to_the_model(registry):
    assert "не найдена" in run(registry, "calculate_production", entity="nope", recipe="electronic-circuit")["error"]
    assert "слотов" in run(registry, "calculate_production", entity="assembling-machine-3", recipe="electronic-circuit", modules=["speed-module-3"] * 5)["error"]
    assert "beacon" in run(registry, "calculate_production", entity="assembling-machine-3", recipe="electronic-circuit", beacons=["beacon"])["error"]


# --- цикл инструментов в роутере ----------------------------------------------------------------


class Scripted(AIProvider):
    name = "scripted"
    model = "scripted-model"

    def __init__(self, responses):
        self.responses = list(responses)
        self.seen: list[list[Message]] = []

    def complete(self, messages, tools=None, *, max_tokens=1024, temperature=None):
        self.seen.append(list(messages))
        return self.responses.pop(0)


def reply(text="", calls=()):
    return AIResponse(text=text, tool_calls=list(calls), provider="scripted", model="scripted-model")


def test_chat_with_tools_executes_calls_and_feeds_results_back(registry):
    provider = Scripted(
        [
            reply("Смотрю.", [ToolCall(id="c1", name="detect_errors", arguments={"min_severity": "error"}), ToolCall(id="c2", name="get_world_summary")]),
            reply("Сеть 7 перегружена."),
        ]
    )
    router = AIRouter(cloud=[provider], mode="cloud_only")

    result = router.chat_with_tools([Message.system("s"), Message.user("что не так?")], registry)

    assert result.response.text == "Сеть 7 перегружена." and result.steps == 2
    roles = [m.role for m in result.messages]
    assert roles == ["system", "user", "assistant", "tool", "tool"]
    assert result.messages[2].tool_calls[0].id == "c1"
    tool_messages = result.messages[3:]
    assert [m.tool_call_id for m in tool_messages] == ["c1", "c2"] and [m.name for m in tool_messages] == ["detect_errors", "get_world_summary"]
    assert json.loads(tool_messages[0].content)["total"] >= 1
    assert len(provider.seen[1]) == 5  # вторая итерация видит результаты инструментов


def test_chat_with_tools_without_calls_returns_immediately(registry):
    router = AIRouter(cloud=[Scripted([reply("привет")])], mode="cloud_only")

    result = router.chat_with_tools([Message.user("hi")], registry)

    assert result.steps == 1 and result.response.text == "привет"


def test_chat_with_tools_survives_a_bad_tool_call_and_stops_infinite_loops(registry):
    looping = Scripted([reply("", [ToolCall(id=f"c{i}", name="no_such_tool")]) for i in range(3)])
    router = AIRouter(cloud=[looping], mode="cloud_only")

    with pytest.raises(AIError, match="2 шагов"):
        router.chat_with_tools([Message.user("hi")], registry, max_steps=2)

    # ошибка инструмента дошла до модели как обычный tool-результат
    assert "неизвестный инструмент" in looping.seen[1][-1].content
