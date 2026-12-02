"""Детерминированный расчёт производства/потребления по PrototypeData (Factorio 2.0).

Считает точный код, а не LLM «на глаз». Правила (Factorio 2.0):
- Эффекты машины = effect_receiver.base_effect + модули в машине + модули в маяках.
- Маяк передаёт эффекты своих модулей × distribution_effectivity; при N маяках в зоне действия каждый
  вносит вклад × profile[N] (для N больше длины profile берётся последний элемент). Итог от маяков одного
  типа: N × profile[N] × distribution_effectivity × сумма эффектов модулей одного маяка.
- Эффекты, которых нет в allowed_effects машины (если список задан), от маяков не применяются.
- Скорость: множитель = max(1 + speed, 0.2) (минимум 20 %). Потребление энергии — аналогично (0.2).
- Продуктивность: не меньше 0; бонус от модулей и маяков действует только при recipe.allow_productivity,
  иначе обнуляется (warning); потолок — recipe.maximum_productivity (по умолчанию 3.0 = +300 %).
  base_effect.productivity применяется всегда (допущение: это свойство самой машины).
- Крафтов/с = число машин × crafting_speed × множитель скорости / recipe.energy.
  Продукты/с = крафтов/с × (1 + продуктивность) × amount × probability. Ингредиенты/с = крафтов/с × amount
  (продуктивность расход ингредиентов не увеличивает).
Качество (quality) в расчёте не учитывается; потребление энергии машин в PrototypeData не экспортируется.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from backend.factorio_data.models import Beacon, Effects, Entity, PrototypeData, Recipe

EFFECT_NAMES = ("speed", "consumption", "productivity", "pollution", "quality")
MIN_MULTIPLIER = 0.2
DEFAULT_MAX_PRODUCTIVITY = 3.0
_EPS = 1e-12


class ProductionError(ValueError):
    """Недопустимая или неизвестная конфигурация машины."""


@dataclass(frozen=True)
class BeaconSetup:
    """Маяки одного типа в зоне действия машины: `count` штук, в каждом одинаковый набор модулей."""

    beacon: str
    count: int = 1
    modules: tuple[str, ...] = ()


@dataclass(frozen=True)
class MachineSetup:
    """`count` одинаковых машин: рецепт, модули в машине и маяки, действующие на каждую."""

    entity: str
    recipe: str
    modules: tuple[str, ...] = ()
    beacons: tuple[BeaconSetup, ...] = ()
    count: int = 1


@dataclass
class MachineResult:
    setup: MachineSetup
    effects: dict[str, float]  # сумма эффектов до ограничений
    speed_multiplier: float
    consumption_multiplier: float
    productivity: float  # применённый бонус (после ограничений)
    crafts_per_second: float  # на все `count` машин
    inputs: dict[str, float]  # предмет → в секунду, на все машины
    outputs: dict[str, float]
    warnings: list[str] = field(default_factory=list)


@dataclass
class Balance:
    produced: dict[str, float]
    consumed: dict[str, float]

    @property
    def net(self) -> dict[str, float]:
        names = sorted(set(self.produced) | set(self.consumed))
        return {n: self.produced.get(n, 0.0) - self.consumed.get(n, 0.0) for n in names}

    def deficits(self) -> dict[str, float]:
        """Предметы, которых потребляется больше, чем производится (значение — нехватка/с, > 0)."""
        return {n: -v for n, v in self.net.items() if v < -_EPS}

    def surpluses(self) -> dict[str, float]:
        return {n: v for n, v in self.net.items() if v > _EPS}


def _zero() -> dict[str, float]:
    return {name: 0.0 for name in EFFECT_NAMES}


def _add(total: dict[str, float], effects: Effects, factor: float = 1.0, allowed: set[str] | None = None) -> None:
    for name in EFFECT_NAMES:
        if allowed is not None and name not in allowed:
            continue
        total[name] += getattr(effects, name) * factor


def _profile_factor(profile: list[float], count: int) -> float:
    if not profile:
        return 1.0
    return profile[min(count, len(profile)) - 1]


class ProductionCalculator:
    def __init__(self, data: PrototypeData) -> None:
        self.data = data

    # --- поиск прототипов -----------------------------------------------------------------------

    def _entity(self, name: str) -> Entity:
        entity = self.data.entities.get(name)
        if entity is None:
            raise ProductionError(f"машина {name!r} не найдена в прототипах")
        if entity.crafting_speed is None:
            raise ProductionError(f"{name!r} не имеет crafting_speed — это не производящая машина")
        return entity

    def _recipe(self, name: str) -> Recipe:
        recipe = self.data.recipes.get(name)
        if recipe is None:
            raise ProductionError(f"рецепт {name!r} не найден в прототипах")
        if not recipe.energy or recipe.energy <= 0:
            raise ProductionError(f"у рецепта {name!r} не задано время крафта")
        return recipe

    def _beacon(self, name: str) -> Beacon:
        beacon = self.data.beacons.get(name)
        if beacon is None:
            raise ProductionError(f"маяк {name!r} не найден в прототипах")
        if beacon.distribution_effectivity is None:
            raise ProductionError(f"у маяка {name!r} не задан distribution_effectivity")
        return beacon

    def _module_sum(self, modules: tuple[str, ...], slots: int | None, allowed: list[str], owner: str) -> dict[str, float]:
        if slots is not None and len(modules) > slots:
            raise ProductionError(f"{owner}: модулей {len(modules)}, а слотов {slots}")
        total = _zero()
        for module_name in modules:
            module = self.data.modules.get(module_name)
            if module is None:
                raise ProductionError(f"модуль {module_name!r} не найден в прототипах")
            _add(total, module.effects)
            if allowed:
                for effect in EFFECT_NAMES:
                    if effect not in allowed and abs(getattr(module.effects, effect)) > _EPS:
                        raise ProductionError(f"{owner}: модуль {module_name!r} даёт {effect}, а он не разрешён")
        return total

    # --- расчёт ---------------------------------------------------------------------------------

    def machine(self, setup: MachineSetup) -> MachineResult:
        if setup.count < 1:
            raise ProductionError("count должен быть не меньше 1")
        entity = self._entity(setup.entity)
        recipe = self._recipe(setup.recipe)
        warnings: list[str] = []

        if entity.crafting_categories and recipe.category and recipe.category not in entity.crafting_categories:
            raise ProductionError(
                f"{setup.entity!r} не умеет категорию {recipe.category!r} (рецепт {setup.recipe!r})"
            )

        receiver = entity.effect_receiver
        uses_modules = receiver.uses_module_effects if receiver else True
        uses_beacons = receiver.uses_beacon_effects if receiver else True

        base = _zero()
        if receiver:
            _add(base, receiver.base_effect)

        in_machine = self._module_sum(setup.modules, entity.module_slots, entity.allowed_effects, setup.entity)
        if not uses_modules and setup.modules:
            warnings.append(f"{setup.entity}: модули не влияют (uses_module_effects=false)")
            in_machine = _zero()

        from_beacons = _zero()
        total_beacons = sum(b.count for b in setup.beacons)
        if setup.beacons and not uses_beacons:
            warnings.append(f"{setup.entity}: маяки не влияют (uses_beacon_effects=false)")
        elif setup.beacons:
            allowed = set(entity.allowed_effects) if entity.allowed_effects else None
            for placed in setup.beacons:
                if placed.count < 1:
                    raise ProductionError("count маяков должен быть не меньше 1")
                beacon = self._beacon(placed.beacon)
                per_beacon = self._module_sum(placed.modules, beacon.module_slots, beacon.allowed_effects, placed.beacon)
                factor = placed.count * beacon.distribution_effectivity * _profile_factor(beacon.profile, total_beacons)
                scaled = Effects(**per_beacon)
                _add(from_beacons, scaled, factor, allowed)

        effects = _zero()
        for source in (base, in_machine, from_beacons):
            for name in EFFECT_NAMES:
                effects[name] += source[name]

        # Продуктивность: бонус модулей и маяков зависит от allow_productivity, базовый — свойство машины.
        extra_productivity = in_machine["productivity"] + from_beacons["productivity"]
        productivity = base["productivity"] + extra_productivity
        if not recipe.allow_productivity and extra_productivity > _EPS:
            warnings.append(f"рецепт {setup.recipe!r}: allow_productivity=false, бонус модулей/маяков не применён")
            productivity = base["productivity"]
        cap = recipe.maximum_productivity if recipe.maximum_productivity is not None else DEFAULT_MAX_PRODUCTIVITY
        if productivity > cap:
            warnings.append(f"продуктивность {productivity:.3f} ограничена потолком {cap:.3f}")
            productivity = cap
        productivity = max(0.0, productivity)

        speed_multiplier = max(1.0 + effects["speed"], MIN_MULTIPLIER)
        consumption_multiplier = max(1.0 + effects["consumption"], MIN_MULTIPLIER)
        crafts = setup.count * entity.crafting_speed * speed_multiplier / recipe.energy  # type: ignore[operator]

        inputs: dict[str, float] = {}
        for stack in recipe.ingredients:
            if stack.amount is None:
                warnings.append(f"ингредиент {stack.name!r}: amount не задан, пропущен")
                continue
            inputs[stack.name] = inputs.get(stack.name, 0.0) + crafts * stack.amount
        outputs: dict[str, float] = {}
        for stack in recipe.products:
            if stack.amount is None:
                warnings.append(f"продукт {stack.name!r}: amount не задан, пропущен")
                continue
            chance = 1.0 if stack.probability is None else stack.probability
            outputs[stack.name] = outputs.get(stack.name, 0.0) + crafts * (1.0 + productivity) * stack.amount * chance

        return MachineResult(
            setup=setup,
            effects=effects,
            speed_multiplier=speed_multiplier,
            consumption_multiplier=consumption_multiplier,
            productivity=productivity,
            crafts_per_second=crafts,
            inputs=inputs,
            outputs=outputs,
            warnings=warnings,
        )

    def balance(self, setups: list[MachineSetup]) -> Balance:
        """Суммарное производство и потребление предметов по набору машин."""
        produced: dict[str, float] = {}
        consumed: dict[str, float] = {}
        for setup in setups:
            result = self.machine(setup)
            for name, rate in result.outputs.items():
                produced[name] = produced.get(name, 0.0) + rate
            for name, rate in result.inputs.items():
                consumed[name] = consumed.get(name, 0.0) + rate
        return Balance(produced=produced, consumed=consumed)
