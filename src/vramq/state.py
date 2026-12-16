"""State document and locking for vramq.

State lives in one JSON document guarded by an ``flock`` on ``state.lock``.
A live reservation is identified by its own ``run/<id>.lock`` file: the kernel
drops that lock when the process dies, so a free lock file is the authoritative
signal that a reservation is orphaned.  PIDs are stored for display only.
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import logging
import os
import secrets
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

CURRENT_VERSION = 2
DEFAULT_LOCK_TIMEOUT = 5.0

logger = logging.getLogger(__name__)


class StateVersionError(RuntimeError):
    """The state file was written by a newer, unsupported version."""


class StateLockTimeout(RuntimeError):
    """The state or reservation lock could not be acquired in time."""


class Reservation(TypedDict):
    id: str
    pid: int
    vram_mb: int
    exclusive: bool
    priority: int
    seq: int
    command: list[str]
    started_at: str
    device: int


class Waiter(TypedDict):
    id: str
    pid: int
    vram_mb: int
    exclusive: bool
    priority: int
    seq: int
    command: list[str]
    since: str
    device: int


class State(TypedDict):
    version: int
    next_seq: int
    updated_at: str
    reservations: dict[str, Reservation]
    waiters: dict[str, Waiter]


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp(ts: datetime) -> str:
    return ts.strftime("%Y%m%dT%H%M%S")


def _empty_state() -> State:
    return State(
        version=CURRENT_VERSION,
        next_seq=1,
        updated_at=_iso(_now()),
        reservations={},
        waiters={},
    )


def _acquire(fd: int, timeout: float, path: Path) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise StateLockTimeout(
                    f"timed out after {timeout:.1f}s waiting for {path}"
                ) from None
            time.sleep(0.01)


@contextlib.contextmanager
def _exclusive(path: Path, *, timeout: float) -> Iterator[int]:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _acquire(fd, timeout, path)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _pid_alive(pid: object) -> bool:
    """Best-effort liveness check; a PID reused by another process reads as alive."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _orphaned(lock_path: Path, pid: object) -> bool:
    """True when nobody holds the reservation's lock file."""
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except FileNotFoundError:
        return not _pid_alive(pid)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


