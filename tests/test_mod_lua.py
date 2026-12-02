"""Проверка действий построщика в control.lua на моке Factorio API (tests/lua/mock_factorio.lua).

Мок фиксирует вызовы и подставляет заданные ответы: он проверяет логику мода (валидацию, сборку частей
blueprint, очистку инвентаря, host-only), но не доказывает поведение настоящей игры. Нужен lupa
(requirements-dev.txt); без него тесты пропускаются.
"""

import json
from pathlib import Path

import pytest

lupa = pytest.importorskip("lupa")

ROOT = Path(__file__).resolve().parent
CONTROL = ROOT.parent / "mod" / "factorio_ai_assistant" / "control.lua"
MOCK = ROOT / "lua" / "mock_factorio.lua"


@pytest.fixture
def rt():
    runtime = lupa.LuaRuntime(unpack_returned_tuples=True)
    runtime.execute(MOCK.read_text(encoding="utf-8"))
    runtime.execute(CONTROL.read_text(encoding="utf-8"))
    return runtime


def act(rt, **command) -> dict:
    return json.loads(rt.globals().mock.execute(json.dumps(command)))


def calls(rt) -> dict:
    return json.loads(rt.globals().mock.dump())


def configure(rt, **values):
    for key, value in values.items():
        literal = json.dumps(value) if not isinstance(value, bool) else str(value).lower()
        rt.execute(f"mock.config.{key} = {literal}")


# --- общее ------------------------------------------------------------------------------------


def test_old_actions_still_work(rt):
    execute = rt.globals().mock.execute

    assert execute('{"action":"ping"}') == "pong"
    assert execute('{"action":"say","text":"hi"}') == "ok"
    assert execute("не json") == "error: invalid json"
    assert execute('{"action":"nope"}') == "error: unknown action"
    assert execute('{"action":["place_ghost"]}') == "error: unknown action"


def test_builder_actions_are_refused_on_a_non_host(rt):
    configure(rt, multiplayer=True, no_host_player=True)

    result = act(rt, action="place_ghost", name="assembling-machine-2", x=1, y=1)

    assert result == {"ok": False, "error": "only the host executes builder actions"}
    assert calls(rt)["create_entity"] == []


def test_version_is_bumped_for_builder(rt):
    assert rt.eval('remote.call("factorio_ai", "version")') == "0.4.0"


# --- place_ghost ------------------------------------------------------------------------------


def test_place_ghost_creates_entity_ghost_for_the_player_force(rt):
    result = act(rt, action="place_ghost", name="assembling-machine-2", x=10.5, y=-3.5, direction="east", recipe="iron-gear-wheel")

    assert result["ok"] is True and result["unit"] == 1001 and result["recipe_applied"] is True
    (call,) = calls(rt)["create_entity"]
    assert call["name"] == "entity-ghost" and call["inner_name"] == "assembling-machine-2"
    assert call["position"] == {"x": 10.5, "y": -3.5} and call["direction"] == 4
    assert call["force"] == {"name": "player"} and call["recipe"] == "iron-gear-wheel"
    (check,) = calls(rt)["can_place"]
    assert check["build_check_type"] == "ghost_place" and check["inner_name"] == "assembling-machine-2"


def test_place_ghost_defaults_to_north_and_surface_one(rt):
    result = act(rt, action="place_ghost", name="transport-belt", x=0, y=0)

    assert result["ok"] is True and "recipe_applied" not in result
    assert calls(rt)["create_entity"][0]["direction"] == 0


@pytest.mark.parametrize(
    "command, error",
    [
        ({"name": "no-such-entity", "x": 0, "y": 0}, "unknown entity prototype"),
        ({"x": 0, "y": 0}, "unknown entity prototype"),
        ({"name": "transport-belt", "x": "0", "y": 0}, "x and y must be numbers"),
        ({"name": "transport-belt", "x": 0}, "x and y must be numbers"),
        ({"name": "transport-belt", "x": 0, "y": 0, "direction": "up"}, "invalid direction"),
        ({"name": "transport-belt", "x": 0, "y": 0, "direction": 4}, "invalid direction"),
        ({"name": "transport-belt", "x": 0, "y": 0, "recipe": "no-such-recipe"}, "unknown recipe"),
        ({"name": "transport-belt", "x": 0, "y": 0, "surface": 99}, "unknown surface"),
        ({"name": "transport-belt", "x": 0, "y": 0, "surface": "nauvis"}, "unknown surface"),
    ],
)
def test_place_ghost_validation_errors(rt, command, error):
    result = act(rt, action="place_ghost", **command)

    assert result == {"ok": False, "error": error}
    assert calls(rt)["create_entity"] == []


def test_place_ghost_refuses_when_the_game_says_it_cannot_be_placed(rt):
    configure(rt, can_place=False)

    assert act(rt, action="place_ghost", name="transport-belt", x=0, y=0) == {"ok": False, "error": "cannot place ghost here"}
    assert calls(rt)["create_entity"] == []


