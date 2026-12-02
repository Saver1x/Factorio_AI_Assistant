import json
from pathlib import Path

import pytest

from backend.factorio_data import PrototypesError, load_prototypes, parse_prototypes

FIXTURE = Path(__file__).parent / "fixtures" / "prototypes_factorio_2_0.json"


@pytest.fixture
def raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_loads_fixture():
    data = load_prototypes(FIXTURE)

    assert data.game_version == "2.0.55"
    assert data.mods["space-age"] == "2.0.55"
    assert len(data.recipes) == 3
    assert set(data.entities) == {"assembling-machine-3", "biochamber", "lab"}
    assert set(data.beacons) == {"beacon"}
    assert set(data.modules) == {"speed-module-3", "productivity-module-3"}


def test_recipe_allow_productivity_and_stacks():
    data = load_prototypes(FIXTURE)

    circuit = data.recipe("electronic-circuit")
    assert circuit is not None
    assert circuit.allow_productivity is True
    assert circuit.maximum_productivity == 3.0
    assert [(i.name, i.amount) for i in circuit.ingredients] == [("iron-plate", 1), ("copper-cable", 3)]
    assert data.recipes["rocket-part"].allow_productivity is False
    assert data.productivity_recipes() == ["electronic-circuit", "uranium-processing"]
    probabilities = [p.probability for p in data.recipes["uranium-processing"].products]
    assert probabilities == [0.007, 0.993]
    assert data.recipe("nope") is None


def test_entity_fields_and_empty_list_base_effect():
    data = load_prototypes(FIXTURE)

    machine = data.entities["assembling-machine-3"]
    assert machine.crafting_speed == 1.25
    assert machine.collision_box is not None
    assert machine.collision_box.width == pytest.approx(2.4)
    assert machine.collision_box.height == pytest.approx(2.4)
    assert machine.module_slots == 4
    assert machine.effect_receiver is not None
    # Lua-пустая таблица пришла как [] и стала нулевыми эффектами
    assert machine.effect_receiver.base_effect.productivity == 0.0

    biochamber = data.entities["biochamber"]
    assert biochamber.effect_receiver is not None
    assert biochamber.effect_receiver.base_effect.productivity == 0.5
    assert data.entities["lab"].crafting_speed is None
    assert data.entities["lab"].allowed_effects == []


def test_beacon_and_modules():
    data = load_prototypes(FIXTURE)

    beacon = data.beacons["beacon"]
    assert beacon.supply_area_distance == 3
    assert beacon.distribution_effectivity == 1.5
    assert beacon.profile[:2] == [1, 0.7071]
    speed = data.modules["speed-module-3"]
    assert speed.tier == 3
    assert speed.effects.speed == 0.5
    assert speed.effects.quality == -0.25
    assert data.modules["productivity-module-3"].effects.productivity == 0.1


def test_empty_lua_tables_serialized_as_lists(raw: dict):
    raw["recipes"] = []
    raw["modules"] = []
    raw["mods"] = []

    data = parse_prototypes(raw)

    assert data.recipes == {} and data.modules == {} and data.mods == {}
    assert data.entities  # остальное не потеряно


def test_unknown_fields_are_ignored(raw: dict):
    raw["future"] = {"x": 1}
    raw["entities"]["lab"]["future_field"] = 1

    assert parse_prototypes(raw).entities["lab"].type == "lab"


def test_bom_is_tolerated(tmp_path: Path):
    path = tmp_path / "prototypes.json"
    path.write_bytes(b"\xef\xbb\xbf" + FIXTURE.read_bytes())

    assert load_prototypes(path).version == 1


def test_missing_file(tmp_path: Path):
    with pytest.raises(PrototypesError, match="не знайдено"):
        load_prototypes(tmp_path / "prototypes.json")


def test_invalid_json(tmp_path: Path):
    path = tmp_path / "prototypes.json"
    path.write_text("{ не json", encoding="utf-8")

    with pytest.raises(PrototypesError, match="JSON"):
        load_prototypes(path)


def test_not_an_object():
    with pytest.raises(PrototypesError):
        parse_prototypes([1, 2, 3])


def test_wrong_kind_or_missing_required_field(raw: dict):
    bad_kind = {**raw, "kind": "snapshot_delta"}
    with pytest.raises(PrototypesError):
        parse_prototypes(bad_kind)

    del raw["entities"]["lab"]["type"]
    with pytest.raises(PrototypesError):
        parse_prototypes(raw)


def test_unsupported_version(raw: dict):
    raw["version"] = 99

    with pytest.raises(PrototypesError, match="версія"):
        parse_prototypes(raw)


def test_default_path_follows_appdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    target = tmp_path / "Factorio" / "script-output" / "factorio_ai"
    target.mkdir(parents=True)
    (target / "prototypes.json").write_bytes(FIXTURE.read_bytes())

    assert load_prototypes().game_version == "2.0.55"
