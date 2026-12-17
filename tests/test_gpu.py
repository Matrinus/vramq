"""Tests for the GPU snapshot providers (Z3 table)."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from vramq import gpu

FIXTURES = Path(__file__).parent / "fixtures" / "smi"
ROOT = Path(__file__).resolve().parents[1]
GIB = 1024 * 1024 * 1024


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _smi(*responses: tuple[str, str, int]):
    """Fake ``subprocess.run`` returning one (stdout, stderr, code) per call."""
    calls: list[list[str]] = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs["timeout"] == 5.0
        assert kwargs["env"]["LC_ALL"] == "C"
        assert kwargs["shell"] is not True
        stdout, stderr, code = responses[len(calls)]
        calls.append(args)
        return subprocess.CompletedProcess(args, code, stdout, stderr)

    return run, calls


def _missing_binary(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    raise FileNotFoundError(2, "No such file or directory", "nvidia-smi")


class _Process:
    def __init__(self, pid: int, used: int | None) -> None:
        self.pid = pid
        self.usedGpuMemory = used


class _Nvml:
    """Minimal NVML stub; ``version`` picks which process query exists."""

    def __init__(
        self,
        processes: list[_Process],
        *,
        name: object = b"NVIDIA RTX 4090",
        version: str | None = "v3",
    ) -> None:
        self.processes = processes
        self.name_value = name
        self.init_calls = 0
        self.shutdown_calls = 0
        if version is not None:
            suffix = "" if version == "plain" else f"_{version}"
            setattr(self, f"nvmlDeviceGetComputeRunningProcesses{suffix}", self._query)

    def nvmlInit(self) -> None:
        self.init_calls += 1

    def nvmlShutdown(self) -> None:
        self.shutdown_calls += 1

    def nvmlDeviceGetHandleByIndex(self, index: int) -> object:
        assert index == 0
        return object()

    def nvmlDeviceGetName(self, handle: object) -> object:
        return self.name_value

    def nvmlDeviceGetMemoryInfo(self, handle: object) -> Any:
        return type("Info", (), {"total": 17 * GIB, "free": 8 * GIB})()

    def _query(self, handle: object) -> list[_Process]:
        return self.processes


def test_fake_defaults() -> None:
    snapshot = gpu.FakeProvider("12000,8000").read()
    assert snapshot == gpu.Gpu(
        name="fake", total_mb=12000, free_mb=8000, external_mb=0, external_known=True
    )


def test_fake_external_and_name() -> None:
    snapshot = gpu.FakeProvider("12000,8000,3000,Test GPU").read()
    assert snapshot.total_mb == 12000
    assert snapshot.free_mb == 8000
    assert snapshot.external_mb == 3000
    assert snapshot.name == "Test GPU"
    assert snapshot.external_known is True


def test_fake_bad_spec_names_the_variable() -> None:
    with pytest.raises(gpu.GpuConfigError, match="VRAMQ_FAKE_GPU"):
        gpu.FakeProvider("abc").read()


def test_smi_single_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    run, calls = _smi((_fixture("single.txt"), "", 0), (_fixture("single_apps.txt"), "", 0))
    monkeypatch.setattr(gpu.subprocess, "run", run)
    snapshot = gpu.SmiProvider(pid=os.getpid()).read()
    assert snapshot.name == "NVIDIA GeForce RTX 5060 Ti"
    assert snapshot.total_mb == 16311
    assert snapshot.free_mb == 15980
    assert snapshot.external_mb == 2400 + 512
    assert snapshot.external_known is True
    assert len(calls) == 2


def test_smi_multi_gpu_reads_selected_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """``-i <index>`` selects one card; the rows of other cards are ignored."""
    run, calls = _smi((_fixture("multi.txt"), "", 0), ("", "", 0))
    monkeypatch.setattr(gpu.subprocess, "run", run)
    snapshot = gpu.SmiProvider(pid=os.getpid(), index=1).read()
    assert snapshot.name == "NVIDIA GeForce RTX 3060"
    assert snapshot.total_mb == 12288
    assert snapshot.free_mb == 12000
    assert snapshot.index == 1
    assert calls[0][:3] == ["nvidia-smi", "-i", "1"]
    assert len(calls) == 2


def test_smi_missing_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu.subprocess, "run", _missing_binary)
    with pytest.raises(gpu.ProviderUnavailable, match="not found"):
        gpu.SmiProvider().read()


def test_smi_nonzero_exit_reports_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu.subprocess, "run", _smi(("", "ERR!", 1))[0])
    with pytest.raises(gpu.ProviderUnavailable, match="ERR!"):
        gpu.SmiProvider().read()


def test_smi_apps_failure_leaves_external_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    run, _ = _smi((_fixture("single.txt"), "", 0), ("", "ERR!", 1))
    monkeypatch.setattr(gpu.subprocess, "run", run)
    snapshot = gpu.SmiProvider().read()
    assert snapshot.total_mb == 16311
    assert snapshot.free_mb == 15980
    assert snapshot.external_mb == 0
    assert snapshot.external_known is False


def test_nvml_skips_own_pid_and_returns_str_name() -> None:
    own = os.getpid()
    module = _Nvml(
        [
            _Process(own, 3000 * 1024 * 1024),
            _Process(1, 2000 * 1024 * 1024),
            _Process(2, 1000 * 1024 * 1024),
        ]
    )
    snapshot = gpu.NvmlProvider(module=module).read()
    assert snapshot.name == "NVIDIA RTX 4090"
    assert snapshot.total_mb == 17 * 1024
    assert snapshot.free_mb == 8 * 1024
    assert snapshot.external_mb == 3000
    assert snapshot.external_known is True
    assert module.init_calls == 1
    assert module.shutdown_calls == 1


def test_nvml_falls_back_to_unsuffixed_query() -> None:
    module = _Nvml([_Process(7, 2500 * 1024 * 1024)], version="plain")
    snapshot = gpu.NvmlProvider(module=module).read()
    assert snapshot.external_mb == 2500
    assert snapshot.external_known is True


def test_nvml_without_process_query_reports_unknown() -> None:
    module = _Nvml([_Process(7, 2500 * 1024 * 1024)], version=None)
    snapshot = gpu.NvmlProvider(module=module).read()
    assert snapshot.total_mb == 17 * 1024
    assert snapshot.external_mb == 0
    assert snapshot.external_known is False


def test_auto_without_any_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VRAMQ_FAKE_GPU", raising=False)

    def no_nvml() -> Any:
        raise ImportError("No module named 'pynvml'")

    monkeypatch.setattr(gpu, "_nvml_module", no_nvml)
    monkeypatch.setattr(gpu.subprocess, "run", _missing_binary)
    with pytest.raises(gpu.ProviderUnavailable) as caught:
        gpu.get_provider("auto")
    assert str(caught.value) == (
        "no GPU provider available: fake (VRAMQ_FAKE_GPU not set); "
        "nvml (No module named 'pynvml'); smi (nvidia-smi not found)"
    )


def test_auto_prefers_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VRAMQ_FAKE_GPU", "12000,8000,1000,Test GPU")
    touched: list[str] = []
    monkeypatch.setattr(gpu, "_nvml_module", lambda: touched.append("nvml"))
    provider = gpu.get_provider("auto")
    assert provider.name == "fake"
    assert provider.read().name == "Test GPU"
    assert touched == []


def test_import_does_not_touch_hardware() -> None:
    code = textwrap.dedent(
        """
        import subprocess, sys

        def _boom(*args, **kwargs):
            raise AssertionError("subprocess.run called while importing vramq.gpu")

        subprocess.run = _boom
        import vramq.gpu
        assert "pynvml" not in sys.modules, "vramq.gpu import pulled in pynvml"
        print("ok")
        """
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_nvml_unaccountable_process_does_not_inflate_external_usage() -> None:
    """NVML reports 2**64-1 for processes it cannot account for; summing it lies."""
    own = os.getpid()
    stub = _Nvml([_Process(111, 4096 * 1024 * 1024), _Process(own, 2048 * 1024 * 1024)])
    stub.processes.append(_Process(333, 2**64 - 1))

    snapshot = gpu.NvmlProvider(module=stub).read()

    assert snapshot.external_mb == 4096
    assert snapshot.external_known is False


def test_nvml_driver_error_becomes_provider_unavailable() -> None:
    """A driver/library mismatch must let `auto` fall through, not crash."""

    class Broken(_Nvml):
        def nvmlDeviceGetMemoryInfo(self, handle: object) -> Any:
            raise RuntimeError("NVML_ERROR_DRIVER_NOT_LOADED")

    with pytest.raises(gpu.ProviderUnavailable, match="NVML_ERROR_DRIVER_NOT_LOADED"):
        gpu.NvmlProvider(module=Broken([])).read()