def test_place_ghost_retries_without_recipe_and_reports_it(rt):
    configure(rt, create_entity_rejects_recipe=True)

    result = act(rt, action="place_ghost", name="assembling-machine-2", x=0, y=0, recipe="iron-gear-wheel")

    assert result["ok"] is True and result["recipe_applied"] is False
    assert [("recipe" in c) for c in calls(rt)["create_entity"]] == [True, False]


def test_place_ghost_reports_create_failure(rt):
    configure(rt, create_entity_fails=True)

    assert act(rt, action="place_ghost", name="transport-belt", x=0, y=0) == {"ok": False, "error": "create_entity failed"}


# --- set_recipe -------------------------------------------------------------------------------


def test_set_recipe_changes_recipe_of_own_entity(rt):
    rt.execute('mock.add_entity(7, "player")')

    result = act(rt, action="set_recipe", unit=7, recipe="electronic-circuit")

    assert result == {"ok": True, "unit": 7, "recipe": "electronic-circuit"}
    assert calls(rt)["set_recipe"] == [{"unit": 7, "recipe": "electronic-circuit"}]


@pytest.mark.parametrize(
    "command, error",
    [
        ({"unit": 7, "recipe": "nope"}, "unknown recipe"),
        ({"unit": 7}, "unknown recipe"),
        ({"unit": "7", "recipe": "iron-gear-wheel"}, "unit must be a number"),
        ({"unit": 404, "recipe": "iron-gear-wheel"}, "entity not found"),
        ({"unit": 8, "recipe": "iron-gear-wheel"}, "entity belongs to another force"),
    ],
)
def test_set_recipe_errors(rt, command, error):
    rt.execute('mock.add_entity(7, "player"); mock.add_entity(8, "enemy")')

    assert act(rt, action="set_recipe", **command) == {"ok": False, "error": error}
    assert calls(rt)["set_recipe"] == []


def test_set_recipe_on_entity_without_recipes(rt):
    rt.execute('mock.add_entity(7, "player")')
    configure(rt, set_recipe_raises=True)

    assert act(rt, action="set_recipe", unit=7, recipe="iron-gear-wheel") == {"ok": False, "error": "entity does not accept recipes"}


def test_invalid_entity_is_not_found(rt):
    rt.execute('mock.add_entity(7, "player"); mock.entities[7].valid = false')

    assert act(rt, action="set_recipe", unit=7, recipe="iron-gear-wheel")["error"] == "entity not found"


# --- deconstruct ------------------------------------------------------------------------------


def test_deconstruct_single_entity_orders_it_for_the_player_force(rt):
    rt.execute('mock.add_entity(7, "player")')

    assert act(rt, action="deconstruct", unit=7) == {"ok": True, "unit": 7}
    assert calls(rt)["order"] == [{"unit": 7, "force": "player"}]


def test_deconstruct_area_normalizes_corners(rt):
    result = act(rt, action="deconstruct", area={"x1": 10, "y1": 20, "x2": -5, "y2": 0})

    assert result == {"ok": True}
    (call,) = calls(rt)["deconstruct_area"]
    assert call["area"] == {"left_top": {"x": -5, "y": 0}, "right_bottom": {"x": 10, "y": 20}}
    assert call["force"] == {"name": "player"}


@pytest.mark.parametrize(
    "command, error",
    [
        ({}, "area must have numeric x1, y1, x2, y2"),
        ({"area": {"x1": 0, "y1": 0, "x2": 1}}, "area must have numeric x1, y1, x2, y2"),
        ({"area": {"x1": 0, "y1": 0, "x2": 101, "y2": 5}}, "area too large (max 100 tiles per side)"),
        ({"area": {"x1": 0, "y1": 0, "x2": 5, "y2": -500}}, "area too large (max 100 tiles per side)"),
        ({"area": {"x1": 0, "y1": 0, "x2": 5, "y2": 5}, "unit": 7}, "give either unit or area"),
        ({"unit": 404}, "entity not found"),
        ({"area": {"x1": 0, "y1": 0, "x2": 5, "y2": 5}, "surface": 7}, "unknown surface"),
    ],
)
def test_deconstruct_errors_do_not_touch_the_game(rt, command, error):
    rt.execute('mock.add_entity(7, "player")')

    assert act(rt, action="deconstruct", **command) == {"ok": False, "error": error}
    state = calls(rt)
    assert state["order"] == [] and state["deconstruct_area"] == []


def test_deconstruct_area_of_exactly_100_is_allowed(rt):
    assert act(rt, action="deconstruct", area={"x1": 0, "y1": 0, "x2": 100, "y2": 100})["ok"] is True


def test_deconstruct_reports_refusal(rt):
    rt.execute('mock.add_entity(7, "player")')
    configure(rt, order_result=False)

    assert act(rt, action="deconstruct", unit=7) == {"ok": False, "error": "cannot order deconstruction"}


