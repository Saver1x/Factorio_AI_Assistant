"""Модели цифрового двойника завода."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from backend.bridge.events import AlertState, EntityState


class WorldEntity(EntityState):
    """Сущность в мире: состояние из снапшота + когда и по чьему скану обновлена."""

    tick: int = 0
    player: str = ""

    @property
    def status_name(self) -> str | None:
        return None if self.status is None else str(self.status)


class PlayerPosition(BaseModel):
    """Где игрок был в момент последнего снапшота (центр скана)."""

    name: str
    surface: int | None = None
    x: float
    y: float
    tick: int = 0


class WorldAlert(AlertState):
    player: str = ""


class PowerNetwork(BaseModel):
    """Последняя известная статистика электросети."""

    model_config = ConfigDict(extra="ignore")

    id: int
    generation: float = 0.0
    consumption: float = 0.0
    satisfaction: float | None = None
    tick: int = 0

    @property
    def effective_satisfaction(self) -> float:
        """Из мода, а если его нет — min(1, generation/consumption); без нагрузки — 1."""
        if self.satisfaction is not None:
            return self.satisfaction
        if self.consumption > 0:
            return min(1.0, self.generation / self.consumption)
        return 1.0


class NetworkSummary(BaseModel):
    id: int
    generation: float
    consumption: float
    satisfaction: float
    tick: int
    entities: int = 0
    no_power: int = 0
    low_power: int = 0


class WorldSummary(BaseModel):
    tick: int
    entities: int
    by_type: dict[str, int] = Field(default_factory=dict)
    networks: list[NetworkSummary] = Field(default_factory=list)
    alerts: dict[str, int] = Field(default_factory=dict)
