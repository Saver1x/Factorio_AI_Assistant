import base64
import json
import random
import zlib

import pytest
from pydantic import ValidationError

from backend.agent import (
    BlueprintEntity,
    BlueprintError,
    Builder,
    BuildPlan,
    Deconstruct,
    PlaceBlueprint,
    PlaceGhost,
    SetRecipe,
    decode_blueprint,
    encode_blueprint,
    ghosts_to_blueprint,
    register_build_tools,
)
from backend.agent.builder import DEFAULT_BLUEPRINT_VERSION, factorio_version_number, parse_game_reply
from backend.ai import ToolCall, ToolRegistry
from backend.bridge import RconError
from backend.bridge.rcon import command_fits, remote_call_command

from tests.test_rcon import FakeRconSocket, make_client


class FakeRcon:
    """Имитация RconClient.execute: отвечает по очереди или функцией; может падать."""

    def __init__(self, replies=None, error: Exception | None = None):
        self.replies = list(replies or [])
        self.error = error
        self.payloads: list[dict] = []
        self.closed = 0

    def execute(self, payload):
        self.payloads.append(payload)
        if self.error:
            raise self.error
        if self.replies:
            reply = self.replies.pop(0)
            return reply(payload) if callable(reply) else reply
        return '{"ok":true}'

    def close(self):
        self.closed += 1


GHOST = PlaceGhost(name="assembling-machine-2", x=10.5, y=3.5, direction="east", recipe="iron-gear-wheel")


# --- Blueprint-строки ----------------------------------------------------------------------------------


def test_blueprint_roundtrip_and_format():
    text = encode_blueprint(
        [
            BlueprintEntity(name="assembling-machine-2", x=10.5, y=3.5, direction="east", recipe="iron-gear-wheel"),
            BlueprintEntity(name="transport-belt", x=12.5, y=5.5),
        ],
        label="Тест",
    )

    assert text.startswith("0") and text[1:].isascii()
    data = decode_blueprint(text)
    body = data["blueprint"]
    assert body["item"] == "blueprint" and body["label"] == "Тест" and body["version"] == DEFAULT_BLUEPRINT_VERSION
    first, second = body["entities"]
    assert first == {
        "entity_number": 1,
        "name": "assembling-machine-2",
        "position": {"x": 0.5, "y": 0.5},  # сдвиг на floor(10.5), floor(3.5): дробная часть сохранена
        "direction": 4,
        "recipe": "iron-gear-wheel",
    }
    assert second == {"entity_number": 2, "name": "transport-belt", "position": {"x": 2.5, "y": 2.5}}


def test_blueprint_is_zlib_of_compact_json():
    text = encode_blueprint([BlueprintEntity(name="transport-belt", x=0.5, y=0.5)])

    raw = zlib.decompress(base64.b64decode(text[1:]))

    assert raw.startswith(b'{"blueprint":{"item":"blueprint"') and b" " not in raw.replace(b'"transport-belt"', b"")


def test_blueprint_directions_use_16_way_numbers():
    entities = [BlueprintEntity(name="inserter", x=i, y=0, direction=d) for i, d in enumerate(["north", "east", "south", "west"])]

    directions = [e.get("direction", 0) for e in decode_blueprint(encode_blueprint(entities))["blueprint"]["entities"]]

    assert directions == [0, 4, 8, 12]


def test_version_number_packs_four_16_bit_fields():
    assert factorio_version_number(2, 0, 0) == 2 << 48 == 562949953421312
    assert factorio_version_number(2, 0, 55, 3) == (2 << 48) | (55 << 16) | 3


def test_ghosts_to_blueprint():
    entities = decode_blueprint(ghosts_to_blueprint([GHOST, PlaceGhost(name="transport-belt", x=11.5, y=3.5)]))["blueprint"]["entities"]

    assert [e["name"] for e in entities] == ["assembling-machine-2", "transport-belt"]


def test_decode_tolerates_whitespace():
    text = encode_blueprint([BlueprintEntity(name="transport-belt", x=0, y=0)])

    assert decode_blueprint(f"  {text[:10]}\n{text[10:]}  ")["blueprint"]["entities"]


