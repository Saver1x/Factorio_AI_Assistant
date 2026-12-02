import json
from pathlib import Path

import pytest

from backend.bridge import ChatRequest, JournalReader, SnapshotDelta, default_script_output


def _line(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


def _request(i: int, text: str = "привіт") -> dict:
    return {"kind": "request", "id": i, "tick": 100 * i, "player": "Saver", "text": text}


def _delta(**overrides) -> dict:
    base = {
        "kind": "snapshot_delta",
        "tick": 600,
        "player": "Saver",
        "surface": 1,
        "center": {"x": 0.0, "y": 0.0},
        "radius": 64,
        "upserts": [
            {
                "key": "u42",
                "unit": 42,
                "name": "assembling-machine-2",
                "type": "assembling-machine",
                "surface": 1,
                "x": 3.5,
                "y": -2.5,
                "direction": "north",
                "recipe": "electronic-circuit",
                "network": 7,
                "status": "no_power",
            },
            {
                "key": "u43",
                "unit": 43,
                "name": "inserter",
                "type": "inserter",
                "x": 1.0,
                "y": 1.0,
                "pickup": {"x": 0.5, "y": 1.0},
                "drop": {"x": 1.5, "y": 1.0},
            },
        ],
        "removed": ["u7"],
    }
    base.update(overrides)
    return base


def test_empty_directory_yields_nothing(tmp_path: Path):
    reader = JournalReader(tmp_path)
    assert reader.poll() == []
    assert reader.skipped == 0


def test_missing_directory_is_not_an_error(tmp_path: Path):
    reader = JournalReader(tmp_path / "does-not-exist")
    assert reader.poll() == []


def test_chat_request_is_parsed(tmp_path: Path):
    (tmp_path / "requests.jsonl").write_bytes(_line(_request(1, "що зупиняє лінію?")))

    events = JournalReader(tmp_path).poll()

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, ChatRequest)
    assert event.id == 1
    assert event.text == "що зупиняє лінію?"
    assert event.player == "Saver"


def test_poll_returns_only_new_lines(tmp_path: Path):
    path = tmp_path / "requests.jsonl"
    path.write_bytes(_line(_request(1)))
    reader = JournalReader(tmp_path)

    assert [e.id for e in reader.poll()] == [1]
    assert reader.poll() == []

    with path.open("ab") as fh:
        fh.write(_line(_request(2)))
    assert [e.id for e in reader.poll()] == [2]


def test_partial_last_line_waits_for_newline(tmp_path: Path):
    path = tmp_path / "requests.jsonl"
    full = _line(_request(1))
    tail = _line(_request(2))
    path.write_bytes(full + tail[:-1])  # без завершального \n
    reader = JournalReader(tmp_path)

    assert [e.id for e in reader.poll()] == [1]

    with path.open("ab") as fh:
        fh.write(tail[-1:])
    assert [e.id for e in reader.poll()] == [2]


def test_bad_lines_are_skipped_and_counted(tmp_path: Path):
    path = tmp_path / "requests.jsonl"
    path.write_bytes(
        b"not json at all\n"
        + _line({"kind": "unknown_event", "x": 1})
        + _line({"kind": "request", "id": "не число", "tick": 1, "text": "x"})
        + _line(_request(3))
    )
    reader = JournalReader(tmp_path)

    events = reader.poll()

    assert [e.id for e in events] == [3]
    assert reader.skipped == 3


def test_snapshot_delta_is_parsed_with_entities(tmp_path: Path):
    (tmp_path / "snapshots.jsonl").write_bytes(_line(_delta()))

    events = JournalReader(tmp_path).poll()

    assert len(events) == 1
    delta = events[0]
    assert isinstance(delta, SnapshotDelta)
    assert delta.radius == 64
    assert delta.removed == ["u7"]
    machine, inserter = delta.upserts
    assert machine.recipe == "electronic-circuit"
    assert machine.network == 7
    assert machine.status == "no_power"
    assert machine.pickup is None
    assert inserter.pickup is not None and inserter.pickup.x == 0.5
    assert inserter.drop is not None and inserter.drop.x == 1.5


def test_unknown_fields_are_ignored(tmp_path: Path):
    obj = _request(5)
    obj["future_field"] = {"anything": True}
    (tmp_path / "requests.jsonl").write_bytes(_line(obj))

    events = JournalReader(tmp_path).poll()

    assert [e.id for e in events] == [5]


def test_truncated_file_is_read_from_start(tmp_path: Path):
    path = tmp_path / "requests.jsonl"
    path.write_bytes(_line(_request(1, "довгий-довгий текст для зсуву")) + _line(_request(2)))
    reader = JournalReader(tmp_path)
    assert [e.id for e in reader.poll()] == [1, 2]

    path.write_bytes(_line(_request(9)))  # файл переписано коротшим
    assert [e.id for e in reader.poll()] == [9]


def test_both_journals_are_read_in_one_poll(tmp_path: Path):
    (tmp_path / "requests.jsonl").write_bytes(_line(_request(1)))
    (tmp_path / "snapshots.jsonl").write_bytes(_line(_delta()))

    kinds = sorted(type(e).__name__ for e in JournalReader(tmp_path).poll())

    assert kinds == ["ChatRequest", "SnapshotDelta"]


def test_default_script_output_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("APPDATA", str(tmp_path))

    path = default_script_output()

    assert path == tmp_path / "Factorio" / "script-output" / "factorio_ai"
