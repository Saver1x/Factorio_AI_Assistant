import json
from pathlib import Path

import pytest

from backend.analysis import (
    BeaconSetup,
    ErrorDetector,
    MachineSetup,
    ProductionCalculator,
    ProductionError,
)
from backend.bridge import SnapshotDelta
from backend.factorio_data import PrototypeData, parse_prototypes
from backend.world import WorldModel

FIXTURE = Path(__file__).parent / "fixtures" / "prototypes_factorio_2_0.json"
AM3 = "assembling-machine-3"
SPEED3 = "speed-module-3"
PROD3 = "productivity-module-3"


def make_data(mutate=None) -> PrototypeData:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["recipes"]["advanced-circuit"] = {
        "name": "advanced-circuit",
        "category": "advanced-crafting",
        "energy": 6,
        "allow_productivity": True,
        "ingredients": [
            {"type": "item", "name": "electronic-circuit", "amount": 2},
            {"type": "item", "name": "plastic-bar", "amount": 2},
        ],
        "products": [{"type": "item", "name": "advanced-circuit", "amount": 1}],
    }
    raw["recipes"]["bio"] = {
        "name": "bio",
        "category": "organic",
        "energy": 4,
        "allow_productivity": False,
        "ingredients": [],
        "products": [{"type": "item", "name": "bioflux", "amount": 2}],
    }
    if mutate:
        mutate(raw)
    return parse_prototypes(raw)


@pytest.fixture
def calc() -> ProductionCalculator:
    return ProductionCalculator(make_data())


# --- расчёт производства ------------------------------------------------------------------------


def test_plain_machine_rates(calc):
    result = calc.machine(MachineSetup(AM3, "electronic-circuit"))

    assert result.crafts_per_second == pytest.approx(2.5)  # 1.25 / 0.5
    assert result.outputs == {"electronic-circuit": pytest.approx(2.5)}
    assert result.inputs == {"iron-plate": pytest.approx(2.5), "copper-cable": pytest.approx(7.5)}
    assert result.speed_multiplier == 1.0 and result.productivity == 0.0 and result.warnings == []


def test_machine_count_scales_linearly(calc):
    one = calc.machine(MachineSetup(AM3, "electronic-circuit"))
    ten = calc.machine(MachineSetup(AM3, "electronic-circuit", count=10))

    assert ten.outputs["electronic-circuit"] == pytest.approx(10 * one.outputs["electronic-circuit"])
    assert ten.inputs["copper-cable"] == pytest.approx(10 * one.inputs["copper-cable"])


def test_productivity_modules_trade_speed_for_output_and_not_for_input(calc):
    result = calc.machine(MachineSetup(AM3, "electronic-circuit", modules=(PROD3,) * 4))

    assert result.effects["speed"] == pytest.approx(-0.6)
    assert result.speed_multiplier == pytest.approx(0.4)
    assert result.consumption_multiplier == pytest.approx(4.2)
    assert result.productivity == pytest.approx(0.4)
    assert result.crafts_per_second == pytest.approx(1.0)  # 1.25 * 0.4 / 0.5
    assert result.outputs["electronic-circuit"] == pytest.approx(1.4)
    assert result.inputs["iron-plate"] == pytest.approx(1.0)  # ингредиенты — без бонуса продуктивности


def test_speed_modules_in_machine(calc):
    result = calc.machine(MachineSetup(AM3, "electronic-circuit", modules=(SPEED3,) * 4))

    assert result.speed_multiplier == pytest.approx(3.0)
    assert result.outputs["electronic-circuit"] == pytest.approx(7.5)