@pytest.mark.parametrize(
    "text",
    ["", "0", "1abc", "0!!!not-base64!!!", "0" + base64.b64encode(b"not zlib").decode(),
     "0" + base64.b64encode(zlib.compress(b"[1,2]")).decode(), "0" + base64.b64encode(zlib.compress(b"\xff\xfe")).decode()],
)
def test_decode_rejects_garbage(text):
    with pytest.raises(BlueprintError):
        decode_blueprint(text)


def test_decode_refuses_decompression_bombs():
    bomb = "0" + base64.b64encode(zlib.compress(b" " * 6_000_000)).decode()

    with pytest.raises(BlueprintError, match="велик"):
        decode_blueprint(bomb)


def test_encode_requires_entities():
    with pytest.raises(BlueprintError):
        encode_blueprint([])


# --- валидация действий --------------------------------------------------------------------------------


def test_plan_parses_discriminated_actions():
    plan = BuildPlan.model_validate(
        {
            "note": "линия шестерёнок",
            "actions": [
                {"action": "place_ghost", "name": "assembling-machine-2", "x": 1, "y": 2},
                {"action": "set_recipe", "unit": 7, "recipe": "iron-gear-wheel"},
                {"action": "deconstruct", "area": {"x1": 0, "y1": 0, "x2": 10, "y2": 10}},
                {"action": "place_blueprint", "blueprint": "0eJx", "x": 0, "y": 0, "direction": "west"},
            ],
        }
    )

    assert [type(a) for a in plan.actions] == [PlaceGhost, SetRecipe, Deconstruct, PlaceBlueprint]
    assert plan.actions[0].direction == "north" and plan.actions[0].surface == 1


@pytest.mark.parametrize(
    "action",
    [
        {"action": "teleport", "x": 1},
        {"action": "place_ghost", "name": "x y", "x": 1, "y": 1},  # пробел в имени
        {"action": "place_ghost", "name": "belt", "x": 1, "y": 1, "direction": "up"},
        {"action": "place_ghost", "name": "belt", "x": float("nan"), "y": 1},
        {"action": "place_ghost", "name": "belt", "x": float("inf"), "y": 1},
        {"action": "place_ghost", "name": "belt", "x": 1e9, "y": 1},
        {"action": "place_ghost", "name": "belt", "x": 1, "y": 1, "surface": 0},
        {"action": "place_ghost", "name": "belt", "x": 1, "y": 1, "extra": True},
        {"action": "set_recipe", "unit": -1, "recipe": "r"},
        {"action": "deconstruct"},
        {"action": "deconstruct", "unit": 1, "area": {"x1": 0, "y1": 0, "x2": 1, "y2": 1}},
        {"action": "deconstruct", "area": {"x1": 0, "y1": 0, "x2": 101, "y2": 1}},
        {"action": "place_blueprint", "blueprint": "1abc", "x": 0, "y": 0},
        {"action": "place_blueprint", "blueprint": "0" + "A" * 300_001, "x": 0, "y": 0},
    ],
)
def test_invalid_actions_are_rejected(action):
    with pytest.raises(ValidationError):
        BuildPlan.model_validate({"actions": [action]})


def test_plan_size_is_capped():
    action = {"action": "place_ghost", "name": "belt", "x": 1, "y": 1}

    BuildPlan.model_validate({"actions": [action] * 100})
    with pytest.raises(ValidationError):
        BuildPlan.model_validate({"actions": [action] * 101})


def test_blueprint_whitespace_is_removed():
    action = PlaceBlueprint(blueprint=" 0eJx\nabc \r\n", x=0, y=0)

    assert action.blueprint == "0eJxabc"


# --- отправка в игру -----------------------------------------------------------------------------------


def test_apply_sends_action_dict_without_empty_fields_and_parses_json_reply():
    rcon = FakeRcon(['{"ok":true,"unit":1001,"recipe_applied":true}'])

    result = Builder(rcon).apply(GHOST)

    assert rcon.payloads == [
        {"action": "place_ghost", "name": "assembling-machine-2", "x": 10.5, "y": 3.5, "direction": "east", "recipe": "iron-gear-wheel", "surface": 1}
    ]
    assert result.ok and result.delivered and result.details == {"unit": 1001, "recipe_applied": True}
    assert result.blueprint is None


