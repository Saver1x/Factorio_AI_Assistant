import subprocess

import pytest

from backend.hardware import VramInfo, VramMonitor
from backend.hardware import vram as vram_module

# RTX 4060: 8188 МБ всего; Factorio + рабочий стол заняли ~2 ГБ.
SMI_OK = "8188, 2100, 5900\n"


def monitor_with(output: str | None = None, error: BaseException | None = None, **kwargs) -> VramMonitor:
    def runner(args, timeout):
        if error is not None:
            raise error
        return output

    return VramMonitor(runner=runner, **kwargs)


def test_query_parses_nvidia_smi_output():
    info = monitor_with(SMI_OK).query()

    assert info == VramInfo(total_mb=8188, used_mb=2100, free_mb=5900, available=True, gpu_index=0)


def test_query_passes_expected_command_to_runner():
    seen = {}

    def runner(args, timeout):
        seen["args"], seen["timeout"] = args, timeout
        return SMI_OK

    VramMonitor(runner=runner, timeout=1.5, executable="smi").query()

    assert seen["args"][0] == "smi"
    assert "--query-gpu=memory.total,memory.used,memory.free" in seen["args"]
    assert "--format=csv,noheader,nounits" in seen["args"]
    assert seen["timeout"] == 1.5


def test_query_selects_gpu_by_index():
    output = "8188, 2100, 5900\n24576, 1000, 23576\n"

    assert monitor_with(output, gpu_index=1).query().free_mb == 23576
    assert monitor_with(output, gpu_index=2).query().available is False


def test_query_tolerates_decimals_and_blank_lines():
    info = monitor_with("\n  8188.0 , 2100.5 , 5900.0 \n\n").query()

    assert info.available and info.total_mb == 8188 and info.used_mb == 2100


@pytest.mark.parametrize(
    "error, reason",
    [
        (FileNotFoundError(), "не найден"),
        (subprocess.TimeoutExpired("nvidia-smi", 3), "таймаут"),
        (subprocess.CalledProcessError(9, "nvidia-smi"), "кодом 9"),
        (PermissionError("denied"), "не запустился"),
    ],
)
def test_query_falls_back_when_nvidia_smi_fails(error, reason):
    info = monitor_with(error=error).query()

    assert info.available is False
    assert info.total_mb == info.used_mb == info.free_mb == 0
    assert reason in info.error


@pytest.mark.parametrize("output", ["", "garbage", "[N/A], [N/A], [N/A]", "8188, 2100", "0, 0, 0", "-1, 5, 5"])
def test_query_falls_back_on_unparseable_output(output):
    info = monitor_with(output).query()

    assert info.available is False and info.error


def test_can_load_respects_reserve_boundary():
    monitor = monitor_with(SMI_OK)  # свободно 5900

    assert monitor.can_load_local_model(4400)  # 4400 + 1500 == 5900 — впритык, можно
    assert not monitor.can_load_local_model(4401)
    assert monitor.can_load_local_model(5000, reserve_mb=900)
    assert not monitor.can_load_local_model(5000, reserve_mb=901)
    assert monitor.can_load_local_model(0, reserve_mb=0)


def test_can_load_uses_default_reserve_of_1500():
    assert monitor_with("8188, 6000, 2188").can_load_local_model(688)
    assert not monitor_with("8188, 6000, 2188").can_load_local_model(689)


def test_can_load_is_false_without_gpu_data_unless_unknown_ok():
    monitor = monitor_with(error=FileNotFoundError())

    assert monitor.can_load_local_model(1000) is False
    assert monitor.can_load_local_model(1000, unknown_ok=True) is True


def test_invalid_arguments_are_rejected():
    monitor = monitor_with(SMI_OK)

    with pytest.raises(ValueError):
        monitor.can_load_local_model(-1)
    with pytest.raises(ValueError):
        monitor.can_load_local_model(100, reserve_mb=-5)
    with pytest.raises(ValueError):
        VramMonitor(gpu_index=-1)


def test_default_runner_invokes_subprocess_without_shell(monkeypatch: pytest.MonkeyPatch):
    calls = {}

    def fake_run(args, **kwargs):
        calls["args"], calls["kwargs"] = args, kwargs
        return subprocess.CompletedProcess(args, 0, stdout=SMI_OK, stderr="")

    monkeypatch.setattr(vram_module.subprocess, "run", fake_run)

    info = VramMonitor().query()

    assert info.free_mb == 5900
    assert isinstance(calls["args"], list) and calls["args"][0] == "nvidia-smi"
    assert calls["kwargs"]["check"] is True and calls["kwargs"]["timeout"] == 3.0
    assert "shell" not in calls["kwargs"]


def test_default_runner_missing_executable_is_safe():
    # реальный запуск несуществующего файла: проверяет путь FileNotFoundError без моков runner
    info = VramMonitor(executable="definitely-not-a-real-nvidia-smi-binary").query()

    assert info.available is False
