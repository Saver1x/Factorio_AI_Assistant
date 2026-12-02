"""Цифровой двойник завода: накатывает дельта-снапшоты и отвечает на пространственные запросы.

Сущности хранятся по ключу снапшота (`u<unit_number>`), поэтому обновление и удаление — O(1).
Пространственный индекс — сетка ячеек CELL×CELL по поверхностям: поиск по радиусу/прямоугольнику
просматривает только ячейки, пересекающие область.

`removed` в дельте — реально уничтоженные сущности (мод не шлёт сущности, просто вышедшие из радиуса),
поэтому знание о заводе не пропадает, когда игрок отходит.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Iterable

from backend.bridge.events import SnapshotDelta
from backend.world.models import (
    NetworkSummary,
    PlayerPosition,
    PowerNetwork,
    WorldAlert,
    WorldEntity,
    WorldSummary,
)

CELL = 8.0
NO_POWER = "no_power"
LOW_POWER = "low_power"

_Cell = tuple[int, int, int]


class WorldModel:
    def __init__(self) -> None:
        self.entities: dict[str, WorldEntity] = {}
        self.networks: dict[int, PowerNetwork] = {}
        self.alerts: dict[str, list[WorldAlert]] = {}  # по игрокам: у каждого свой список алертов
        self.players: dict[str, PlayerPosition] = {}
        self.tick = 0
        self.deltas_applied = 0
        self._units: dict[int, str] = {}
        self._grid: dict[_Cell, set[str]] = defaultdict(set)

    # --- накат снапшотов ------------------------------------------------------------------------

    def apply(self, event: object) -> bool:
        """Применяет событие моста. Возвращает True, если мир изменился (ChatRequest игнорируется)."""
        if isinstance(event, SnapshotDelta):
            self.apply_delta(event)
            return True
        return False  # ChatRequest и неизвестные события мир не меняют

    def apply_all(self, events: Iterable[object]) -> int:
        return sum(1 for event in events if self.apply(event))

    def apply_delta(self, delta: SnapshotDelta) -> None:
        self.tick = max(self.tick, delta.tick)
        self.deltas_applied += 1
        if delta.player:
            known = self.players.get(delta.player)
            if known is None or delta.tick >= known.tick:
                self.players[delta.player] = PlayerPosition(
                    name=delta.player, surface=delta.surface, x=delta.center.x, y=delta.center.y, tick=delta.tick
                )

        for state in delta.upserts:
            self._upsert(WorldEntity(**state.model_dump(), tick=delta.tick, player=delta.player))
        for key in delta.removed:
            self._delete(key)

        if delta.networks is not None:
            for net in delta.networks:
                self.networks[net.id] = PowerNetwork(**net.model_dump(), tick=delta.tick)
        if delta.alerts is not None:
            self.alerts[delta.player] = [WorldAlert(**a.model_dump(), player=delta.player) for a in delta.alerts]

    def _cell(self, surface: int | None, x: float, y: float) -> _Cell:
        return (surface if surface is not None else 1, math.floor(x / CELL), math.floor(y / CELL))

    def _upsert(self, entity: WorldEntity) -> None:
        old = self.entities.get(entity.key)
        if old is not None:
            self._grid[self._cell(old.surface, old.x, old.y)].discard(entity.key)
            if old.unit is not None and old.unit != entity.unit:
                self._units.pop(old.unit, None)
        self.entities[entity.key] = entity
        self._grid[self._cell(entity.surface, entity.x, entity.y)].add(entity.key)
        if entity.unit is not None:
            self._units[entity.unit] = entity.key

    def _delete(self, key: str) -> None:
        entity = self.entities.pop(key, None)
        if entity is None:
            return
        cell = self._cell(entity.surface, entity.x, entity.y)
        bucket = self._grid.get(cell)
        if bucket is not None:
            bucket.discard(key)
            if not bucket:
                del self._grid[cell]
        if entity.unit is not None:
            self._units.pop(entity.unit, None)

    # --- доступ по ключу ------------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self.entities)

    def get(self, key: str) -> WorldEntity | None:
        return self.entities.get(key)

    def get_unit(self, unit: int) -> WorldEntity | None:
        key = self._units.get(unit)
        return self.entities.get(key) if key is not None else None

    # --- пространственные запросы ---------------------------------------------------------------

    def _candidates(self, surface: int, x1: float, y1: float, x2: float, y2: float) -> Iterable[WorldEntity]:
        cx1, cy1 = math.floor(x1 / CELL), math.floor(y1 / CELL)
        cx2, cy2 = math.floor(x2 / CELL), math.floor(y2 / CELL)
        for cx in range(cx1, cx2 + 1):
            for cy in range(cy1, cy2 + 1):
                for key in self._grid.get((surface, cx, cy), ()):
                    yield self.entities[key]

    def near(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        surface: int = 1,
        name: str | None = None,
        type: str | None = None,
    ) -> list[WorldEntity]:
        """Сущности в круге радиуса `radius` (включительно), ближайшие первыми."""
        if radius < 0:
            return []
        limit = radius * radius
        found: list[tuple[float, str, WorldEntity]] = []
        for entity in self._candidates(surface, x - radius, y - radius, x + radius, y + radius):
            if name is not None and entity.name != name:
                continue
            if type is not None and entity.type != type:
                continue
            dist = (entity.x - x) ** 2 + (entity.y - y) ** 2
            if dist <= limit:
                found.append((dist, entity.key, entity))
        found.sort(key=lambda item: (item[0], item[1]))
        return [entity for _, _, entity in found]

    def in_box(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        surface: int = 1,
        name: str | None = None,
        type: str | None = None,
    ) -> list[WorldEntity]:
        """Сущности в прямоугольнике (границы включительно), отсортированные по ключу."""
        left, right = sorted((x1, x2))
        top, bottom = sorted((y1, y2))
        found = [
            e
            for e in self._candidates(surface, left, top, right, bottom)
            if left <= e.x <= right
            and top <= e.y <= bottom
            and (name is None or e.name == name)
            and (type is None or e.type == type)
        ]
        return sorted(found, key=lambda e: e.key)

    def at(self, x: float, y: float, *, surface: int = 1, eps: float = 1e-6) -> list[WorldEntity]:
        """Сущности ровно в точке (центр сущности)."""
        return self.near(x, y, eps, surface=surface)

    # --- сводки ---------------------------------------------------------------------------------

    def all_alerts(self) -> list[WorldAlert]:
        return [alert for per_player in self.alerts.values() for alert in per_player]

    def alert_summary(self) -> dict[str, int]:
        return dict(Counter(alert.type for alert in self.all_alerts()))

    def network_summary(self) -> list[NetworkSummary]:
        members: dict[int, list[WorldEntity]] = defaultdict(list)
        for entity in self.entities.values():
            if entity.network is not None:
                members[entity.network].append(entity)
        out = []
        for net_id in sorted(set(members) | set(self.networks)):
            stats = self.networks.get(net_id)
            group = members.get(net_id, [])
            out.append(
                NetworkSummary(
                    id=net_id,
                    generation=stats.generation if stats else 0.0,
                    consumption=stats.consumption if stats else 0.0,
                    satisfaction=stats.effective_satisfaction if stats else 1.0,
                    tick=stats.tick if stats else 0,
                    entities=len(group),
                    no_power=sum(1 for e in group if e.status_name == NO_POWER),
                    low_power=sum(1 for e in group if e.status_name == LOW_POWER),
                )
            )
        return out

    def summary(self) -> WorldSummary:
        return WorldSummary(
            tick=self.tick,
            entities=len(self.entities),
            by_type=dict(sorted(Counter(e.type or "?" for e in self.entities.values()).items())),
            networks=self.network_summary(),
            alerts=self.alert_summary(),
        )