@pytest.mark.parametrize(
    "reply, ok, message",
    [
        ('{"ok":false,"error":"cannot place ghost here"}', False, "cannot place ghost here"),
        ("ok", True, ""),
        ("error: unknown action", False, "unknown action"),
        ("pong", False, "неожиданный ответ"),
        ("{сломанный json", False, "некорректный"),
        ("", False, "неожиданный ответ"),
    ],
)
def test_game_replies_are_parsed(reply, ok, message):
    result = parse_game_reply("place_ghost", reply)

    assert result.ok is ok and result.delivered is True and message in result.message


def test_game_refusal_is_not_a_fallback():
    builder = Builder(FakeRcon(['{"ok":false,"error":"cannot place ghost here"}']))

    result = builder.apply(GHOST)

    assert (result.ok, result.delivered) == (False, True) and builder.undelivered == []


def test_rcon_failure_falls_back_to_a_blueprint_and_reconnects_next_time():
    rcon = FakeRcon(error=RconError("RCON: соединение закрыто"))
    builder = Builder(rcon)

    result = builder.apply(GHOST)

    assert (result.ok, result.delivered) == (False, False) and "вручную" in result.message
    entity = decode_blueprint(result.blueprint)["blueprint"]["entities"][0]
    assert entity["name"] == "assembling-machine-2" and entity["recipe"] == "iron-gear-wheel"
    assert builder.undelivered == [GHOST] and rcon.closed == 1


def test_without_rcon_everything_falls_back():
    builder = Builder(None)

    ghost = builder.apply(GHOST)
    recipe = builder.apply(SetRecipe(unit=5, recipe="iron-gear-wheel"))
    blueprint = builder.apply(PlaceBlueprint(blueprint="0eJxabc", x=0, y=0))

    assert ghost.blueprint and ghost.delivered is False
    assert recipe.blueprint is None and "выполните вручную" in recipe.message
    assert blueprint.blueprint == "0eJxabc"
    assert builder.undelivered == [GHOST]  # только призраки копятся для общего blueprint


def test_fallback_blueprint_combines_all_undelivered_ghosts_and_can_be_cleared():
    builder = Builder(None)
    builder.apply(GHOST)
    builder.apply(PlaceGhost(name="transport-belt", x=12.5, y=3.5))

    combined = decode_blueprint(builder.fallback_blueprint(label="L"))["blueprint"]
    assert [e["name"] for e in combined["entities"]] == ["assembling-machine-2", "transport-belt"] and combined["label"] == "L"

    builder.clear_undelivered()
    assert builder.fallback_blueprint() is None


def test_plan_stops_trying_rcon_after_the_first_failure():
    rcon = FakeRcon(error=RconError("нет связи"))
    plan = BuildPlan(
        note="цех",
        actions=[GHOST, SetRecipe(unit=1, recipe="r"), PlaceGhost(name="transport-belt", x=12.5, y=3.5)],
    )

    result = Builder(rcon).apply_plan(plan)

    assert len(rcon.payloads) == 1  # остальные не ждут таймаута
    assert not result.ok and not result.delivered and [r.delivered for r in result.results] == [False] * 3
    blueprint = decode_blueprint(result.blueprint)["blueprint"]
    assert [e["name"] for e in blueprint["entities"]] == ["assembling-machine-2", "transport-belt"] and blueprint["label"] == "цех"


def test_plan_success_has_no_fallback_and_blueprint_only_covers_this_plan():
    builder = Builder(None)
    builder.apply(GHOST)  # старый недоставленный призрак не должен попасть в blueprint нового плана
    builder.rcon = FakeRcon()

    result = builder.apply_plan(BuildPlan(actions=[PlaceGhost(name="transport-belt", x=0.5, y=0.5)]))

    assert result.ok and result.delivered and result.blueprint is None


