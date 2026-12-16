"""Pure admission logic: may this request run right now?

The module takes plain data in and returns plain data out.  It performs no
I/O, never decides how long to wait, and imports neither :mod:`vramq.state`
nor :mod:`vramq.gpu`, so every decision is replayable in a test without a
card.

The VRAM balance never subtracts the same memory twice: ``free_mb`` already
excludes what our own processes have allocated, so only the part of the
committed reservations that has not been allocated yet is subtracted again.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

DEFAULT_MARGIN_MB = 512


@dataclass(frozen=True)
class Request:
    vram_mb: int
    exclusive: bool = False
    priority: int = 0


@dataclass(frozen=True)
class Decision:
    verdict: Literal["run", "wait", "reject"]
    reason: str
    available_mb: int | None
    ahead: int
    budget_mb: int | None


class AdmissionError(RuntimeError):
    """The request or the margin is invalid, so no decision can be made."""


class _GpuView(Protocol):
    """The read-only slice of a GPU snapshot that admission needs."""

    @property
    def total_mb(self) -> int | None: ...

    @property
    def free_mb(self) -> int | None: ...

    @property
    def external_mb(self) -> int: ...

    @property
    def external_known(self) -> bool: ...


def _device_of(entry: Mapping[str, Any]) -> int:
    """Device index of an entry; version-1 entries without ``device`` are 0."""
    return int(entry.get("device", 0))


def _ahead(state: Mapping[str, Any], priority: int, device: int) -> int:
    """Waiters on ``device`` that outrank a request arriving at the tail of its priority."""
    waiters = state["waiters"]
    return sum(
        1
        for entry in waiters.values()
        if int(entry["priority"]) >= priority and _device_of(entry) == device
    )


def evaluate(
    request: Request,
    state: Mapping[str, Any],
    gpu: _GpuView,
    *,
    margin_mb: int = DEFAULT_MARGIN_MB,
    device: int = 0,
) -> Decision:
    """Decide whether ``request`` fits on ``device`` right now; ``state`` is not modified."""
    if request.vram_mb <= 0:
        raise AdmissionError(f"vram_mb must be positive, got {request.vram_mb}")
    if margin_mb < 0:
        raise AdmissionError(f"margin_mb must not be negative, got {margin_mb}")

    reservations = [
        entry for entry in state["reservations"].values() if _device_of(entry) == device
    ]
    ahead = _ahead(state, request.priority, device)

    total = gpu.total_mb
    free = gpu.free_mb
    if total is None or free is None:
        return Decision("wait", "VRAM is unknown", None, ahead, None)

    committed = sum(int(entry["vram_mb"]) for entry in reservations)
    if gpu.external_known:
        our_used = max(0, (total - free) - gpu.external_mb)
        pending = max(0, committed - our_used)
    else:
        pending = committed
    available = max(0, free - pending)
    budget = available - margin_mb

    if request.vram_mb > total - margin_mb:
        return Decision(
            "reject",
            f"needs {request.vram_mb} MB but the GPU has {total} MB",
            available,
            ahead,
            budget,
        )
    if any(bool(entry["exclusive"]) for entry in reservations):
        return Decision("wait", "an exclusive job holds the GPU", available, ahead, budget)
    if request.exclusive and reservations:
        return Decision("wait", "exclusive job needs an empty GPU", available, ahead, budget)
    if request.vram_mb <= budget:
        return Decision(
            "run",
            f"fits with {budget - request.vram_mb} MB to spare",
            available,
            ahead,
            budget,
        )
    return Decision(
        "wait",
        f"needs {request.vram_mb} MB, {available} MB available",
        available,
        ahead,
        budget,
    )


def queue_order(state: Mapping[str, Any], *, device: int = 0) -> list[str]:
    """Waiter ids on ``device`` sorted by descending priority, then by arrival (``seq``)."""
    waiters = state["waiters"]
    return sorted(
        (wid for wid, entry in waiters.items() if _device_of(entry) == device),
        key=lambda wid: (-int(waiters[wid]["priority"]), int(waiters[wid]["seq"])),
    )


def next_to_admit(
    state: Mapping[str, Any],
    gpu: _GpuView,
    *,
    margin_mb: int = DEFAULT_MARGIN_MB,
    device: int = 0,
) -> str | None:
    """The head of the queue on ``device`` if it fits now, otherwise ``None``.

    Only the head is considered.  Admitting a smaller entry past a head that
    does not fit would starve that head forever, so the queue stops here.
    """
    order = queue_order(state, device=device)
    if not order:
        return None
    head = order[0]
    entry = state["waiters"][head]
    request = Request(
        vram_mb=int(entry["vram_mb"]),
        exclusive=bool(entry["exclusive"]),
        priority=int(entry["priority"]),
    )
    if evaluate(request, state, gpu, margin_mb=margin_mb, device=device).verdict == "run":
        return head
    return None