class StateStore:
    """Read-modify-write access to one ``state.json`` under ``VRAMQ_HOME``."""

    def __init__(self, home: Path | None = None) -> None:
        raw = home if home is not None else os.environ.get("VRAMQ_HOME", "~/.cache/vramq")
        self.home = Path(raw).expanduser()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)
        self.run_dir = self.home / "run"
        self.run_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.run_dir, 0o700)
        self._state_path = self.home / "state.json"
        self._lock_path = self.home / "state.lock"

    @property
    def lock_timeout(self) -> float:
        raw = os.environ.get("VRAMQ_LOCK_TIMEOUT")
        if raw is None:
            return DEFAULT_LOCK_TIMEOUT
        try:
            return float(raw)
        except ValueError:
            logger.warning("ignoring invalid VRAMQ_LOCK_TIMEOUT=%r", raw)
            return DEFAULT_LOCK_TIMEOUT

    def read(self) -> State:
        with _exclusive(self._lock_path, timeout=self.lock_timeout):
            state, migrated = self._load()
            if self._prune(state):
                state["updated_at"] = _iso(_now())
                self._write(state)
            return state

    def mutate(self, fn: Callable[[State], None]) -> State:
        with _exclusive(self._lock_path, timeout=self.lock_timeout):
            state, migrated = self._load()
            self._prune(state)
            before = copy.deepcopy(state)
            fn(state)
            self._prune(state)
            # A migrated v1 document is rewritten as v2 even when nothing
            # else changed, so the next reader sees the current schema.
            if _content(state) == _content(before) and not migrated:
                return state
            state["updated_at"] = _iso(_now())
            self._write(state)
            return state

    def add_reservation(
        self,
        *,
        pid: int,
        vram_mb: int,
        exclusive: bool,
        priority: int,
        command: list[str],
        device: int = 0,
    ) -> Reservation:
        created: list[Reservation] = []

        def fn(state: State) -> None:
            reservation = Reservation(
                id=self._new_id(state),
                pid=pid,
                vram_mb=vram_mb,
                exclusive=exclusive,
                priority=priority,
                seq=state["next_seq"],
                command=list(command),
                started_at=_iso(_now()),
                device=device,
            )
            state["next_seq"] += 1
            state["reservations"][reservation["id"]] = reservation
            created.append(reservation)

        self.mutate(fn)
        return created[0]

    def remove_reservation(self, rid: str) -> None:
        def fn(state: State) -> None:
            state["reservations"].pop(rid, None)

        self.mutate(fn)

    def add_waiter(
        self,
        *,
        pid: int,
        vram_mb: int,
        exclusive: bool,
        priority: int,
        command: list[str],
        device: int = 0,
    ) -> Waiter:
        created: list[Waiter] = []

        def fn(state: State) -> None:
            waiter = Waiter(
                id=self._new_id(state),
                pid=pid,
                vram_mb=vram_mb,
                exclusive=exclusive,
                priority=priority,
                seq=state["next_seq"],
                command=list(command),
                since=_iso(_now()),
                device=device,
            )
            state["next_seq"] += 1
            state["waiters"][waiter["id"]] = waiter
            created.append(waiter)

        self.mutate(fn)
        return created[0]

    def remove_waiter(self, wid: str) -> None:
        def fn(state: State) -> None:
            state["waiters"].pop(wid, None)

        self.mutate(fn)

    @contextlib.contextmanager
    def hold(self, rid: str) -> Iterator[int]:
        """Hold ``run/<id>.lock`` and yield its descriptor.

        The descriptor is inheritable: a supervised child that keeps it stays
        accountable even if this process is killed, because the entry is pruned
        only once nobody holds the lock.
        """
        with _exclusive(self.run_dir / f"{rid}.lock", timeout=self.lock_timeout) as fd:
            yield fd

    def _new_id(self, state: State) -> str:
        while True:
            rid = f"{_stamp(_now())}-{secrets.token_hex(3)}"
            if rid not in state["reservations"] and rid not in state["waiters"]:
                return rid

    def _load(self) -> tuple[State, bool]:
        """Return the state and whether it was migrated from version 1."""
        try:
            raw = self._state_path.read_bytes()
        except FileNotFoundError:
            return _empty_state(), False
        try:
            doc = json.loads(raw)
            _validate(doc)
        except ValueError as exc:
            return self._recover(raw, str(exc)), False
        migrated = doc["version"] == 1
        if migrated:
            doc["version"] = CURRENT_VERSION
        return doc, migrated

    def _recover(self, raw: bytes, reason: str) -> State:
        backup = self.home / f"state.json.corrupt-{_stamp(_now())}"
        if backup.exists():
            backup = self.home / f"state.json.corrupt-{_stamp(_now())}-{os.getpid()}"
        backup.write_bytes(raw)
        os.chmod(backup, 0o600)
        logger.warning(
            "state file %s is unreadable (%s); backed up to %s and reset",
            self._state_path,
            reason,
            backup,
        )
        state = _empty_state()
        self._write(state)
        return state

    def _prune(self, state: State) -> bool:
        """Drop entries whose owning process is gone.

        A held ``run/<id>.lock`` is the kernel's proof that the process is still
        running, so a reservable lock means the reservation is orphaned. A
        reservation without a lock file only counts as orphaned when its PID is
        dead too, because a process may register before it starts holding.
        Waiters follow the same rule; a waiter that died before it could take
        its lock is caught by the PID fallback.
        """
        removed = False
        for rid in list(state["reservations"]):
            entry = state["reservations"][rid]
            if _orphaned(self.run_dir / f"{rid}.lock", entry.get("pid")):
                del state["reservations"][rid]
                removed = True
        for wid in list(state["waiters"]):
            entry = state["waiters"][wid]
            if _orphaned(self.run_dir / f"{wid}.lock", entry.get("pid")):
                del state["waiters"][wid]
                removed = True
        return removed

    def _write(self, state: State) -> None:
        payload = json.dumps(state, sort_keys=True, indent=2) + "\n"
        tmp = self.home / "state.json.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._state_path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()
            raise
        dir_fd = os.open(self.home, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        except OSError:
            # Some filesystems reject fsync on directories; the rename is still atomic.
            pass
        finally:
            os.close(dir_fd)


def _content(state: State) -> dict[str, object]:
    return {key: value for key, value in state.items() if key != "updated_at"}


def _validate(doc: object) -> None:
    if not isinstance(doc, dict):
        raise ValueError("state is not a JSON object")
    version = doc.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError("state has no integer version")
    if version > CURRENT_VERSION:
        raise StateVersionError(
            f"state version {version} is newer than supported version {CURRENT_VERSION}"
        )
    if version < 1:
        raise ValueError(f"unsupported state version {version}")
    for key in ("reservations", "waiters"):
        if key not in doc:
            doc[key] = {}
        elif not isinstance(doc[key], dict):
            raise ValueError(f"state field {key!r} is not an object")
    if "next_seq" not in doc:
        doc["next_seq"] = 1
    elif isinstance(doc["next_seq"], bool) or not isinstance(doc["next_seq"], int):
        raise ValueError("state field 'next_seq' is not an integer")
    if not isinstance(doc.get("updated_at"), str):
        doc["updated_at"] = _iso(_now())
    for collection in ("reservations", "waiters"):
        for entry in doc[collection].values():
            if not isinstance(entry, dict):
                raise ValueError(f"state field {collection!r} entries must be objects")
            # Version 1 entries carry no device; treat them as device 0.
            entry.setdefault("device", 0)
            device = entry["device"]
            if isinstance(device, bool) or not isinstance(device, int) or device < 0:
                raise ValueError(f"state field {collection!r} entry device must be an int >= 0")
