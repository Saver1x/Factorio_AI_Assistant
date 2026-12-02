"""Проактивный мониторинг: новые находки ErrorDetector → короткие подсказки в чат без спама.

Защита от спама (всё в игровых тиках: на паузе время не идёт, подсказки не копятся):
- кулдаун на (code, объект): одно и то же предупреждение не чаще, чем раз в `cooldown_ticks`;
- пока проблема висит, она не считается новой; после исчезновения на `clear_ticks` кулдаун сбрасывается
  (починил — сломалось снова → скажем сразу, но мигание каждые несколько секунд не порождает поток);
- одинаковые проблемы пачкой (больше `group_threshold` с одним кодом) сводятся в одно сообщение;
- не больше `max_notices` сообщений за опрос и пауза `global_gap_ticks` между опросами с сообщениями.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.analysis.detector import ErrorDetector, Finding
from backend.factorio_data.models import PrototypeData
from backend.world.world_model import WorldModel

SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}
SEVERITY_LABEL = {"error": "Проблема", "warning": "Внимание", "info": "Заметка"}
GROUP_LABEL = {
    "NO_POWER": "Без питания",
    "LOW_POWER": "Не хватает мощности",
    "OUTPUT_BLOCKED": "Заблокирован выход",
    "NO_RECIPE": "Не выбран рецепт",
    "RECIPE_MISMATCH": "Рецепт не подходит машине",
    "ALERT": "Алертов",
}

Key = tuple[str, str]


def finding_key(finding: Finding) -> Key:
    """Идентичность проблемы для кулдауна: код + объект (сущность, сеть или тип алерта с местом)."""
    if finding.code == "ALERT":
        alert_type = str(finding.details.get("alert_type", "?"))
        where = finding.entity_key or f"{round(finding.x or 0)},{round(finding.y or 0)}"
        return (finding.code, f"{alert_type}:{where}")
    if finding.entity_key:
        return (finding.code, finding.entity_key)
    if finding.network is not None:
        return (finding.code, f"net:{finding.network}")
    return (finding.code, finding.message)


@dataclass(frozen=True)
class Notice:
    """Одно сообщение в чат: один Finding или сводка пачки однотипных."""

    code: str
    severity: str
    text: str
    keys: tuple[Key, ...]


def _where(finding: Finding) -> str:
    if finding.x is not None and finding.y is not None:
        return f" ({finding.x:.0f}, {finding.y:.0f})"
    return ""


def format_finding(finding: Finding) -> str:
    return f"{SEVERITY_LABEL[finding.severity]}: {finding.message}{_where(finding)}"


def format_group(code: str, severity: str, findings: list[Finding]) -> str:
    label = GROUP_LABEL.get(code, code)
    first = findings[0]
    return f"{SEVERITY_LABEL[severity]}: {label} — {len(findings)} шт., например {first.message}{_where(first)}"


class ProactiveMonitor:
    def __init__(
        self,
        world: WorldModel,
        data: PrototypeData | None = None,
        *,
        cooldown_ticks: int = 18000,
        clear_ticks: int = 1800,
        min_severity: str = "warning",
        max_notices: int = 3,
        global_gap_ticks: int = 600,
        group_threshold: int = 3,
        detector: ErrorDetector | None = None,
    ) -> None:
        if min_severity not in SEVERITY_RANK:
            raise ValueError(f"min_severity должен быть одним из {sorted(SEVERITY_RANK)}")
        self.world = world
        self.detector = detector or ErrorDetector(world, data)
        self.cooldown_ticks = cooldown_ticks
        self.clear_ticks = clear_ticks
        self.threshold = SEVERITY_RANK[min_severity]
        self.max_notices = max_notices
        self.global_gap_ticks = global_gap_ticks
        self.group_threshold = group_threshold
        self._sent: dict[Key, int] = {}
        self._last_seen: dict[Key, int] = {}
        self._last_emit: int | None = None

    def reset(self) -> None:
        self._sent.clear()
        self._last_seen.clear()
        self._last_emit = None

    def poll(self) -> list[Notice]:
        """Новые для игрока подсказки на текущий момент мира (тик берётся из WorldModel)."""
        now = self.world.tick
        findings = [f for f in self.detector.detect() if SEVERITY_RANK[f.severity] <= self.threshold]
        present = {finding_key(f) for f in findings}

        for key in present:
            self._last_seen[key] = now
        for key in list(self._sent):
            if key not in present and now - self._last_seen.get(key, now) >= self.clear_ticks:
                del self._sent[key]
                self._last_seen.pop(key, None)

        if self._last_emit is not None and now - self._last_emit < self.global_gap_ticks:
            return []

        due = [
            f
            for f in findings
            if finding_key(f) not in self._sent or now - self._sent[finding_key(f)] >= self.cooldown_ticks
        ]
        notices = self._notices(due)[: self.max_notices]
        for notice in notices:
            for key in notice.keys:
                self._sent[key] = now
        if notices:
            self._last_emit = now
        return notices

    def _notices(self, due: list[Finding]) -> list[Notice]:
        by_code: dict[str, list[Finding]] = {}
        for finding in due:  # порядок detect(): серьёзные первыми
            by_code.setdefault(finding.code, []).append(finding)

        notices: list[Notice] = []
        for code, group in by_code.items():
            if len(group) > self.group_threshold:
                severity = min((f.severity for f in group), key=SEVERITY_RANK.__getitem__)
                notices.append(Notice(code, severity, format_group(code, severity, group), tuple(finding_key(f) for f in group)))
            else:
                notices.extend(Notice(code, f.severity, format_finding(f), (finding_key(f),)) for f in group)
        notices.sort(key=lambda n: SEVERITY_RANK[n.severity])  # стабильная: внутри серьёзности порядок сохраняется
        return notices