def test_beacons_use_profile_and_distribution_effectivity(calc):
    two = calc.machine(
        MachineSetup(AM3, "electronic-circuit", beacons=(BeaconSetup("beacon", count=2, modules=(SPEED3, SPEED3)),))
    )
    # на каждый маяк: 2 × 0.5 = 1.0 скорости; ×1.5 (effectivity) × profile[2]=0.7071 × 2 маяка
    assert two.effects["speed"] == pytest.approx(2 * 1.5 * 0.7071 * 1.0)
    assert two.speed_multiplier == pytest.approx(1 + 2.1213, abs=1e-4)
    assert two.crafts_per_second == pytest.approx(2.5 * two.speed_multiplier)

    eight = calc.machine(
        MachineSetup(AM3, "electronic-circuit", beacons=(BeaconSetup("beacon", count=8, modules=(SPEED3, SPEED3)),))
    )
    # N=8 длиннее profile (4 элемента) — берётся последний (0.5)
    assert eight.effects["speed"] == pytest.approx(8 * 1.5 * 0.5 * 1.0)
    assert eight.speed_multiplier == pytest.approx(7.0)
    assert eight.crafts_per_second == pytest.approx(17.5)


def test_profile_counts_all_beacon_types_together(calc):
    one_kind = calc.machine(
        MachineSetup(AM3, "electronic-circuit", beacons=(BeaconSetup("beacon", count=2, modules=(SPEED3,)),))
    )
    split = calc.machine(
        MachineSetup(
            AM3,
            "electronic-circuit",
            beacons=(BeaconSetup("beacon", 1, (SPEED3,)), BeaconSetup("beacon", 1, (SPEED3,))),
        )
    )

    assert split.effects["speed"] == pytest.approx(one_kind.effects["speed"])


def test_beacon_effects_not_allowed_by_machine_are_ignored():
    def only_speed(raw):
        raw["entities"][AM3]["allowed_effects"] = ["speed"]

    calc = ProductionCalculator(make_data(only_speed))

    result = calc.machine(
        MachineSetup(AM3, "electronic-circuit", beacons=(BeaconSetup("beacon", 1, (SPEED3,)),))
    )

    assert result.effects["speed"] == pytest.approx(0.75)  # 0.5 × 1.5 × profile[1]=1
    assert result.effects["consumption"] == 0.0 and result.effects["quality"] == 0.0


def test_beacon_rejects_productivity_module(calc):
    with pytest.raises(ProductionError, match="не разрешён"):
        calc.machine(MachineSetup(AM3, "electronic-circuit", beacons=(BeaconSetup("beacon", 1, (PROD3,)),)))


def test_allow_productivity_false_zeroes_module_bonus_with_warning():
    def forbid(raw):
        raw["recipes"]["electronic-circuit"]["allow_productivity"] = False

    calc = ProductionCalculator(make_data(forbid))

    result = calc.machine(MachineSetup(AM3, "electronic-circuit", modules=(PROD3,) * 4))

    assert result.productivity == 0.0
    assert result.outputs["electronic-circuit"] == pytest.approx(1.0)  # скорость упала, бонуса нет
    assert any("allow_productivity=false" in w for w in result.warnings)


def test_base_effect_productivity_applies_even_when_recipe_disallows_module_bonus(calc):
    plain = calc.machine(MachineSetup("biochamber", "bio"))
    with_modules = calc.machine(MachineSetup("biochamber", "bio", modules=(PROD3,)))

    assert plain.crafts_per_second == pytest.approx(0.5)  # 2 / 4
    assert plain.productivity == pytest.approx(0.5)
    assert plain.outputs["bioflux"] == pytest.approx(0.5 * 1.5 * 2)
    assert with_modules.productivity == pytest.approx(0.5)  # бонус модуля отброшен, базовый остался
    assert any("allow_productivity=false" in w for w in with_modules.warnings)


def test_productivity_is_capped_by_recipe_maximum():
    def cap(raw):
        raw["recipes"]["electronic-circuit"]["maximum_productivity"] = 0.2

    result = ProductionCalculator(make_data(cap)).machine(MachineSetup(AM3, "electronic-circuit", modules=(PROD3,) * 4))

    assert result.productivity == pytest.approx(0.2)
    assert any("ограничена потолком" in w for w in result.warnings)


