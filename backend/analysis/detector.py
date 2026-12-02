"""ErrorDetector: детерминированный поиск проблем в цифровом двойнике завода.

Проверки (код → суть):
- NO_POWER       машина обесточена (status no_power)                              error
- LOW_POWER      машина работает на пониженной мощности (status low_power)       warning
- POWER_DEFICIT  электросеть: satisfaction < 0.99 (< 0.5 — error, иначе warning)  error/warning
- NO_RECIPE      сборочная машина без рецепта                                     warning
- RECIPE_MISMATCH рецепт не той категории для машины (нужен PrototypeData)       error
- UNKNOWN_RECIPE рецепта нет в прототипах (нужен PrototypeData)                   info
- OUTPUT_BLOCKED выход заблокирован (status full_output)                          warning
- ALERT          алерты игрока (нет хранилища, уничтожено, под атакой и др.)      по типу

Статистика сетей старше `stale_ticks` от последнего тика мира игнорируется: игрок мог уйти от сети.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from backend.factorio_data.models import PrototypeData
from backend.world.models import WorldAlert, WorldEntity
from backend.world.world_model import LOW_POWER, NO_POWER, WorldModel

Severity = Literal["error", "warning", "info"]
_ORDER = {"error": 0, "warning": 1, "info": 2}

FULL_OUTPUT = "full_output"
DEFICIT_WARN = 0.99
DEFICIT_ERROR = 0.5
DEFAULT_STALE_TICKS = 3600  # 60 секунд игрового времени

ALERT_SEVERITY: dict[str, Severity] = {
    "entity_destroyed": "error",
    "entity_under_attack": "error",
    "turret_fire": "warning",
    "no_storage": "warning",
    "no_material_for_construction": "warning",
    "not_enough_construction_robots": "warning",
    "not_enough_repair_packs": "warning",
    "no_roboport_storage": "warning",
    "pipeline_overextended": "warning",
    "fluid_mixing": "error",
    "train_out_of_fuel": "warning",
    "train_no_path": "warning",
}
ALERT_TEXT: dict[str, str] = {
    "entity_destroyed": "Сущность уничтожена",
    "entity_under_attack": "Сущность под атакой",
    "turret_fire": "Турель стреляет",
    "no_storage": "Нет места в хранилище",
    "no_material_for_construction": "Нет материалов для строительства",
    "not_enough_construction_robots": "Не хватает строительных роботов",
    "not_enough_repair_packs": "Не хватает ремонтных наборов",
    "no_roboport_storage": "В роботпорте нет места",
    "pipeline_overextended": "Труба слишком длинная",
    "fluid_mixing": "Смешение жидкостей",
    "train_out_of_fuel": "Поезду не хватает топлива",
    "train_no_path": "У поезда нет пути",
}


class Finding(BaseModel):
    code: str
    severity: Severity
    message: str
    entity_key: str | None = None
    unit: int | None = None
    name: str | None = None
    x: float | None = None
    y: float | None = None
    network: int | None = None
    details: dict[str, float | int | str | None] = Field(default_factory=dict)


class ErrorDetector:
    def __init__(
        self,
        world: WorldModel,
        data: PrototypeData | None = None,
        *,
        stale_ticks: int | None = DEFAULT_STALE_TICKS,
    ) -> None:
        self.world = world
        self.data = data
        self.stale_ticks = stale_ticks

    def detect(self) -> list[Finding]:
        findings: list[Finding] = []
        for entity in self.world.entities.values():
            findings.extend(self._entity_findings(entity))
        findings.extend(self._network_findings())
        findings.extend(self._alert_findings())
        findings.sort(key=lambda f: (_ORDER[f.severity], f.code, f.entity_key or "", f.network or 0))
        return findings

    def summary(self) -> dict[str, int]:
        """Число находок по кодам."""
        counts: dict[str, int] = {}
        for finding in self.detect():
            counts[finding.code] = counts.get(finding.code, 0) + 1
        return counts

    # --- сущности -------------------------------------------------------------------------------

    @staticmethod
    def _at(entity: WorldEntity, code: str, severity: Severity, message: str, **details) -> Finding:
        return Finding(
            code=code,
            severity=severity,
            message=message,
            entity_key=entity.key,
            unit=entity.unit,
            name=entity.name,
            x=entity.x,
            y=entity.y,
            network=entity.network,
            details=details,
        )

    def _entity_findings(self, entity: WorldEntity) -> list[Finding]:
        out: list[Finding] = []
        status = entity.status_name
        if status == NO_POWER:
            out.append(self._at(entity, "NO_POWER", "error", f"{entity.name}: нет питания"))
        elif status == LOW_POWER:
            out.append(self._at(entity, "LOW_POWER", "warning", f"{entity.name}: не хватает мощности"))
        elif status == FULL_OUTPUT:
            out.append(self._at(entity, "OUTPUT_BLOCKED", "warning", f"{entity.name}: выход заблокирован"))

        if entity.type == "assembling-machine":
            if entity.recipe is None:
                out.append(self._at(entity, "NO_RECIPE", "warning", f"{entity.name}: не выбран рецепт"))
            elif self.data is not None:
                out.extend(self._recipe_findings(entity))
        return out

    def _recipe_findings(self, entity: WorldEntity) -> list[Finding]:
        assert self.data is not None and entity.recipe is not None
        recipe = self.data.recipes.get(entity.recipe)
        if recipe is None:
            return [self._at(entity, "UNKNOWN_RECIPE", "info", f"{entity.name}: рецепт {entity.recipe!r} не найден в прототипах", recipe=entity.recipe)]
        proto = self.data.entities.get(entity.name)
        if proto and proto.crafting_categories and recipe.category and recipe.category not in proto.crafting_categories:
            return [
                self._at(
                    entity,
                    "RECIPE_MISMATCH",
                    "error",
                    f"{entity.name}: рецепт {entity.recipe!r} (категория {recipe.category}) этой машине недоступен",
                    recipe=entity.recipe,
                    category=recipe.category,
                )
            ]
        return []

    # --- электросети ----------------------------------------------------------------------------

    def _network_findings(self) -> list[Finding]:
        out: list[Finding] = []
        summaries = {s.id: s for s in self.world.network_summary()}
        for net_id, stats in sorted(self.world.networks.items()):
            if self.stale_ticks is not None and self.world.tick - stats.tick > self.stale_ticks:
                continue
            satisfaction = stats.effective_satisfaction
            if stats.consumption <= 0 or satisfaction >= DEFICIT_WARN:
                continue
            severity: Severity = "error" if satisfaction < DEFICIT_ERROR else "warning"
            members = summaries.get(net_id)
            out.append(
                Finding(
                    code="POWER_DEFICIT",
                    severity=severity,
                    message=f"Электросеть {net_id}: дефицит, удовлетворено {satisfaction:.0%}",
                    network=net_id,
                    details={
                        "generation": stats.generation,
                        "consumption": stats.consumption,
                        "satisfaction": round(satisfaction, 4),
                        "no_power": members.no_power if members else 0,
                        "low_power": members.low_power if members else 0,
                    },
                )
            )
        return out

    # --- алерты ---------------------------------------------------------------------------------

    def _alert_findings(self) -> list[Finding]:
        out: list[Finding] = []
        seen: set[tuple[str, str | None, int | None, float | None, float | None]] = set()
        for alert in self.world.all_alerts():
            ident = (alert.type, alert.entity, alert.unit, alert.x, alert.y)
            if ident in seen:  # один алерт видят несколько игроков
                continue
            seen.add(ident)
            out.append(self._alert(alert))
        return out

    def _alert(self, alert: WorldAlert) -> Finding:
        entity = self.world.get_unit(alert.unit) if alert.unit is not None else None
        text = ALERT_TEXT.get(alert.type, f"Алерт {alert.type}")
        where = alert.entity or (entity.name if entity else None)
        return Finding(
            code="ALERT",
            severity=ALERT_SEVERITY.get(alert.type, "info"),
            message=f"{text}" + (f": {where}" if where else ""),
            entity_key=entity.key if entity else None,
            unit=alert.unit,
            name=where,
            x=alert.x if alert.x is not None else (entity.x if entity else None),
            y=alert.y if alert.y is not None else (entity.y if entity else None),
            network=entity.network if entity else None,
            details={"alert_type": alert.type, "player": alert.player},
        )
