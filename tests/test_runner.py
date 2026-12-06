"""End-to-end tests for ``vramq run`` (Z5 case table)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from vramq.state import StateStore

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BUSY = ROOT / "tests" / "fixtures" / "busy.py"


def _env(
    home: Path,
    *,
    fake: str | None = "16000,16000",
    log: Path | None = None,
    path: str | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    env["VRAMQ_HOME"] = str(home)
    if fake is None:
        env.pop("VRAMQ_FAKE_GPU", None)
    else:
        env["VRAMQ_FAKE_GPU"] = fake
    if log is None:
        env.pop("BUSY_LOG", None)
    else:
        env["BUSY_LOG"] = str(log)
    if path is not None:
        env["PATH"] = path
    return env


def _read_state(home: Path) -> dict[str, Any]:
    path = home / "state.json"
    if not path.exists():
        return {"reservations": {}, "waiters": {}, "next_seq": 1}
    return json.loads(path.read_text(encoding="utf-8"))


def _wait_for(home: Path, predicate: Any, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = _read_state(home)
        if predicate(state):
            return state
        time.sleep(0.05)
    raise AssertionError(f"state condition not reached within {timeout}s: {state}")


def _children(pid: int) -> list[int]:
    result = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    return [int(row) for row in result.stdout.split()]


def _run(
    args: list[str], env: dict[str, str], timeout: float = 30.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "vramq.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )


def _intervals(log: Path) -> list[tuple[float, float]]:
    rows = [line.strip() for line in log.read_text(encoding="utf-8").splitlines()]
    starts = [float(row[1:]) for row in rows if row.startswith("+")]
    ends = [float(row[1:]) for row in rows if row.startswith("-")]
    assert len(starts) == len(ends)
    return sorted(zip(starts, ends, strict=True))


def test_1_child_exit_code_is_returned_and_state_is_empty(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = _run(
        [
            "run",
            "--vram",
            "8000",
            "--poll-interval",
            "0.1",
            "--",
            sys.executable,
            str(BUSY),
            "0.1",
            "7",
        ],
        _env(home),
    )
    assert result.returncode == 7
    state = _read_state(home)
    assert state["reservations"] == {}
    assert state["waiters"] == {}


def test_2_no_room_times_out_and_removes_the_waiter(tmp_path: Path) -> None:
    home = tmp_path / "home"
    log = tmp_path / "busy.log"
    started = time.monotonic()
    result = _run(
        [
            "run",
            "--vram",
            "6000",
            "--timeout",
            "1",
            "--poll-interval",
            "0.1",
            "--",
            sys.executable,
            str(BUSY),
            "0.1",
            "0",
        ],
        _env(home, fake="8000,500", log=log),
    )
    assert result.returncode == 4
    assert time.monotonic() - started >= 0.9
    assert _read_state(home)["waiters"] == {}
    assert not log.exists()


def test_3_work_larger_than_the_card_is_rejected(tmp_path: Path) -> None:
    home = tmp_path / "home"
    log = tmp_path / "busy.log"
    result = _run(
        [
            "run",
            "--vram",
            "20000",
            "--poll-interval",
            "0.1",
            "--",
            sys.executable,
            str(BUSY),
            "0.1",
            "0",
        ],
        _env(home, log=log),
    )
    assert result.returncode == 6
    assert not log.exists()


def test_4_second_process_starts_after_the_first_finishes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    log = tmp_path / "busy.log"
    env = _env(home, fake="8000,8000", log=log)
    first = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vramq.cli",
            "run",
            "--vram",
            "6000",
            "--poll-interval",
            "0.1",
            "--",
            sys.executable,
            str(BUSY),
            "0.6",
            "0",
        ],
        env=env,
    )
    try:
        _wait_for(home, lambda state: len(state["reservations"]) == 1)
        second = _run(
            [
                "run",
                "--vram",
                "6000",
                "--poll-interval",
                "0.1",
                "--",
                sys.executable,
                str(BUSY),
                "0.2",
                "0",
            ],
            env,
        )
    finally:
        assert first.wait(timeout=30) == 0
    assert second.returncode == 0
    intervals = _intervals(log)
    assert len(intervals) == 2
    assert intervals[1][0] >= intervals[0][1]


def test_5_sigint_is_forwarded_and_state_is_cleaned_up(tmp_path: Path) -> None:
    home = tmp_path / "home"
    env = _env(home)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vramq.cli",
            "run",
            "--vram",
            "8000",
            "--grace",
            "2",
            "--poll-interval",
            "0.1",
            "--",
            sys.executable,
            str(BUSY),
            "30",
            "0",
        ],
        env=env,
    )
    try:
        _wait_for(home, lambda state: len(state["reservations"]) == 1)
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=15) != 0
    finally:
        if proc.poll() is None:
            proc.kill()
    state = _read_state(home)
    assert state["reservations"] == {}
    assert state["waiters"] == {}


def test_6_exclusive_request_waits_for_an_idle_card(tmp_path: Path) -> None:
    home = tmp_path / "home"
    log = tmp_path / "busy.log"
    env = _env(home, fake="8000,8000", log=log)
    first = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vramq.cli",
            "run",
            "--vram",
            "7000",
            "--poll-interval",
            "0.1",
            "--",
            sys.executable,
            str(BUSY),
            "0.6",
            "0",
        ],
        env=env,
    )
    try:
        _wait_for(home, lambda state: len(state["reservations"]) == 1)
        second = _run(
            [
                "run",
                "--vram",
                "500",
                "--exclusive",
                "--poll-interval",
                "0.1",
                "--",
                sys.executable,
                str(BUSY),
                "0.1",
                "0",
            ],
            env,
        )
    finally:
        assert first.wait(timeout=30) == 0
    assert second.returncode == 0
    intervals = _intervals(log)
    assert len(intervals) == 2
    assert intervals[1][0] >= intervals[0][1]


def test_7_no_provider_gives_exit_3_and_names_the_candidates(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = _run(
        ["run", "--vram", "1000", "--", sys.executable, str(BUSY), "0.1", "0"],
        _env(home, fake=None, path=""),
    )
    assert result.returncode == 3
    for name in ("fake", "nvml", "smi"):
        assert name in result.stderr


def test_8_zero_vram_is_a_usage_error(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = _run(
        ["run", "--vram", "0", "--", sys.executable, str(BUSY), "0.1", "0"],
        _env(home),
    )
    assert result.returncode == 2
    assert not (home / "state.json").exists()


def test_9_missing_command_gives_exit_127_and_no_reservation(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = _run(
        ["run", "--vram", "1000", "--poll-interval", "0.1", "--", "vramq-no-such-command"],
        _env(home),
    )
    assert result.returncode == 127
    state = _read_state(home)
    assert state["reservations"] == {}
    assert state["waiters"] == {}


def test_10_live_reservation_records_the_vramq_pid(tmp_path: Path) -> None:
    home = tmp_path / "home"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vramq.cli",
            "run",
            "--vram",
            "7000",
            "--poll-interval",
            "0.1",
            "--",
            sys.executable,
            str(BUSY),
            "1.0",
            "0",
        ],
        env=_env(home),
    )
    try:
        state = _wait_for(home, lambda state: len(state["reservations"]) == 1)
        entries = list(state["reservations"].values())
        assert len(entries) == 1
        assert entries[0]["pid"] == proc.pid
        assert entries[0]["vram_mb"] == 7000
    finally:
        assert proc.wait(timeout=30) == 0


def test_11_sigkilled_runner_keeps_the_reservation_while_the_child_lives(
    tmp_path: Path,
) -> None:
    """SIGKILL leaves nothing to clean up, so the child inherits the lock:
    pruning must keep the entry exactly as long as the VRAM is in use."""
    home = tmp_path / "home"
    env = _env(home)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vramq.cli",
            "run",
            "--vram",
            "9000",
            "--",
            sys.executable,
            str(BUSY),
            "30",
            "0",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for(home, lambda state: len(state["reservations"]) == 1)
        children = _children(proc.pid)
        assert children, "the child process must exist"
        proc.kill()
        proc.wait(timeout=20)
        # ``read`` prunes lazily, so this is the real "next vramq command" view.
        assert len(StateStore(home).read()["reservations"]) == 1

        for pid in children:
            os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and StateStore(home).read()["reservations"]:
            time.sleep(0.1)
        assert StateStore(home).read()["reservations"] == {}
    finally:
        if proc.poll() is None:
            proc.kill()
        for pid in _children(proc.pid):
            os.kill(pid, signal.SIGKILL)