# --- place_blueprint --------------------------------------------------------------------------


def test_place_blueprint_builds_through_a_temporary_inventory(rt):
    result = act(rt, action="place_blueprint", blueprint="0eJxfake", x=5, y=6, direction="south")

    assert result == {"ok": True, "ghosts": 3, "import_warnings": False}
    state = calls(rt)
    assert state["import"] == ["0eJxfake"]
    (build,) = state["build"]
    assert build["position"] == {"x": 5, "y": 6} and build["direction"] == 8
    assert build["force"] == {"name": "player"} and build["surface"]["index"] == 1
    assert (state["inventories_created"], state["inventories_destroyed"]) == (1, 1)


def test_place_blueprint_reports_import_warnings(rt):
    configure(rt, import_status=1)

    assert act(rt, action="place_blueprint", blueprint="0e", x=0, y=0)["import_warnings"] is True


@pytest.mark.parametrize("override", [{"import_status": -1}, {"is_blueprint": False}])
def test_place_blueprint_rejects_invalid_strings_and_still_cleans_up(rt, override):
    configure(rt, **override)

    result = act(rt, action="place_blueprint", blueprint="garbage", x=0, y=0)

    assert result["ok"] is False and "not a valid blueprint" in result["error"]
    state = calls(rt)
    assert state["build"] == [] and state["inventories_destroyed"] == 1


def test_place_blueprint_cleans_up_when_build_raises(rt):
    configure(rt, build_raises=True)

    assert act(rt, action="place_blueprint", blueprint="0e", x=0, y=0) == {"ok": False, "error": "blueprint build failed"}
    assert calls(rt)["inventories_destroyed"] == 1


@pytest.mark.parametrize(
    "command, error",
    [
        ({"x": 0, "y": 0}, "blueprint must be a non-empty string"),
        ({"blueprint": "", "x": 0, "y": 0}, "blueprint must be a non-empty string"),
        ({"blueprint": "0e", "x": 0}, "x and y must be numbers"),
        ({"blueprint": "0e", "x": 0, "y": 0, "direction": "up"}, "invalid direction"),
        ({"blueprint": "x" * 300001, "x": 0, "y": 0}, "blueprint too large"),
    ],
)
def test_place_blueprint_validation_errors_create_no_inventory(rt, command, error):
    assert act(rt, action="place_blueprint", **command) == {"ok": False, "error": error}
    assert calls(rt)["inventories_created"] == 0


def test_place_blueprint_assembles_chunks_in_order_and_builds_once(rt):
    full = "0eJx" + "abc" * 10
    chunks = [full[:12], full[12:24], full[24:]]
    results = [
        act(rt, action="place_blueprint", blueprint=text, x=1, y=2, session="s1", part=index, parts=3)
        for index, text in enumerate(chunks, start=1)
    ]

    assert results[0] == {"ok": True, "pending": True, "received": 1, "parts": 3}
    assert results[1] == {"ok": True, "pending": True, "received": 2, "parts": 3}
    assert results[2]["ghosts"] == 3 and "pending" not in results[2]
    assert calls(rt)["import"] == [full]


def test_chunk_errors(rt):
    base = {"action": "place_blueprint", "blueprint": "abc", "x": 0, "y": 0}

    assert act(rt, **base, session="s", part=2, parts=3)["error"] == "blueprint upload not started"
    assert act(rt, **base, session="s", part=1, parts=1.5)["error"] == "invalid parts"
    assert act(rt, **base, session="s", part=4, parts=3)["error"] == "invalid part"
    assert act(rt, **base, part=1, parts=3)["error"] == "invalid session"
    assert act(rt, **base, session="s", part=1, parts=201)["error"] == "invalid parts"
    assert calls(rt)["inventories_created"] == 0


def test_chunk_session_restarts_on_part_one_and_expires(rt):
    base = {"action": "place_blueprint", "x": 0, "y": 0}
    act(rt, **base, blueprint="OLD1", session="s", part=1, parts=2)
    act(rt, **base, blueprint="NEW1", session="s", part=1, parts=2)  # повторный старт заменяет сессию

    assert act(rt, **base, blueprint="NEW2", session="s", part=2, parts=2)["ghosts"] == 3
    assert calls(rt)["import"] == ["NEW1NEW2"]

    act(rt, **base, blueprint="A", session="old", part=1, parts=2)
    rt.execute("game.tick = game.tick + 36001")  # сессия просрочена
    assert act(rt, **base, blueprint="B", session="old", part=2, parts=2)["error"] == "blueprint upload not started"


def test_chunk_total_size_is_limited(rt):
    base = {"action": "place_blueprint", "x": 0, "y": 0, "session": "big", "parts": 2}
    act(rt, **base, blueprint="x" * 200000, part=1)

    assert act(rt, **base, blueprint="y" * 200000, part=2) == {"ok": False, "error": "blueprint too large"}
