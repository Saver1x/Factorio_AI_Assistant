"""Контроль видеопамяти через nvidia-smi (RTX 4060, 8 GB, при запущенной Factorio).

Локальную модель грузим только если после загрузки останется запас `reserve_mb` для самой игры.
Если GPU или nvidia-smi недоступны (нет драйвера, таймаут, мусор в выводе), `query()` не падает,
а возвращает `VramInfo(available=False)`; в этом случае `can_load_local_model` по умолчанию отвечает
False — безопаснее отправить запрос в облако, чем рисковать OOM (`unknown_ok=True` меняет поведение).
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from typing import Callable

QUERY_ARGS = (
    "--query-gpu=memory.total,memory.used,memory.free",
    "--format=csv,noheader,nounits",
)
DEFAULT_RESERVE_MB = 1500

# runner(args, timeout) -> stdout; бросает FileNotFoundError / CalledProcessError / TimeoutExpired / OSError.
Runner = Callable[[list[str], float], str]


@dataclass(frozen=True)
class VramInfo:
    total_mb: int = 0
    used_mb: int = 0
    free_mb: int = 0
    available: bool = False
    gpu_index: int = 0
    error: str | None = None

    def can_load(self, required_vram_mb: int, reserve_mb: int = DEFAULT_RESERVE_MB, *, unknown_ok: bool = False) -> bool:
        """Хватит ли памяти под модель `required_vram_mb`, не трогая резерв `reserve_mb`."""
        if required_vram_mb < 0 or reserve_mb < 0:
            raise ValueError("required_vram_mb и reserve_mb не могут быть отрицательными")
        if not self.available:
            return unknown_ok
        return self.free_mb >= required_vram_mb + reserve_mb


def _default_runner(args: list[str], timeout: float) -> str:
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW  # без мигающего консольного окна
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=True, **kwargs)
    return result.stdout


class VramMonitor:
    def __init__(
        self,
        *,
        gpu_index: int = 0,
        timeout: float = 3.0,
        executable: str = "nvidia-smi",
        runner: Runner | None = None,
    ) -> None:
        if gpu_index < 0:
            raise ValueError("gpu_index не может быть отрицательным")
        self.gpu_index = gpu_index
        self.timeout = timeout
        self.executable = executable
        self._runner = runner or _default_runner

    def query(self) -> VramInfo:
        """Текущее состояние VRAM выбранного GPU; никогда не бросает исключений."""
        try:
            output = self._runner([self.executable, *QUERY_ARGS], self.timeout)
        except FileNotFoundError:
            return self._unavailable("nvidia-smi не найден")
        except subprocess.TimeoutExpired:
            return self._unavailable("nvidia-smi: таймаут")
        except subprocess.CalledProcessError as exc:
            return self._unavailable(f"nvidia-smi завершился с кодом {exc.returncode}")
        except OSError as exc:
            return self._unavailable(f"nvidia-smi не запустился: {type(exc).__name__}")
        return self._parse(output)

    def _unavailable(self, reason: str) -> VramInfo:
        return VramInfo(available=False, gpu_index=self.gpu_index, error=reason)

    def _parse(self, output: str) -> VramInfo:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if self.gpu_index >= len(lines):
            return self._unavailable(f"GPU {self.gpu_index} не найден (строк в выводе: {len(lines)})")
        parts = [p.strip() for p in lines[self.gpu_index].split(",")]
        try:
            total, used, free = (int(float(p)) for p in parts[:3])
        except (ValueError, TypeError):
            return self._unavailable("нераспознанный вывод nvidia-smi")
        if len(parts) < 3 or total <= 0 or used < 0 or free < 0:
            return self._unavailable("нераспознанный вывод nvidia-smi")
        return VramInfo(total_mb=total, used_mb=used, free_mb=free, available=True, gpu_index=self.gpu_index)

    def can_load_local_model(
        self,
        required_vram_mb: int,
        reserve_mb: int = DEFAULT_RESERVE_MB,
        *,
        unknown_ok: bool = False,
    ) -> bool:
        """True, если свободно не меньше `required_vram_mb + reserve_mb`. Нет данных о GPU → `unknown_ok`."""
        return self.query().can_load(required_vram_mb, reserve_mb, unknown_ok=unknown_ok)
