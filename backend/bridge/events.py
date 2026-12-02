"""Модели событий, которые мод пишет в script-output/factorio_ai/*.jsonl.

Контракт совпадает с mod/factorio_ai_assistant/control.lua. Неизвестные поля игнорируются,
чтобы новые версии мода не ломали старое приложение; обязательные поля проверяются строго.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class Position(BaseModel):
    model_config = ConfigDict(extra="ignore")

    x: float
    y: float


class EntityState(BaseModel):
    """Состояние одной сущности в дельта-снапшоте."""

    model_config = ConfigDict(extra="ignore")

    key: str
    unit: int | None = None
    name: str
    type: str | None = None
    surface: int | None = None
    x: float
    y: float
    direction: str | int | None = None
    recipe: str | None = None
    network: int | None = None
    status: str | int | None = None
    pickup: Position | None = None
    drop: Position | None = None
    # Манипуляторы: unit_number того, что берут / куда кладут.
    pickup_target: int | None = None
    drop_target: int | None = None
    # Конвейеры: "input"/"output" у подземных, приоритеты разделителей.
    belt_type: str | None = None
    input_priority: str | None = None
    output_priority: str | None = None


class NetworkState(BaseModel):
    """Статистика электросети за последние 5 с (единицы — как отдаёт LuaFlowStatistics)."""

    model_config = ConfigDict(extra="ignore")

    id: int
    generation: float = 0.0
    consumption: float = 0.0
    satisfaction: float | None = None


class AlertState(BaseModel):
    """Алерт игрока (нет хранилища, сущность уничтожена и т. д.)."""

    model_config = ConfigDict(extra="ignore")

    type: str
    surface: int | None = None
    x: float | None = None
    y: float | None = None
    entity: str | None = None
    unit: int | None = None
    tick: int | None = None


class ChatRequest(BaseModel):
    """Запрос из чата: команда /ai или сообщение, начинающееся с '@ai '."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["request"]
    id: int
    tick: int
    player: str = ""
    text: str


class SnapshotDelta(BaseModel):
    """Изменения вокруг игрока с прошлого скана."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["snapshot_delta"]
    tick: int
    player: str = ""
    surface: int | None = None
    center: Position
    radius: float
    upserts: list[EntityState] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    # None — поле отсутствует (старый мод): состояние в мире не трогаем. [] — «пусто сейчас».
    networks: list[NetworkState] | None = None
    alerts: list[AlertState] | None = None


BridgeEvent = Annotated[Union[ChatRequest, SnapshotDelta], Field(discriminator="kind")]

event_adapter: TypeAdapter[ChatRequest | SnapshotDelta] = TypeAdapter(BridgeEvent)
