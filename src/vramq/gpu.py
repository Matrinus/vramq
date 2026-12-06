"""GPU snapshot providers: fake, NVML and ``nvidia-smi``.

Importing this module must stay cheap and hardware-free: ``pynvml`` is imported
inside :meth:`NvmlProvider.read` and ``nvidia-smi`` is only started when a
snapshot is actually requested.
"""

from __future__ import annotations

import csv
import importlib
import io
import os
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol

SMI_TIMEOUT = 5.0
FAKE_ENV = "VRAMQ_FAKE_GPU"
_PROCESS_QUERIES = (
    "nvmlDeviceGetComputeRunningProcesses_v3",
    "nvmlDeviceGetComputeRunningProcesses_v2",
    "nvmlDeviceGetComputeRunningProcesses",
)


@dataclass(frozen=True)
class Gpu:
    name: str
    total_mb: int
    free_mb: int
    external_mb: int
    external_known: bool


class ProviderUnavailable(RuntimeError):
    """This provider cannot produce a snapshot on this machine."""


class GpuConfigError(RuntimeError):
    """The provider's configuration (for example ``VRAMQ_FAKE_GPU``) is invalid."""


class Provider(Protocol):
    name: str

    def read(self) -> Gpu: ...


class FakeProvider:
    """Snapshot from ``VRAMQ_FAKE_GPU="TOTAL,FREE[,EXTERNAL[,NAME]]"``."""

    name = "fake"

    def __init__(self, spec: str | None = None) -> None:
        self._spec = spec

    def read(self) -> Gpu:
        raw = self._spec if self._spec is not None else os.environ.get(FAKE_ENV)
        if raw is None or not raw.strip():
            raise ProviderUnavailable(f"{FAKE_ENV} not set")
        parts = [part.strip() for part in raw.split(",", 3)]
        if len(parts) < 2:
            raise GpuConfigError(f"{FAKE_ENV}: expected TOTAL,FREE[,EXTERNAL[,NAME]], got {raw!r}")
        try:
            total_mb = int(parts[0])
            free_mb = int(parts[1])
            external_mb = int(parts[2]) if len(parts) > 2 and parts[2] else 0
        except ValueError:
            raise GpuConfigError(
                f"{FAKE_ENV}: memory values must be integers, got {raw!r}"
            ) from None
        name = parts[3] if len(parts) > 3 and parts[3] else self.name
        return Gpu(
            name=name,
            total_mb=total_mb,
            free_mb=free_mb,
            external_mb=external_mb,
            external_known=True,
        )


def _nvml_module() -> Any:
    """Import NVML lazily so importing :mod:`vramq.gpu` never loads it."""
    return importlib.import_module("pynvml")


def _as_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


_MEMORY_UNAVAILABLE = 2**64 - 1


