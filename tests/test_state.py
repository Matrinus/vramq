"""Table-driven tests for the Z2 state store."""

import json
import logging
import multiprocessing
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from vramq.state import Reservation, State, StateLockTimeout, StateStore, StateVersionError

SRC = Path(__file__).resolve().parents[1] / "src"


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    return env


def _start_holder(code: str) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=_env(),
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "ready"
    return proc


def _stop_holder(proc: subprocess.Popen[str]) -> None:
    proc.kill()
    proc.communicate(timeout=10)


def _hold_code(home: Path, rid: str) -> str:
    return (
        "import sys\n"
        "from pathlib import Path\n"
        "from vramq.state import StateStore\n"
        f"store = StateStore(Path({str(home)!r}))\n"
        f"with store.hold({rid!r}):\n"
        "    print('ready', flush=True)\n"
        "    sys.stdin.read()\n"
    )


def _state_lock_code(home: Path) -> str:
    return (
        "import fcntl, os, sys\n"
        f"fd = os.open({str(home / 'state.lock')!r}, os.O_RDWR | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('ready', flush=True)\n"
        "sys.stdin.read()\n"
    )


def _add_waiter_worker(args: tuple[str, int, Any]) -> int:
    home, index, release = args
    store = StateStore(Path(home))
    waiter = store.add_waiter(
        pid=os.getpid(),
        vram_mb=1024,
        exclusive=False,
        priority=0,
        command=["job", str(index)],
    )
    with store.hold(waiter["id"]):
        release.wait(timeout=60)
    return waiter["seq"]


def _add_reservation(store: StateStore, vram_mb: int = 4096) -> Reservation:
    return store.add_reservation(
        pid=os.getpid(),
        vram_mb=vram_mb,
        exclusive=False,
        priority=0,
        command=["python", "train.py"],
    )


# 1


def test_empty_directory_starts_from_version_2(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)

    state = store.read()

    assert state["version"] == 2
    assert state["reservations"] == {}
    assert state["waiters"] == {}
    assert stat.S_IMODE(home.stat().st_mode) == 0o700


# 2


def test_two_reservations_get_sequence_numbers(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)

    first = store.add_reservation(
        pid=os.getpid(), vram_mb=4096, exclusive=False, priority=0, command=["a"]
    )
    second = store.add_reservation(
        pid=os.getpid(), vram_mb=2048, exclusive=False, priority=1, command=["b"]
    )
    state = store.read()

    assert first["seq"] == 1
    assert second["seq"] == 2
    assert state["next_seq"] == 3
    assert set(state["reservations"]) == {first["id"], second["id"]}
    assert not list(home.glob("*.tmp"))


# 3


def test_twenty_parallel_waiters_keep_distinct_sequences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Twenty spawned interpreters on a slow CI runner can wait more than the
    # default 5 s for the state lock; the children inherit this env var.
    monkeypatch.setenv("VRAMQ_LOCK_TIMEOUT", "60")
    home = tmp_path / "home"
    store = StateStore(home)
    ctx = multiprocessing.get_context("spawn")

    release = ctx.Event()
    procs = [
        ctx.Process(target=_add_waiter_worker, args=((str(home), index, release),))
        for index in range(20)
    ]
    for proc in procs:
        proc.start()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and len(store.read()["waiters"]) < 20:
        if any(proc.exitcode not in (None, 0) for proc in procs):
            break
        time.sleep(0.05)

    state = store.read()
    seqs = [waiter["seq"] for waiter in state["waiters"].values()]
    release.set()
    for proc in procs:
        proc.join(timeout=60)

    assert len(state["waiters"]) == 20
    assert sorted(seqs) == list(range(1, 21))
    assert len(set(seqs)) == 20
    assert not list(home.glob("*.tmp"))


# 4