def test_default_productivity_cap_is_300_percent():
    def huge(raw):
        raw["modules"][PROD3]["effects"]["productivity"] = 2.0

    result = ProductionCalculator(make_data(huge)).machine(MachineSetup(AM3, "electronic-circuit", modules=(PROD3,) * 4))

    assert result.productivity == pytest.approx(3.0)


def test_speed_multiplier_has_a_floor_of_20_percent():
    def slow(raw):
        raw["modules"][PROD3]["effects"]["speed"] = -0.5

    result = ProductionCalculator(make_data(slow)).machine(MachineSetup(AM3, "electronic-circuit", modules=(PROD3,) * 4))

    assert result.effects["speed"] == pytest.approx(-2.0)
    assert result.speed_multiplier == pytest.approx(0.2)
    assert result.crafts_per_second == pytest.approx(1.25 * 0.2 / 0.5)


def test_machine_that_ignores_modules_warns():
    def deaf(raw):
        raw["entities"][AM3]["effect_receiver"]["uses_module_effects"] = False
        raw["entities"][AM3]["effect_receiver"]["uses_beacon_effects"] = False

    result = ProductionCalculator(make_data(deaf)).machine(
        MachineSetup(AM3, "electronic-circuit", modules=(SPEED3,), beacons=(BeaconSetup("beacon", 1, (SPEED3,)),))
    )

    assert result.speed_multiplier == 1.0
    assert len(result.warnings) == 2


def test_probabilistic_products(calc):
    def uranium_machine(raw):
        raw["entities"][AM3]["crafting_categories"].append("centrifuging")

    result = ProductionCalculator(make_data(uranium_machine)).machine(MachineSetup(AM3, "uranium-processing"))

    crafts = 1.25 / 12
    assert result.outputs["uranium-235"] == pytest.approx(crafts * 0.007)
    assert result.outputs["uranium-238"] == pytest.approx(crafts * 0.993)
    assert result.inputs["uranium-ore"] == pytest.approx(crafts * 10)


@pytest.mark.parametrize(
    "setup, message",
    [
        (MachineSetup("nope", "electronic-circuit"), "не найдена"),
        (MachineSetup(AM3, "nope"), "не найден"),
        (MachineSetup("lab", "electronic-circuit"), "crafting_speed"),
        (MachineSetup(AM3, "bio"), "категорию"),
        (MachineSetup(AM3, "electronic-circuit", modules=(SPEED3,) * 5), "слотов"),
        (MachineSetup(AM3, "electronic-circuit", modules=("nope",)), "модуль"),
        (MachineSetup(AM3, "electronic-circuit", beacons=(BeaconSetup("nope"),)), "маяк"),
        (MachineSetup(AM3, "electronic-circuit", beacons=(BeaconSetup("beacon", 1, (SPEED3,) * 3),)), "слотов"),
        (MachineSetup(AM3, "electronic-circuit", count=0), "count"),
        (MachineSetup(AM3, "rocket-part"), "категорию"),
    ],
)
def test_invalid_setups_raise(calc, setup, message):
    with pytest.raises(ProductionError, match=message):
        calc.machine(setup)


def test_recipe_without_energy_is_rejected():
    def no_energy(raw):
        raw["recipes"]["electronic-circuit"]["energy"] = None

    with pytest.raises(ProductionError, match="время"):
        ProductionCalculator(make_data(no_energy)).machine(MachineSetup(AM3, "electronic-circuit"))


def test_balance_reports_deficits_and_surpluses(calc):
    balance = calc.balance(
        [
            MachineSetup(AM3, "electronic-circuit"),
            MachineSetup(AM3, "advanced-circuit", count=2),
        ]
    )

    advanced_crafts = 2 * 1.25 / 6
    assert balance.produced["electronic-circuit"] == pytest.approx(2.5)
    assert balance.consumed["electronic-circuit"] == pytest.approx(2 * advanced_crafts)
    assert balance.net["electronic-circuit"] == pytest.approx(2.5 - 2 * advanced_crafts)
    assert balance.surpluses()["electronic-circuit"] > 0
    deficits = balance.deficits()
    assert deficits["iron-plate"] == pytest.approx(2.5)
    assert deficits["plastic-bar"] == pytest.approx(2 * advanced_crafts)
    assert "electronic-circuit" not in deficits


