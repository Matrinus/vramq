"""Run one command once the VRAM admission gate admits it.

The admission decision and the reservation write happen inside a single
``StateStore.mutate`` transaction, so two runners can never both see the same
free bytes and both commit.  A runner that has to wait registers one queue
entry and keeps it until it is admitted, which lets the queue stay fair
without ever reserving memory it does not use yet.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from typing import cast

from vramq.admission import Decision, Request, evaluate, queue_order
from vramq.gpu import Gpu, Provider, ProviderUnavailable, get_provider
from vramq.state import (
    Reservation,
    State,
    StateLockTimeout,
    StateStore,
    StateVersionError,
)

EXIT_UNKNOWN_VRAM = 3
EXIT_TIMEOUT = 4
EXIT_NEVER_FITS = 6
EXIT_STATE = 7
EXIT_SPAWN = 127


def _timestamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id(state: State) -> str:
    """A reservation id that does not collide with anything in ``state``."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    while True:
        rid = f"{stamp}-{secrets.token_hex(3)}"
        if rid not in state["reservations"] and rid not in state["waiters"]:
            return rid


def _reserve(
    store: StateStore,
    request: Request,
    command: list[str],
    snapshot: Gpu,
    margin_mb: int,
    waiter: tuple[str, int] | None,
    device: int,
) -> tuple[Decision, str | None]:
    """Decide and, when admitted, commit the reservation in one transaction.

    ``waiter`` is ``(id, seq)`` for a runner that already queued.  Its seq is
    reused for the reservation, so queueing costs exactly one sequence number
    per process.
    """
    outcome: dict[str, object] = {}

    def mutate(state: State) -> None:
        decision = evaluate(request, state, snapshot, margin_mb=margin_mb, device=device)
        outcome["decision"] = decision
        if decision.verdict != "run":
            return
        order = queue_order(state, device=device)
        if waiter is not None:
            if not order or order[0] != waiter[0]:
                return
        elif decision.ahead:
            # Someone with at least this priority is queued ahead of us.
            return
        if waiter is not None:
            state["waiters"].pop(waiter[0], None)
            seq = waiter[1]
        else:
            seq = state["next_seq"]
            state["next_seq"] += 1
        rid = _new_id(state)
        state["reservations"][rid] = Reservation(
            id=rid,
            pid=os.getpid(),
            vram_mb=request.vram_mb,
            exclusive=request.exclusive,
            priority=request.priority,
            seq=seq,
            command=list(command),
            started_at=_timestamp(),
            device=device,
        )
        outcome["rid"] = rid

    store.mutate(mutate)
    return cast(Decision, outcome["decision"]), cast(str | None, outcome.get("rid"))


def _signal_group(pid: int, signum: int) -> None:
    try:
        os.killpg(pid, signum)
    except ProcessLookupError:
        pass


def _supervise(command: list[str], grace: float, keep_fd: int | None = None) -> int:
    """Run ``command`` in its own session and mirror its exit code.

    ``keep_fd`` (the reservation lock) is inherited so the reservation outlives
    a SIGKILLed runner: the child is the one using the VRAM.
    """
    try:
        proc = subprocess.Popen(
            command,
            start_new_session=True,
            pass_fds=(keep_fd,) if keep_fd is not None else (),
        )
    except FileNotFoundError:
        print(f"cannot run {command[0]!r}: command not found", file=sys.stderr)
        return EXIT_SPAWN

    forwarded: list[int] = []

    def forward(signum: int, _frame: object) -> None:
        forwarded.append(signum)
        _signal_group(proc.pid, signum)

    previous = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        deadline: float | None = None
        while True:
            if forwarded and deadline is None:
                deadline = time.monotonic() + grace
            wait_for = 0.1 if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=wait_for)
                break
            except subprocess.TimeoutExpired:
                if deadline is not None and time.monotonic() >= deadline:
                    _signal_group(proc.pid, signal.SIGKILL)
                    proc.wait()
                    break
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    assert proc.returncode is not None
    if proc.returncode < 0:
        return 128 - proc.returncode
    return proc.returncode


