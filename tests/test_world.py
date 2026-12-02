import json
from pathlib import Path

import pytest

from backend.bridge import ChatRequest, JournalReader, SnapshotDelta
from backend.world import WorldModel


def ent(key: str, x: float = 0.0, y: float = 0.0, name: str = "assembling-machine-2", **extra) -> dict:
    unit = int(key[1:]) if key.startswith("u") and key[1:].isdigit() else None
    return {"key": key, "unit": unit, "name": name, "type": extra.pop("type", "assembling-machine"), "surface": extra.pop("surface", 1), "x": x, "y": y, **extra}


def delta(tick: int = 100, player: str = "P", upserts=(), removed=(), **extra) -> SnapshotDelta:
    return SnapshotDelta.model_validate(
        {
            "kind": "snapshot_delta",
            "tick": tick,
            "player": player,
            "surface": 1,
            "center": {"x": 0, "y": 0},
            "radius": 64,
            "upserts": list(upserts),
            "removed": list(removed),
            **extra,
        }
    )


def test_upsert_and_lookup_by_key_and_unit():
    world = WorldModel()

    world.apply(delta(upserts=[ent("u1", 3, 4), ent("u2", 10, 10, name="inserter", type="inserter")]))

    assert len(world) == 2
    assert world.get("u1").x == 3
    assert world.get_unit(2).name == "inserter"
    assert world.get_unit(99) is None
    assert world.get("u1").player == "P" and world.get("u1").tick == 100


def test_upsert_updates_existing_entity_and_moves_it_in_the_index():
    world = WorldModel()
    world.apply(delta(upserts=[ent("u1", 1, 1, recipe="a")]))

    world.apply(delta(tick=200, upserts=[ent("u1", 50, 50, recipe="b")]))

    assert len(world) == 1
    assert world.get("u1").recipe == "b"
    assert world.get("u1").tick == 200
    assert world.near(1, 1, 5) == []  # старая ячейка очищена
    assert [e.key for e in world.near(50, 50, 1)] == ["u1"]


def test_removed_deletes_by_key_and_clears_unit_index():
    world = WorldModel()
    world.apply(delta(upserts=[ent("u1"), ent("u2", 5, 5)]))

    world.apply(delta(tick=101, removed=["u1", "u-unknown"]))

    assert world.get("u1") is None and world.get_unit(1) is None
    assert [e.key for e in world.near(0, 0, 100)] == ["u2"]


def test_near_is_sorted_by_distance_and_inclusive():
    world = WorldModel()
    world.apply(delta(upserts=[ent("u1", 3, 0), ent("u2", 1, 0), ent("u3", 5, 0), ent("u4", 6, 0)]))

    assert [e.key for e in world.near(0, 0, 5)] == ["u2", "u1", "u3"]  # 5.0 включительно, 6 — нет
    assert world.near(0, 0, -1) == []


def test_near_filters_by_name_type_and_surface():
    world = WorldModel()
    world.apply(
        delta(
            upserts=[
                ent("u1", 1, 1),
                ent("u2", 2, 2, name="inserter", type="inserter"),
                ent("u3", 1, 2, surface=2),
            ]
        )
    )

    assert [e.key for e in world.near(0, 0, 10, name="inserter")] == ["u2"]
    assert [e.key for e in world.near(0, 0, 10, type="assembling-machine")] == ["u1"]
    assert [e.key for e in world.near(0, 0, 10, surface=2)] == ["u3"]


def test_spatial_queries_across_cell_boundaries_and_negative_coordinates():
    world = WorldModel()
    world.apply(delta(upserts=[ent("u1", -0.5, -0.5), ent("u2", 7.9, 8.1), ent("u3", -8.5, 0), ent("u4", 100, 100)]))

    assert {e.key for e in world.near(0, 0, 12)} == {"u1", "u2", "u3"}  # u2 в 11.3 от центра, u4 — далеко
    assert [e.key for e in world.in_box(-9, -1, 8, 9)] == ["u1", "u2", "u3"]
    assert [e.key for e in world.in_box(8, 9, -9, -1)] == ["u1", "u2", "u3"]  # углы в любом порядке
    assert [e.key for e in world.at(100, 100)] == ["u4"]
    assert world.at(100, 101) == []


def test_index_matches_brute_force():
    world = WorldModel()
    points = [(((i * 37) % 101) - 50.0, ((i * 53) % 97) - 48.0) for i in range(300)]
    world.apply(delta(upserts=[ent(f"u{i}", x, y) for i, (x, y) in enumerate(points, start=1)]))

    cx, cy, r = 3.0, -4.0, 17.5
    expected = sorted(f"u{i}" for i, (x, y) in enumerate(points, start=1) if (x - cx) ** 2 + (y - cy) ** 2 <= r * r)

    assert sorted(e.key for e in world.near(cx, cy, r)) == expected


def test_entity_without_unit_number_is_keyed_by_position_key():
    world = WorldModel()
    world.apply(delta(upserts=[ent("stone-wall@1:2,3", 2, 3, name="stone-wall", type="wall")]))

    assert world.get("stone-wall@1:2,3").unit is None
    world.apply(delta(removed=["stone-wall@1:2,3"]))
    assert len(world) == 0