def test_balance_of_nothing_is_empty(calc):
    balance = calc.balance([])

    assert balance.net == {} and balance.deficits() == {}


# --- ErrorDetector ------------------------------------------------------------------------------


def ent(key, name=AM3, type_="assembling-machine", x=0.0, y=0.0, **extra):
    unit = int(key[1:]) if key[1:].isdigit() else None
    return {"key": key, "unit": unit, "name": name, "type": type_, "surface": 1, "x": x, "y": y, **extra}


def world_with(upserts=(), networks=None, alerts=None, tick=1000) -> WorldModel:
    world = WorldModel()
    world.apply(
        SnapshotDelta.model_validate(
            {
                "kind": "snapshot_delta",
                "tick": tick,
                "player": "P",
                "center": {"x": 0, "y": 0},
                "radius": 64,
                "upserts": list(upserts),
                "networks": networks,
                "alerts": alerts,
            }
        )
    )
    return world


def codes(findings):
    return [f.code for f in findings]


def test_healthy_factory_has_no_findings():
    world = world_with(
        [ent("u1", recipe="electronic-circuit", status="working", network=1)],
        networks=[{"id": 1, "generation": 100, "consumption": 80}],
    )

    assert ErrorDetector(world, make_data()).detect() == []


def test_detects_unpowered_and_low_power_machines():
    world = world_with(
        [
            ent("u1", recipe="electronic-circuit", status="no_power", network=3, x=5, y=6),
            ent("u2", recipe="electronic-circuit", status="low_power", network=3),
        ]
    )

    findings = ErrorDetector(world).detect()

    assert codes(findings) == ["NO_POWER", "LOW_POWER"]  # error раньше warning
    assert findings[0].severity == "error" and findings[1].severity == "warning"
    assert (findings[0].entity_key, findings[0].unit, findings[0].network) == ("u1", 1, 3)
    assert (findings[0].x, findings[0].y) == (5, 6)


def test_detects_machine_without_recipe_only_for_assemblers():
    world = world_with(
        [
            ent("u1", status="no_recipe"),
            ent("u2", name="stone-furnace", type_="furnace", status="no_ingredients"),
            ent("u3", name="lab", type_="lab"),
        ]
    )

    findings = ErrorDetector(world).detect()

    assert codes(findings) == ["NO_RECIPE"]
    assert findings[0].entity_key == "u1"


def test_detects_blocked_output():
    world = world_with([ent("u1", recipe="electronic-circuit", status="full_output")])

    findings = ErrorDetector(world).detect()

    assert codes(findings) == ["OUTPUT_BLOCKED"]
    assert findings[0].severity == "warning"


@pytest.mark.parametrize(
    "generation, consumption, expected",
    [
        (100, 100, None),  # норма
        (99.5, 100, None),  # ≥ 0.99 — не шум
        (90, 100, "warning"),
        (40, 100, "error"),
        (0, 100, "error"),
        (0, 0, None),  # нет нагрузки
    ],
)
def test_power_deficit_severity(generation, consumption, expected):
    world = world_with(
        [ent("u1", recipe="electronic-circuit", status="low_power", network=7)],
        networks=[{"id": 7, "generation": generation, "consumption": consumption}],
    )

    deficits = [f for f in ErrorDetector(world).detect() if f.code == "POWER_DEFICIT"]

    if expected is None:
        assert deficits == []
    else:
        assert len(deficits) == 1
        assert deficits[0].severity == expected and deficits[0].network == 7
        assert deficits[0].details["consumption"] == consumption
        assert deficits[0].details["low_power"] == 1