def test_plan_blueprint_excludes_older_undelivered():
    builder = Builder(None)
    builder.apply(GHOST)

    result = builder.apply_plan(BuildPlan(actions=[PlaceGhost(name="transport-belt", x=0.5, y=0.5)]))

    assert [e["name"] for e in decode_blueprint(result.blueprint)["blueprint"]["entities"]] == ["transport-belt"]
    assert len(builder.undelivered) == 2


# --- place_blueprint по частям --------------------------------------------------------------------------


def big_blueprint(count=600) -> str:
    rng = random.Random(7)
    entities = [BlueprintEntity(name=rng.choice(["inserter", "transport-belt", "assembling-machine-2"]), x=rng.uniform(0, 500), y=rng.uniform(0, 500)) for _ in range(count)]
    return encode_blueprint(entities)


def test_small_blueprint_is_sent_in_one_piece_without_session():
    rcon = FakeRcon(['{"ok":true,"ghosts":2}'])
    text = encode_blueprint([BlueprintEntity(name="inserter", x=0, y=0)])

    result = Builder(rcon).apply(PlaceBlueprint(blueprint=text, x=5, y=6, direction="south"))

    assert result.ok and result.details["ghosts"] == 2
    (payload,) = rcon.payloads
    assert payload == {"action": "place_blueprint", "blueprint": text, "x": 5, "y": 6, "direction": "south", "surface": 1}


