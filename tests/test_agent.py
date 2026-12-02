import json
from pathlib import Path

import pytest

from backend.agent import AssistantService, ProactiveMonitor, finding_key, split_reply
from backend.ai import AIRouter, Message, ToolCall
from backend.ai.base import AIError, AIProvider
from backend.ai.models import AIResponse
from backend.analysis import ErrorDetector
from backend.bridge import SnapshotDelta
from backend.bridge.rcon import RconError
from backend.world import WorldModel
from tests.test_analysis import AM3, ent, make_data, world_with


def L(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


class Scripted(AIProvider):
    name = "scripted"
    model = "scripted-model"

    def __init__(self, responses):
        self.responses = list(responses)
        self.seen: list[list[Message]] = []

    def complete(self, messages, tools=None, *, max_tokens=1024, temperature=None):
        self.seen.append(list(messages))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def reply(text="", calls=()):
    return AIResponse(text=text, tool_calls=list(calls), provider="scripted", model="scripted-model")


class FakeRcon:
    def __init__(self, fail=0, execute_reply=None):
        self.said: list[str] = []
        self.fail = fail
        self.closed = 0
        self.executed: list[str] = []
        self.execute_reply = execute_reply

    def reply(self, text):
        if self.fail:
            self.fail -= 1
            raise RconError("нет связи")
        self.said.append(text)

    def close(self):
        self.closed += 1


def make_service(tmp_path, responses, rcon=None, **kwargs):
    provider = Scripted(responses)
    router = AIRouter(cloud=[provider], mode="cloud_only")
    kwargs.setdefault("proactive", False)
    service = AssistantService(journal_dir=tmp_path, router=router, rcon=rcon, data=make_data(), **kwargs)
    return service, provider


def request(i, text="что с заводом?", player="P"):
    return {"kind": "request", "id": i, "tick": 10 * i, "player": player, "text": text}


# --- split_reply -------------------------------------------------------------------------------


def test_split_short_text_is_single_line():
    assert split_reply("всё хорошо") == ["всё хорошо"]
    assert split_reply("") == []


def test_split_long_text_is_numbered_and_bounded():
    text = " ".join(["слово"] * 200)
    parts = split_reply(text, limit=100, max_parts=4)
    assert len(parts) == 4
    assert all(len(p) <= 100 for p in parts)
    assert parts[0].startswith("(1/4) ") and parts[-1].startswith("(4/4) ") and parts[-1].endswith("…")


def test_split_hard_cuts_long_words_and_strips_control_chars():
    parts = split_reply("a" * 500 + "\x00\x07", limit=100, max_parts=10)
    assert all(len(p) <= 100 for p in parts)
    assert "\x00" not in "".join(parts)


def test_split_validates_arguments():
    with pytest.raises(ValueError):
        split_reply("x", limit=5)


# --- ProactiveMonitor --------------------------------------------------------------------------


def broken_world(tick=1000, n=1):
    return world_with([ent(f"u{i + 1}", recipe="electronic-circuit", status="no_power", network=1) for i in range(n)], tick=tick)


def advance(world, upserts, tick):
    world.apply(
        SnapshotDelta.model_validate(
            {"kind": "snapshot_delta", "tick": tick, "player": "P", "center": {"x": 0, "y": 0}, "radius": 64, "upserts": upserts}
        )
    )


def test_monitor_reports_once_then_respects_cooldown():
    world = broken_world()
    monitor = ProactiveMonitor(world, make_data(), cooldown_ticks=1000, global_gap_ticks=0)

    first = monitor.poll()
    assert first and "Проблема" in first[0].text or "Внимание" in first[0].text
    assert monitor.poll() == []
    world.tick = 1500
    assert monitor.poll() == []
    world.tick = 2100
    assert len(monitor.poll()) == len(first)


def test_monitor_groups_many_identical_findings():
    world = broken_world(n=6)
    notices = ProactiveMonitor(world, make_data(), global_gap_ticks=0).poll()
    assert len(notices) == 1 and "6 шт." in notices[0].text and len(notices[0].keys) == 6


def test_monitor_rearms_after_problem_clears_but_not_on_quick_flap():
    bad = [ent("u1", recipe="electronic-circuit", status="no_power", network=1)]
    good = [ent("u1", recipe="electronic-circuit", status="working", network=1)]

    world = broken_world()
    monitor = ProactiveMonitor(world, make_data(), cooldown_ticks=10**6, clear_ticks=500, global_gap_ticks=0)
    assert monitor.poll()
    advance(world, good, 1100)
    assert monitor.poll() == []
    advance(world, bad, 1200)
    assert monitor.poll() == []  # мигание быстрее clear_ticks — молчим

    world = broken_world()
    monitor = ProactiveMonitor(world, make_data(), cooldown_ticks=10**6, clear_ticks=100, global_gap_ticks=0)
    assert monitor.poll()
    advance(world, good, 1100)
    assert monitor.poll() == []  # кулдаун сброшен
    advance(world, bad, 1300)
    assert monitor.poll()

def test_monitor_global_gap_and_max_notices():
    world = broken_world(n=2)
    monitor = ProactiveMonitor(world, make_data(), group_threshold=10, max_notices=1, global_gap_ticks=600)
    assert len(monitor.poll()) == 1
    world.tick = 1100
    assert monitor.poll() == []  # пауза между сообщениями
    world.tick = 1700
    assert len(monitor.poll()) == 1  # вторая проблема, о которой ещё не говорили


def test_monitor_min_severity_filters_and_validates():
    with pytest.raises(ValueError):
        ProactiveMonitor(WorldModel(), min_severity="fatal")
    world = broken_world()
    findings = ErrorDetector(world, make_data()).detect()
    assert findings and finding_key(findings[0])[0] == findings[0].code
    assert ProactiveMonitor(world, make_data(), min_severity="error").threshold == 0


# --- AssistantService --------------------------------------------------------------------------


def test_service_answers_request_and_splits_reply(tmp_path):
    rcon = FakeRcon()
    service, provider = make_service(tmp_path, [reply(" ".join(["длинный"] * 100))], rcon=rcon, answer_backlog=True)
    (tmp_path / "requests.jsonl").write_bytes(L(request(1)))

    result = service.step()

    assert result.requests == 1 and result.replies == len(rcon.said) > 1
    assert all(len(line) <= 220 for line in rcon.said)
    assert "Игрок P" in provider.seen[0][-1].content


def test_service_skips_backlog_on_first_step_only(tmp_path):
    rcon = FakeRcon()
    service, _ = make_service(tmp_path, [reply("ответ")], rcon=rcon)
    (tmp_path / "requests.jsonl").write_bytes(L(request(1, "старое")))
    first = service.step()
    assert first.skipped_backlog == 1 and rcon.said == []
    with open(tmp_path / "requests.jsonl", "ab") as f:
        f.write(L(request(2, "новое")))
    second = service.step()
    assert second.requests == 1 and rcon.said == ["ответ"]


def test_service_updates_world_and_puts_player_position_in_context(tmp_path):
    service, provider = make_service(tmp_path, [reply("ок")], rcon=FakeRcon(), answer_backlog=True)
    delta = {"kind": "snapshot_delta", "tick": 5, "player": "P", "surface": 1, "center": {"x": 12, "y": -3}, "radius": 64,
             "upserts": [ent("u1", recipe="electronic-circuit", network=1)]}
    (tmp_path / "snapshots.jsonl").write_bytes(L(delta))
    (tmp_path / "requests.jsonl").write_bytes(L(request(1)))

    result = service.step()

    assert result.deltas == 1 and service.world.players["P"].x == 12
    assert "x=12" in provider.seen[0][-1].content


def test_service_ai_failure_gives_readable_message(tmp_path):
    rcon = FakeRcon()
    service, _ = make_service(tmp_path, [AIError("облако легло")], rcon=rcon, answer_backlog=True)
    (tmp_path / "requests.jsonl").write_bytes(L(request(1)))
    service.step()
    assert rcon.said and rcon.said[0].startswith("ИИ сейчас недоступен")


def test_service_keeps_replies_when_rcon_down_and_retries(tmp_path):
    rcon = FakeRcon(fail=1)
    service, _ = make_service(tmp_path, [reply("ответ")], rcon=rcon, answer_backlog=True)
    (tmp_path / "requests.jsonl").write_bytes(L(request(1)))

    first = service.step()
    assert first.errors and rcon.said == [] and service.pending_replies == 1 and rcon.closed == 1
    second = service.step()
    assert rcon.said == ["ответ"] and service.pending_replies == 0 and second.replies == 1


def test_service_without_rcon_queues_but_is_bounded(tmp_path):
    service, _ = make_service(tmp_path, [reply("a")], rcon=None, answer_backlog=True, outbox_limit=3)
    (tmp_path / "requests.jsonl").write_bytes(L(request(1)))
    service.step()
    assert service.pending_replies == 1


def test_service_history_is_kept_per_player(tmp_path):
    service, provider = make_service(tmp_path, [reply("раз"), reply("два")], rcon=FakeRcon(), answer_backlog=True)
    (tmp_path / "requests.jsonl").write_bytes(L(request(1, "первый")) + L(request(2, "второй")))
    service.step()
    second_call = provider.seen[1]
    assert any(m.content == "раз" for m in second_call)


def test_service_places_ghost_without_rcon_keeps_blueprint(tmp_path):
    call = ToolCall(id="c1", name="place_ghost", arguments={"name": "wooden-chest", "x": 1.5, "y": 2.5})
    service, _ = make_service(tmp_path, [reply("", [call]), reply("Поставил.")], rcon=FakeRcon(), answer_backlog=True)
    (tmp_path / "requests.jsonl").write_bytes(L(request(1, "поставь сундук")))

    service.step()

    assert service.last_blueprint and service.last_blueprint.startswith("0")
    assert service.builder.undelivered == []


def test_service_sends_proactive_notices(tmp_path):
    rcon = FakeRcon()
    service, _ = make_service(tmp_path, [], rcon=rcon, proactive=True)
    delta = {"kind": "snapshot_delta", "tick": 1000, "player": "P", "surface": 1, "center": {"x": 0, "y": 0}, "radius": 64,
             "upserts": [ent("u1", recipe="electronic-circuit", status="no_power", network=1)]}
    (tmp_path / "snapshots.jsonl").write_bytes(L(delta))

    result = service.step()

    assert result.proactive >= 1 and rcon.said


def test_service_serve_stops_and_survives_errors(tmp_path):
    import threading

    service, _ = make_service(tmp_path, [], rcon=FakeRcon())
    calls = {"n": 0}
    stop = threading.Event()

    def boom():
        calls["n"] += 1
        if calls["n"] >= 2:
            stop.set()
        raise RuntimeError("x")

    service.step = boom  # type: ignore[method-assign]
    service.serve(stop, interval=0)
    assert calls["n"] == 2