def test_networks_are_stored_and_effective_satisfaction():
    world = WorldModel()

    world.apply(
        delta(
            tick=300,
            networks=[
                {"id": 7, "generation": 50, "consumption": 100},
                {"id": 8, "generation": 10, "consumption": 10, "satisfaction": 0.8},
                {"id": 9, "generation": 0, "consumption": 0},
            ],
        )
    )

    assert world.networks[7].effective_satisfaction == 0.5  # посчитано из generation/consumption
    assert world.networks[8].effective_satisfaction == 0.8  # значение мода важнее
    assert world.networks[9].effective_satisfaction == 1.0  # нет нагрузки
    assert world.networks[7].tick == 300


def test_network_summary_counts_unpowered_machines():
    world = WorldModel()
    world.apply(
        delta(
            upserts=[
                ent("u1", network=7, status="working"),
                ent("u2", network=7, status="no_power"),
                ent("u3", network=7, status="low_power"),
                ent("u4", network=8, status="working"),
                ent("u5", status="working"),  # вне сети
            ],
            networks=[{"id": 7, "generation": 1, "consumption": 4}],
        )
    )

    summary = {s.id: s for s in world.network_summary()}

    assert summary[7].entities == 3 and summary[7].no_power == 1 and summary[7].low_power == 1
    assert summary[7].satisfaction == 0.25
    assert summary[8].entities == 1 and summary[8].satisfaction == 1.0  # статистики нет — не выдумываем дефицит


def test_alerts_are_replaced_per_player_and_kept_when_field_absent():
    world = WorldModel()
    world.apply(delta(player="A", alerts=[{"type": "no_storage", "unit": 1}, {"type": "entity_destroyed"}]))
    world.apply(delta(player="B", alerts=[{"type": "no_storage"}]))
    assert world.alert_summary() == {"no_storage": 2, "entity_destroyed": 1}

    world.apply(delta(tick=200, player="A"))  # поле alerts отсутствует — состояние не трогаем
    assert world.alert_summary() == {"no_storage": 2, "entity_destroyed": 1}

    world.apply(delta(tick=300, player="A", alerts=[]))  # [] — «алертов больше нет»
    assert world.alert_summary() == {"no_storage": 1}


def test_apply_ignores_chat_requests_and_reports_change():
    world = WorldModel()
    request = ChatRequest(kind="request", id=1, tick=1, player="P", text="привіт")

    assert world.apply(request) is False
    assert world.apply(delta(upserts=[ent("u1")])) is True
    assert world.apply_all([request, delta(upserts=[ent("u2")]), delta(upserts=[ent("u3")])]) == 2
    assert world.deltas_applied == 3


def test_summary_and_tick():
    world = WorldModel()
    world.apply(delta(tick=50, upserts=[ent("u1"), ent("u2", type="inserter")]))
    world.apply(delta(tick=40))  # отставший по тикам не откатывает время мира

    summary = world.summary()

    assert summary.tick == 50
    assert summary.entities == 2
    assert summary.by_type == {"assembling-machine": 1, "inserter": 1}


def test_belts_and_inserters_keep_direction_and_targets():
    world = WorldModel()
    world.apply(
        delta(
            upserts=[
                ent("u10", 0, 0, name="inserter", type="inserter", direction="east",
                    pickup={"x": -1, "y": 0}, drop={"x": 1, "y": 0}, pickup_target=11, drop_target=12),
                ent("u11", -1, 0, name="transport-belt", type="transport-belt", direction="east"),
                ent("u13", 5, 5, name="underground-belt", type="underground-belt", belt_type="input"),
                ent("u14", 6, 5, name="splitter", type="splitter", input_priority="left", output_priority="right"),
            ]
        )
    )

    inserter = world.get_unit(10)
    assert (inserter.pickup.x, inserter.drop.x) == (-1, 1)
    assert world.get_unit(inserter.pickup_target).name == "transport-belt"
    assert world.get_unit(inserter.drop_target) is None  # цель вне известного мира
    assert world.get_unit(13).belt_type == "input"
    assert world.get_unit(14).output_priority == "right"


def test_replay_from_journal_file(tmp_path: Path):
    lines = [
        delta(tick=10, upserts=[ent("u1", 1, 1, status="no_power")], alerts=[{"type": "no_storage"}]).model_dump_json(),
        delta(tick=20, upserts=[ent("u2", 2, 2)], removed=["u1"]).model_dump_json(),
    ]
    (tmp_path / "snapshots.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    world = WorldModel()

    world.apply_all(JournalReader(tmp_path).poll())

    assert sorted(world.entities) == ["u2"]
    assert world.tick == 20
    assert world.alert_summary() == {"no_storage": 1}


def test_lua_style_empty_removed_and_missing_optional_fields():
    raw = json.loads('{"kind":"snapshot_delta","tick":1,"center":{"x":0,"y":0},"radius":64,"upserts":[],"removed":[]}')

    world = WorldModel()
    world.apply(SnapshotDelta.model_validate(raw))

    assert len(world) == 0 and world.networks == {} and world.alerts == {}
    with pytest.raises(Exception):
        SnapshotDelta.model_validate({**raw, "center": None})
