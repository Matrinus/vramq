"""GPU snapshot providers: fake, NVML and ``nvidia-smi``.

Importing this module must stay cheap and hardware-free: ``pynvml`` is imported
inside :meth:`NvmlProvider.read` and ``nvidia-smi`` is only started when a
snapshot is actually requested.

Every provider works on one device (``index``). ``device_count()`` tells the
caller how many devices the machine has; out-of-range reads raise
:class:`ProviderUnavailable` with the contract's ``device N not found (C
devices)`` message.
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
    index: int = 0  # position of the device in the machine (0 = first)


class ProviderUnavailable(RuntimeError):
    """This provider cannot produce a snapshot on this machine."""


class GpuConfigError(RuntimeError):
    """The provider's configuration (for example ``VRAMQ_FAKE_GPU``) is invalid."""


class Provider(Protocol):
    name: str

    def device_count(self) -> int: ...

    def read(self) -> Gpu: ...


class FakeProvider:
    """Snapshot from ``VRAMQ_FAKE_GPU``; devices separated by ``;``.

    Each device keeps the old ``TOTAL,FREE[,EXTERNAL[,NAME]]`` format, so a
    single-device string stays valid. ``device_count()`` only counts the
    ``;``-separated parts; values are validated when a snapshot is read.
    """

    name = "fake"

    def __init__(self, spec: str | None = None, index: int = 0) -> None:
        self._spec = spec
        self._index = index

    def _raw(self) -> str:
        raw = self._spec if self._spec is not None else os.environ.get(FAKE_ENV)
        if raw is None or not raw.strip():
            raise ProviderUnavailable(f"{FAKE_ENV} not set")
        return raw

    def device_count(self) -> int:
        return len(self._raw().split(";"))

    def read(self) -> Gpu:
        raw = self._raw()
        parts = raw.split(";")
        if self._index >= len(parts):
            raise ProviderUnavailable(f"device {self._index} not found ({len(parts)} devices)")
        # Validate every device so a broken config is reported, not hidden
        # behind the one device being read.
        for part in parts:
            self._parse(raw, part)
        return self._parse(raw, parts[self._index])

    def _parse(self, raw: str, part: str) -> Gpu:
        fields = [field.strip() for field in part.split(",", 3)]
        if not part.strip() or len(fields) < 2:
            raise GpuConfigError(f"{FAKE_ENV}: expected TOTAL,FREE[,EXTERNAL[,NAME]], got {raw!r}")
        try:
            total_mb = int(fields[0])
            free_mb = int(fields[1])
            external_mb = int(fields[2]) if len(fields) > 2 and fields[2] else 0
        except ValueError:
            raise GpuConfigError(
                f"{FAKE_ENV}: memory values must be integers, got {raw!r}"
            ) from None
        name = fields[3] if len(fields) > 3 and fields[3] else self.name
        return Gpu(
            name=name,
            total_mb=total_mb,
            free_mb=free_mb,
            external_mb=external_mb,
            external_known=True,
            index=self._index,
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
    """Snapshot of one device through NVML, with optional injected module."""

    name = "nvml"

    def __init__(self, module: Any = None, pid: int | None = None, index: int = 0) -> None:
        self._module = module
        self._pid = pid
        self._index = index

    def _module_or_raise(self) -> Any:
        try:
            return self._module if self._module is not None else _nvml_module()
        except ImportError as exc:
            raise ProviderUnavailable(str(exc)) from exc

    def device_count(self) -> int:
        module = self._module_or_raise()
        try:
            module.nvmlInit()
        except Exception as exc:
            raise ProviderUnavailable(f"nvml: {exc}") from exc
        try:
            count = getattr(module, "nvmlDeviceGetCount", None)
            if count is None:
                return 1
            return int(count())
        finally:
            shutdown = getattr(module, "nvmlShutdown", None)
            if shutdown is not None:
                shutdown()

    def read(self) -> Gpu:
        module = self._module_or_raise()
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
        handle = module.nvmlDeviceGetHandleByIndex(self._index)
        name = _as_text(module.nvmlDeviceGetName(handle))
        info = module.nvmlDeviceGetMemoryInfo(handle)
        total_mb = int(info.total) // (1024 * 1024)
        free_mb = int(info.free) // (1024 * 1024)
        query = _process_query(module)
        if query is None:
            return Gpu(name, total_mb, free_mb, 0, False, self._index)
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
        return Gpu(
            name,
            total_mb,
            free_mb,
            external_bytes // (1024 * 1024),
            known,
            self._index,
        )


def _process_query(module: Any) -> Any:
    for attribute in _PROCESS_QUERIES:
        query = getattr(module, attribute, None)
        if query is not None:
            return query
    return None


class SmiProvider:
    """Snapshot from the ``nvidia-smi`` CLI for one device (``-i <index>``)."""

    name = "smi"

    def __init__(self, binary: str = "nvidia-smi", pid: int | None = None, index: int = 0) -> None:
        self._binary = binary
        self._pid = pid
        self._index = index

    def device_count(self) -> int:
        out = self._run(["--query-gpu=index", "--format=csv,noheader,nounits"])
        rows = [row for row in csv.reader(io.StringIO(out)) if row]
        return len(rows)

    def read(self) -> Gpu:
        prefix = ["-i", str(self._index)]
        gpu_csv = self._run(
            [*prefix, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"]
        )
        rows = [row for row in csv.reader(io.StringIO(gpu_csv)) if row]
        if not rows:
            raise ProviderUnavailable("smi: nvidia-smi reported no GPU")
        # ``-i`` already filters to one device on real hardware; if the tool
        # still lists every device, pick the row of the requested index.
        row = rows[self._index] if self._index < len(rows) else rows[0]
        try:
            name = row[0].strip()
            total_mb = _mb(row[1])
            free_mb = _mb(row[2])
        except (IndexError, ValueError):
            raise ProviderUnavailable(f"smi: unexpected GPU output: {row!r}") from None
        try:
            apps_csv = self._run(
                [*prefix, "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"]
            )
        except ProviderUnavailable:
            return Gpu(name, total_mb, free_mb, 0, False, self._index)
        return Gpu(
            name,
            total_mb,
            free_mb,
            _external_mb(apps_csv, self._pid),
            True,
            self._index,
        )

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


def get_provider(name: str = "auto", index: int = 0) -> Provider:
    """Return a working provider; ``auto`` picks fake, then NVML, then smi.

    ``index`` is the device to read; ``auto`` probes device 0 to find which
    provider works, then returns that provider configured for ``index``.
    """
    if name == "fake":
        return FakeProvider(index=index)
    if name == "nvml":
        return NvmlProvider(index=index)
    if name == "smi":
        return SmiProvider(index=index)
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
        return factory(index=index)
    raise ProviderUnavailable("no GPU provider available: " + "; ".join(attempts))