def _run(
    command: list[str],
    *,
    vram_mb: int,
    exclusive: bool,
    priority: int,
    timeout: float,
    poll_interval: float,
    grace: float,
    margin_mb: int,
    provider: Provider,
    store: StateStore,
    device: int = 0,
    dry_run: bool = False,
) -> int:
    request = Request(vram_mb=vram_mb, exclusive=exclusive, priority=priority)
    if dry_run:
        snapshot = provider.read()
        decision = evaluate(request, store.read(), snapshot, margin_mb=margin_mb, device=device)
        print(f"{decision.verdict}: {decision.reason}")
        return EXIT_NEVER_FITS if decision.verdict == "reject" else 0
    deadline = time.monotonic() + timeout if timeout > 0 else None
    waiter_id: str | None = None
    waiter_seq: int | None = None
    waiter_lock = contextlib.ExitStack()
    try:
        while True:
            try:
                snapshot = provider.read()
            except ProviderUnavailable as exc:
                print(f"VRAM is unmeasurable: {exc}", file=sys.stderr)
                return EXIT_UNKNOWN_VRAM
            if snapshot.total_mb is None or snapshot.free_mb is None:
                print(f"VRAM is unmeasurable (provider: {provider.name})", file=sys.stderr)
                return EXIT_UNKNOWN_VRAM
            waiter = (
                (waiter_id, waiter_seq)
                if waiter_id is not None and waiter_seq is not None
                else None
            )
            decision, rid = _reserve(store, request, command, snapshot, margin_mb, waiter, device)
            if decision.verdict == "reject":
                print(decision.reason, file=sys.stderr)
                return EXIT_NEVER_FITS
            if rid is not None:
                waiter_lock.close()
                waiter_id = None
                waiter_seq = None
                with store.hold(rid) as lock_fd:
                    try:
                        return _supervise(command, grace, lock_fd)
                    finally:
                        # Still holding the lock: the entry must not look orphaned.
                        store.remove_reservation(rid)
            if waiter_id is None:
                entry = store.add_waiter(
                    pid=os.getpid(),
                    vram_mb=vram_mb,
                    exclusive=exclusive,
                    priority=priority,
                    command=list(command),
                    device=device,
                )
                waiter_id = str(entry["id"])
                waiter_seq = int(entry["seq"])
                waiter_lock.enter_context(store.hold(waiter_id))
            if deadline is not None and time.monotonic() >= deadline:
                print(
                    f"timed out after {timeout:g}s waiting for {vram_mb} MB",
                    file=sys.stderr,
                )
                return EXIT_TIMEOUT
            time.sleep(poll_interval)
    finally:
        # Remove the entry while its lock is still held, or prune drops it on
        # disk-free state and the write never happens.
        if waiter_id is not None:
            store.remove_waiter(waiter_id)
        waiter_lock.close()


def run(
    command: list[str],
    *,
    vram_mb: int,
    exclusive: bool = False,
    priority: int = 0,
    timeout: float = 0.0,
    poll_interval: float = 2.0,
    grace: float = 10.0,
    margin_mb: int = 512,
    dry_run: bool = False,
    device: int = 0,
    provider: Provider | str | None = None,
    store: StateStore | None = None,
) -> int:
    """Run ``command`` under the admission gate on ``device`` and return the
    exit code to use.

    ``provider`` may be a provider name (``auto``, ``fake``, ``nvml``, ``smi``);
    an explicitly named provider that does not work is exit 3, never a fallback.
    """
    try:
        if provider is None:
            provider = get_provider(index=device)
        elif isinstance(provider, str):
            provider = get_provider(provider, device)
        count = provider.device_count()
        if device >= count:
            print(
                f"device {device} not found ({count} devices)",
                file=sys.stderr,
            )
            return EXIT_UNKNOWN_VRAM
        if store is None:
            store = StateStore()
        return _run(
            command,
            vram_mb=vram_mb,
            exclusive=exclusive,
            priority=priority,
            timeout=timeout,
            poll_interval=poll_interval,
            grace=grace,
            margin_mb=margin_mb,
            device=device,
            provider=provider,
            store=store,
            dry_run=dry_run,
        )
    except ProviderUnavailable as exc:
        print(f"VRAM is unmeasurable: {exc}", file=sys.stderr)
        return EXIT_UNKNOWN_VRAM
    except (StateLockTimeout, StateVersionError) as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE
