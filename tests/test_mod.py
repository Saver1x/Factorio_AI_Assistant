"""Статические проверки контракта мода: без запуска Factorio (его нет в окружении)."""

import json
from pathlib import Path

MOD = Path(__file__).resolve().parent.parent / "mod" / "factorio_ai_assistant"


def test_info_json_targets_factorio_2():
    info = json.loads((MOD / "info.json").read_text(encoding="utf-8"))

    assert info["name"] == "factorio_ai_assistant"
    assert info["factorio_version"] == "2.0"
    assert info["version"].count(".") == 2


def test_control_lua_has_required_hooks():
    lua = (MOD / "control.lua").read_text(encoding="utf-8")

    required = [
        'commands.add_command("ai"',  # команда /ai
        "defines.events.on_console_chat",  # перехват чату без фейкового игрока
        "helpers.write_file(",  # исходящий канал в script-output
        'remote.add_interface("factorio_ai"',  # входящий канал через RCON
        "game.is_multiplayer()",  # мультиплеер
        "is_host()",  # экспорт только на хосте
        "snapshot_delta",  # дельта-снапшоты
        'commands.add_command("ai-export"',  # ручной экспорт прототипов
        "prototypes.json",  # файл прототипов
        "script.on_configuration_changed(setup)",  # экспорт при смене модов
        "prototypes.recipe",
        "allow_productivity",
        "effect_receiver",
        "supply_area_distance",
        "distribution_effectivity",
        "profile",
        "pickup_target",  # манипуляторы: цели
        "belt_to_ground_type",  # конвейеры
        "splitter_input_priority",  # разделители
        "electric_network_statistics",  # статистика электросетей
        "get_alerts",  # алерты
        "still_exists",  # removed только для уничтоженных
    ]
    for needle in required:
        assert needle in lua, f"в control.lua нет: {needle}"


def test_control_lua_never_uses_forbidden_io():
    lua = (MOD / "control.lua").read_text(encoding="utf-8")

    # Песочница Factorio не дает сокетов и io.open (CLAUDE.md, раздел 4).
    for forbidden in ("io.open", "require(\"socket\")", "io.popen"):
        assert forbidden not in lua
