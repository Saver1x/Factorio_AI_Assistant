"""Pydantic-модели prototypes.json (экспорт прототипов Factorio 2.0 из control.lua).

Lua-таблица без элементов сериализуется как [] — поэтому все «словарные» поля принимают пустой список
как пустой словарь (validator _empty_list_is_dict).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _empty_list_is_dict(value: Any) -> Any:
    if isinstance(value, list) and not value:
        return {}
    return value


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Point(_Model):
    x: float
    y: float


class BoundingBox(_Model):
    left_top: Point
    right_bottom: Point

    @property
    def width(self) -> float:
        return self.right_bottom.x - self.left_top.x

    @property
    def height(self) -> float:
        return self.right_bottom.y - self.left_top.y


class Effects(_Model):
    speed: float = 0.0
    consumption: float = 0.0
    productivity: float = 0.0
    pollution: float = 0.0
    quality: float = 0.0

    @model_validator(mode="before")
    @classmethod
    def _empty(cls, value: Any) -> Any:
        return _empty_list_is_dict(value)


class ItemStack(_Model):
    type: str = "item"
    name: str
    amount: float | None = None
    probability: float | None = None


class Recipe(_Model):
    name: str
    category: str | None = None
    energy: float | None = None
    allow_productivity: bool = False
    maximum_productivity: float | None = None
    ingredients: list[ItemStack] = Field(default_factory=list)
    products: list[ItemStack] = Field(default_factory=list)


class EffectReceiver(_Model):
    base_effect: Effects = Field(default_factory=Effects)
    uses_module_effects: bool = True
    uses_beacon_effects: bool = True
    uses_surface_effects: bool = True

    @field_validator("base_effect", mode="before")
    @classmethod
    def _base(cls, value: Any) -> Any:
        return {} if value is None else _empty_list_is_dict(value)


class Entity(_Model):
    name: str
    type: str
    crafting_speed: float | None = None
    collision_box: BoundingBox | None = None
    module_slots: int | None = None
    allowed_effects: list[str] = Field(default_factory=list)
    crafting_categories: list[str] = Field(default_factory=list)
    effect_receiver: EffectReceiver | None = None


class Module(_Model):
    name: str
    category: str | None = None
    tier: int | None = None
    effects: Effects = Field(default_factory=Effects)

    @field_validator("effects", mode="before")
    @classmethod
    def _effects(cls, value: Any) -> Any:
        return {} if value is None else _empty_list_is_dict(value)


class Beacon(_Model):
    name: str
    supply_area_distance: float | None = None
    distribution_effectivity: float | None = None
    module_slots: int | None = None
    profile: list[float] = Field(default_factory=list)
    allowed_effects: list[str] = Field(default_factory=list)


class PrototypeData(_Model):
    """Содержимое prototypes.json."""

    kind: Literal["prototypes"]
    version: int
    mod_version: str | None = None
    game_version: str | None = None
    mods: dict[str, str] = Field(default_factory=dict)
    recipes: dict[str, Recipe] = Field(default_factory=dict)
    entities: dict[str, Entity] = Field(default_factory=dict)
    modules: dict[str, Module] = Field(default_factory=dict)
    beacons: dict[str, Beacon] = Field(default_factory=dict)

    @field_validator("mods", "recipes", "entities", "modules", "beacons", mode="before")
    @classmethod
    def _maps(cls, value: Any) -> Any:
        return _empty_list_is_dict(value)

    def recipe(self, name: str) -> Recipe | None:
        return self.recipes.get(name)

    def productivity_recipes(self) -> list[str]:
        """Имена рецептов, на которые действует бонус продуктивности (allow_productivity)."""
        return sorted(name for name, recipe in self.recipes.items() if recipe.allow_productivity)