def test_corrupt_json_is_backed_up_and_reset(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    (home / "state.json").write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="vramq.state"):
        state = store.read()

    assert state["version"] == 2
    assert state["reservations"] == {}
    assert state["waiters"] == {}
    backups = list(home.glob("state.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"
    assert any(
        record.levelno == logging.WARNING and record.name == "vramq.state"
        for record in caplog.records
    )
    json.loads((home / "state.json").read_text(encoding="utf-8"))


# 5


def test_prune_removes_reservation_with_free_lock(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=10)
    reservation = store.add_reservation(
        pid=dead.pid, vram_mb=4096, exclusive=False, priority=0, command=["dead"]
    )
    (home / "run" / f"{reservation['id']}.lock").touch()

    state = store.read()

    assert reservation["id"] not in state["reservations"]


# 6


def test_prune_keeps_reservation_with_held_lock(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    reservation = store.add_reservation(
        pid=os.getpid(), vram_mb=4096, exclusive=False, priority=0, command=["live"]
    )
    proc = _start_holder(_hold_code(home, reservation["id"]))
    try:
        state = store.read()

        assert reservation["id"] in state["reservations"]
    finally:
        _stop_holder(proc)


# 7


def test_kill_9_holder_is_pruned_on_next_read(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    reservation = store.add_reservation(
        pid=os.getpid(), vram_mb=4096, exclusive=False, priority=0, command=["doomed"]
    )
    proc = _start_holder(_hold_code(home, reservation["id"]))
    proc.kill()
    proc.communicate(timeout=10)

    state = store.read()

    assert reservation["id"] not in state["reservations"]


# 8


def test_mutate_exception_writes_nothing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    _add_reservation(store)
    before = (home / "state.json").read_bytes()

    def explode(state: State) -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        store.mutate(explode)

    assert (home / "state.json").read_bytes() == before
    assert not list(home.glob("*.tmp"))


# 9


def test_newer_version_is_rejected_untouched(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    state = store.read()
    state["version"] = 3
    (home / "state.json").write_text(json.dumps(state), encoding="utf-8")
    before = (home / "state.json").read_bytes()

    with pytest.raises(StateVersionError):
        store.read()

    assert (home / "state.json").read_bytes() == before
    assert not list(home.glob("state.json.corrupt-*"))


# 10


def test_lock_timeout_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    proc = _start_holder(_state_lock_code(home))
    monkeypatch.setenv("VRAMQ_LOCK_TIMEOUT", "0.1")
    try:
        with pytest.raises(StateLockTimeout):
            store.read()
    finally:
        _stop_holder(proc)


# 11


def test_two_noop_mutations_are_byte_identical(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    _add_reservation(store)

    store.mutate(lambda state: None)
    first = (home / "state.json").read_bytes()
    store.mutate(lambda state: None)

    assert (home / "state.json").read_bytes() == first


# 12


def test_unknown_document_keys_survive_a_write(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    document = {
        "version": 1,
        "next_seq": 1,
        "updated_at": "2026-12-06T15:22:33Z",
        "reservations": {},
        "waiters": {},
        "future": {"mode": "from-a-newer-version"},
    }
    (home / "state.json").write_text(json.dumps(document), encoding="utf-8")

    store.add_waiter(pid=os.getpid(), vram_mb=1024, exclusive=False, priority=0, command=["wait"])
    saved = json.loads((home / "state.json").read_text(encoding="utf-8"))

    assert saved["future"] == {"mode": "from-a-newer-version"}


def test_prune_drops_a_waiter_whose_process_is_gone(tmp_path: Path) -> None:
    """Waiters hold no lock, so a dead PID is the only signal that they are gone."""
    store = StateStore(tmp_path / "home")
    store.mutate(
        lambda state: state["waiters"].update(
            {
                "ghost": {
                    "id": "ghost",
                    "pid": 999_999,
                    "vram_mb": 1,
                    "exclusive": False,
                    "priority": 0,
                    "seq": 99,
                    "command": ["gone"],
                    "since": "2026-12-06T00:00:00Z",
                    "device": 0,
                }
            }
        )
    )

    assert "ghost" not in store.read()["waiters"]


def test_prune_drops_a_lockless_reservation_once_its_process_is_dead(
    tmp_path: Path,
) -> None:
    """A process killed between registering and holding would otherwise leak VRAM."""
    store = StateStore(tmp_path / "home")
    store.mutate(
        lambda state: state["reservations"].update(
            {
                "halfway": {
                    "id": "halfway",
                    "pid": 999_999,
                    "vram_mb": 9216,
                    "exclusive": False,
                    "priority": 0,
                    "seq": 1,
                    "command": ["died"],
                    "started_at": "2026-12-06T00:00:00Z",
                    "device": 0,
                }
            }
        )
    )

    assert store.read()["reservations"] == {}