class NvmlProvider:
    """Snapshot of device 0 through NVML, with optional injected module."""

    name = "nvml"

    def __init__(self, module: Any = None, pid: int | None = None) -> None:
        self._module = module
        self._pid = pid

    def read(self) -> Gpu:
        try:
            module = self._module if self._module is not None else _nvml_module()
        except ImportError as exc:
            raise ProviderUnavailable(str(exc)) from exc
        try:
            module.nvmlInit()
        except Exception as exc:
            raise ProviderUnavailable(f"nvml: {exc}") from exc
        try:
            return self._snapshot(module)
        except ProviderUnavailable:
            raise
        except Exception as exc:
            # Driver/library mismatch and friends: the provider cannot read,
            # which for `auto` means "try the next one", not "crash".
            raise ProviderUnavailable(f"nvml: {exc}") from exc
        finally:
            shutdown = getattr(module, "nvmlShutdown", None)
            if shutdown is not None:
                shutdown()

    def _snapshot(self, module: Any) -> Gpu:
        handle = module.nvmlDeviceGetHandleByIndex(0)
        name = _as_text(module.nvmlDeviceGetName(handle))
        info = module.nvmlDeviceGetMemoryInfo(handle)
        total_mb = int(info.total) // (1024 * 1024)
        free_mb = int(info.free) // (1024 * 1024)
        query = _process_query(module)
        if query is None:
            return Gpu(name, total_mb, free_mb, 0, False)
        own_pid = self._pid if self._pid is not None else os.getpid()
        external_bytes = 0
        known = True
        for process in query(handle):
            if getattr(process, "pid", None) == own_pid:
                continue
            used = getattr(process, "usedGpuMemory", None)
            # NVML reports NVML_VALUE_NOT_AVAILABLE (2**64-1) for processes it
            # cannot account for; summing that would claim the card is full.
            if not isinstance(used, int) or used < 0 or used >= _MEMORY_UNAVAILABLE:
                known = False
                continue
            external_bytes += used
        return Gpu(name, total_mb, free_mb, external_bytes // (1024 * 1024), known)


def _process_query(module: Any) -> Any:
    for attribute in _PROCESS_QUERIES:
        query = getattr(module, attribute, None)
        if query is not None:
            return query
    return None


class SmiProvider:
    """Snapshot from the ``nvidia-smi`` CLI; refuses multi-GPU machines."""

    name = "smi"

    def __init__(self, binary: str = "nvidia-smi", pid: int | None = None) -> None:
        self._binary = binary
        self._pid = pid

    def read(self) -> Gpu:
        gpu_csv = self._run(
            ["--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"]
        )
        rows = [row for row in csv.reader(io.StringIO(gpu_csv)) if row]
        if not rows:
            raise ProviderUnavailable("smi: nvidia-smi reported no GPU")
        if len(rows) > 1:
            raise ProviderUnavailable("smi: multi-GPU is not supported yet")
        row = rows[0]
        try:
            name = row[0].strip()
            total_mb = _mb(row[1])
            free_mb = _mb(row[2])
        except (IndexError, ValueError):
            raise ProviderUnavailable(f"smi: unexpected GPU output: {row!r}") from None
        try:
            apps_csv = self._run(
                ["--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"]
            )
        except ProviderUnavailable:
            return Gpu(name, total_mb, free_mb, 0, False)
        return Gpu(name, total_mb, free_mb, _external_mb(apps_csv, self._pid), True)

    def _run(self, args: list[str]) -> str:
        env = {**os.environ, "LC_ALL": "C"}
        try:
            proc = subprocess.run(
                [self._binary, *args],
                capture_output=True,
                text=True,
                timeout=SMI_TIMEOUT,
                env=env,
                shell=False,
                check=False,
            )
        except FileNotFoundError:
            raise ProviderUnavailable("nvidia-smi not found") from None
        except subprocess.TimeoutExpired:
            raise ProviderUnavailable(
                f"smi: nvidia-smi timed out after {SMI_TIMEOUT:.0f}s"
            ) from None
        except OSError as exc:
            raise ProviderUnavailable(f"smi: cannot run nvidia-smi: {exc}") from exc
        if proc.returncode != 0:
            lines = (proc.stderr or "").strip().splitlines()
            detail = f": {lines[-1]}" if lines else ""
            raise ProviderUnavailable(f"smi: nvidia-smi exited {proc.returncode}{detail}")
        return proc.stdout


def _mb(value: str) -> int:
    text = value.strip()
    for suffix in ("MiB", "MB"):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
    return int(float(text))


def _external_mb(apps_csv: str, pid: int | None) -> int:
    own_pid = pid if pid is not None else os.getpid()
    total = 0
    for row in csv.reader(io.StringIO(apps_csv)):
        if len(row) < 2:
            continue
        try:
            app_pid = int(row[0])
            used_mb = _mb(row[1])
        except ValueError:
            continue
        if app_pid != own_pid:
            total += used_mb
    return total


def get_provider(name: str = "auto") -> Provider:
    """Return a working provider; ``auto`` picks fake, then NVML, then smi."""
    if name == "fake":
        return FakeProvider()
    if name == "nvml":
        return NvmlProvider()
    if name == "smi":
        return SmiProvider()
    if name != "auto":
        raise ValueError(f"unknown GPU provider {name!r}; expected auto, fake, nvml or smi")
    attempts: list[str] = []
    for factory in (FakeProvider, NvmlProvider, SmiProvider):
        provider = factory()
        try:
            provider.read()
        except ProviderUnavailable as exc:
            attempts.append(f"{provider.name} ({exc})")
            continue
        return provider
    raise ProviderUnavailable("no GPU provider available: " + "; ".join(attempts))