def test_stale_network_stats_are_ignored_unless_disabled():
    world = world_with(networks=[{"id": 7, "generation": 0, "consumption": 100}], tick=1000)
    world.apply(
        SnapshotDelta.model_validate(
            {"kind": "snapshot_delta", "tick": 1000 + 7200, "center": {"x": 0, "y": 0}, "radius": 64}
        )
    )

    assert ErrorDetector(world).detect() == []
    assert codes(ErrorDetector(world, stale_ticks=None).detect()) == ["POWER_DEFICIT"]


def test_alerts_become_findings_with_severity_and_entity_position():
    world = world_with(
        [ent("u9", name="wooden-chest", type_="container", x=11, y=12)],
        alerts=[
            {"type": "no_storage", "unit": 9, "entity": "assembling-machine-3"},
            {"type": "entity_destroyed", "x": 1, "y": 2},
            {"type": "something_new", "x": 3, "y": 4},
        ],
    )

    findings = ErrorDetector(world).detect()

    assert [(f.code, f.severity) for f in findings] == [("ALERT", "error"), ("ALERT", "warning"), ("ALERT", "info")]
    storage = next(f for f in findings if f.details["alert_type"] == "no_storage")
    assert storage.entity_key == "u9" and (storage.x, storage.y) == (11, 12)
    assert any("something_new" in f.message for f in findings)


def test_same_alert_seen_by_two_players_is_reported_once():
    world = world_with(alerts=[{"type": "no_storage", "unit": 5, "x": 1, "y": 1}])
    world.apply(
        SnapshotDelta.model_validate(
            {
                "kind": "snapshot_delta",
                "tick": 1001,
                "player": "Q",
                "center": {"x": 0, "y": 0},
                "radius": 64,
                "alerts": [{"type": "no_storage", "unit": 5, "x": 1, "y": 1}],
            }
        )
    )

    assert codes(ErrorDetector(world).detect()) == ["ALERT"]


def test_recipe_checks_need_prototype_data():
    world = world_with(
        [
            ent("u1", recipe="bio"),  # категория organic — AM3 не умеет
            ent("u2", recipe="no-such-recipe"),
            ent("u3", recipe="electronic-circuit"),
        ]
    )

    assert ErrorDetector(world).detect() == []  # без данных — молчим, а не гадаем
    findings = ErrorDetector(world, make_data()).detect()
    assert sorted(codes(findings)) == ["RECIPE_MISMATCH", "UNKNOWN_RECIPE"]
    assert {f.entity_key for f in findings} == {"u1", "u2"}
    assert next(f for f in findings if f.code == "UNKNOWN_RECIPE").severity == "info"


def test_findings_are_sorted_and_summary_counts_codes():
    world = world_with(
        [
            ent("u2", recipe="r", status="full_output"),
            ent("u1", recipe="r", status="no_power", network=1),
            ent("u3", status="no_power", network=1),
        ],
        networks=[{"id": 1, "generation": 0, "consumption": 10}],
        alerts=[{"type": "no_storage"}],
    )
    detector = ErrorDetector(world)

    findings = detector.detect()

    assert [f.severity for f in findings] == sorted((f.severity for f in findings), key={"error": 0, "warning": 1, "info": 2}.get)
    assert detector.summary() == {"NO_POWER": 2, "NO_RECIPE": 1, "POWER_DEFICIT": 1, "OUTPUT_BLOCKED": 1, "ALERT": 1}


def test_detector_follows_world_updates():
    world = world_with([ent("u1", recipe="r", status="no_power")])
    detector = ErrorDetector(world)
    assert codes(detector.detect()) == ["NO_POWER"]

    world.apply(
        SnapshotDelta.model_validate(
            {
                "kind": "snapshot_delta",
                "tick": 1100,
                "center": {"x": 0, "y": 0},
                "radius": 64,
                "upserts": [ent("u1", recipe="r", status="working")],
            }
        )
    )

    assert detector.detect() == []