def test_large_blueprint_is_split_and_every_command_fits_a_packet():
    text = big_blueprint()
    assert len(text) > 5000
    parts_expected = -(-len(text) // 2400)
    pending = lambda p: f'{{"ok":true,"pending":true,"received":{p["part"]},"parts":{p["parts"]}}}'
    # мод отвечает «pending» на все части, кроме последней
    rcon = FakeRcon([pending] * (parts_expected - 1) + ['{"ok":true,"ghosts":600}'])
    result = Builder(rcon, chunk_chars=2400).apply(PlaceBlueprint(blueprint=text, x=1, y=2))

    assert result.ok and result.details["ghosts"] == 600 and result.details["chunks"] == parts_expected
    assert len(rcon.payloads) == parts_expected
    assert "".join(p["blueprint"] for p in rcon.payloads) == text
    assert [p["part"] for p in rcon.payloads] == list(range(1, parts_expected + 1))
    assert {p["parts"] for p in rcon.payloads} == {parts_expected} and len({p["session"] for p in rcon.payloads}) == 1
    assert all(command_fits(remote_call_command("execute", json.dumps(p, ensure_ascii=False))) for p in rcon.payloads)


def test_oversized_chunk_setting_is_shrunk_until_it_fits():
    text = big_blueprint(300)
    rcon = FakeRcon()

    Builder(rcon, chunk_chars=100_000).apply(PlaceBlueprint(blueprint=text, x=0, y=0))

    assert len(rcon.payloads) > 1
    assert all(command_fits(remote_call_command("execute", json.dumps(p, ensure_ascii=False))) for p in rcon.payloads)
    assert "".join(p["blueprint"] for p in rcon.payloads) == text


def test_chunked_upload_aborts_on_first_error():
    text = big_blueprint()
    rcon = FakeRcon(['{"ok":true,"pending":true}', '{"ok":false,"error":"blueprint upload not started"}'])

    result = Builder(rcon, chunk_chars=2400).apply(PlaceBlueprint(blueprint=text, x=0, y=0))

    assert not result.ok and "not started" in result.message and len(rcon.payloads) == 2


def test_chunked_upload_falls_back_when_rcon_drops_midway():
    text = big_blueprint()
    state = {"calls": 0}

    class Flaky(FakeRcon):
        def execute(self, payload):
            state["calls"] += 1
            if state["calls"] == 2:
                raise RconError("обрыв")
            return '{"ok":true,"pending":true}'

    builder = Builder(Flaky(), chunk_chars=2400)

    result = builder.apply(PlaceBlueprint(blueprint=text, x=0, y=0))

    assert not result.delivered and result.blueprint == text


# --- настоящий RconClient на моке сокета ----------------------------------------------------------------


def test_builder_through_real_rcon_client_sends_a_valid_remote_call():
    sock = FakeRconSocket(responder=lambda command: '{"ok":true,"unit":42}')

    with make_client(sock) as client:
        result = Builder(client).apply(GHOST)

    assert result.ok and result.details == {"unit": 42}
    (command,) = sock.commands
    prefix = '/silent-command rcon.print(remote.call("factorio_ai", "execute", '
    assert command.startswith(prefix) and command.endswith("))")
    literal = command[len(prefix) : -2]
    assert json.loads(json.loads(literal)) == {
        "action": "place_ghost", "name": "assembling-machine-2", "x": 10.5, "y": 3.5, "direction": "east", "recipe": "iron-gear-wheel", "surface": 1,
    }


# --- инструменты для ИИ ----------------------------------------------------------------------------------


def run_tool(registry, tool, /, **arguments) -> dict:
    return json.loads(registry.execute(ToolCall(id="t", name=tool, arguments=arguments)))


def test_only_safe_build_tools_are_registered():
    registry = ToolRegistry()

    register_build_tools(registry, Builder(FakeRcon()))

    assert registry.names() == ["place_ghost", "set_recipe"]  # сноса среди инструментов ИИ нет


def test_place_ghost_tool_returns_game_result_without_blueprint_noise():
    registry, rcon = ToolRegistry(), FakeRcon(['{"ok":true,"unit":5}'])
    register_build_tools(registry, Builder(rcon))

    result = run_tool(registry, "place_ghost", name="assembling-machine-2", x=3, y=4, direction="west")

    assert result["ok"] is True and result["delivered"] is True and result["details"] == {"unit": 5}
    assert "blueprint" not in result
    assert rcon.payloads[0]["direction"] == "west"


def test_place_ghost_tool_reports_fallback_to_the_model():
    registry, builder = ToolRegistry(), Builder(None)
    register_build_tools(registry, builder)

    result = run_tool(registry, "place_ghost", name="assembling-machine-2", x=3, y=4)

    assert result["ok"] is False and result["delivered"] is False
    assert "blueprint" not in result and "fallback" in result and builder.undelivered


def test_set_recipe_tool():
    registry, rcon = ToolRegistry(), FakeRcon(['{"ok":true,"unit":7,"recipe":"iron-gear-wheel"}'])
    register_build_tools(registry, Builder(rcon))

    result = run_tool(registry, "set_recipe", unit=7, recipe="iron-gear-wheel")

    assert result["ok"] is True and rcon.payloads == [{"action": "set_recipe", "unit": 7, "recipe": "iron-gear-wheel"}]


@pytest.mark.parametrize(
    "tool, arguments, message",
    [
        ("place_ghost", {"name": "bad name", "x": 1, "y": 1}, "name"),
        ("place_ghost", {"name": "belt", "x": 1, "y": 1, "direction": "up"}, "допустимо"),
        ("place_ghost", {"name": "belt", "x": 1e12, "y": 1}, "x"),
        ("place_ghost", {"name": "belt", "x": 1}, "обязательный"),
        ("set_recipe", {"unit": -3, "recipe": "r"}, "unit"),
        ("set_recipe", {"unit": 3, "recipe": "bad recipe"}, "recipe"),
    ],
)
def test_build_tools_reject_bad_arguments_without_touching_the_game(tool, arguments, message):
    registry, rcon = ToolRegistry(), FakeRcon()
    register_build_tools(registry, Builder(rcon))

    result = run_tool(registry, tool, **arguments)

    assert message in result["error"] and rcon.payloads == []


def test_build_guard_limits_actions_per_request_and_resets():
    registry, rcon = ToolRegistry(), FakeRcon()
    guard = register_build_tools(registry, Builder(rcon), max_actions=2)
    args = {"name": "belt", "x": 1, "y": 1}

    assert run_tool(registry, "place_ghost", **args)["ok"] and run_tool(registry, "place_ghost", **args)["ok"]
    assert "лимит" in run_tool(registry, "place_ghost", **args)["error"]
    assert "лимит" in run_tool(registry, "set_recipe", unit=1, recipe="r")["error"]
    assert len(rcon.payloads) == 2

    guard.reset()
    assert run_tool(registry, "place_ghost", **args)["ok"]
