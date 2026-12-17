"""CLI command contract tests for Z6 (status, queue, cancel, doctor, --dry-run)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from vramq.admission import queue_order
from vramq.cli import build_parser, parse_size
from vramq.state import StateStore

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BUSY = ROOT / "tests" / "fixtures" / "busy.py"


def _env(
    home: Path, *, fake: str | None = "16000,16000", path: str | None = None
) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    env["VRAMQ_HOME"] = str(home)
    if fake is None:
        env.pop("VRAMQ_FAKE_GPU", None)
    else:
        env["VRAMQ_FAKE_GPU"] = fake
    if path is not None:
        env["PATH"] = path
    return env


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


def _read_state(home: Path) -> dict[str, Any]:
    path = home / "state.json"
    if not path.exists():
        return {"reservations": {}, "waiters": {}, "next_seq": 1}
    return json.loads(path.read_text(encoding="utf-8"))


def _entry(*, vram_mb: int, priority: int = 0) -> dict[str, Any]:
    return {
        "vram_mb": vram_mb,
        "exclusive": False,
        "priority": priority,
        "command": ["python", "train.py"],
    }


def test_1_parse_size_accepts_suffixes_and_rejects_fractions(tmp_path: Path) -> None:
    assert parse_size("13G") == 13312
    assert parse_size("512M") == 512
    assert parse_size("1536K") == 1  # rounded down
    assert parse_size("9000") == 9000
    assert parse_size("13g") == 13312  # case-insensitive

    env = _env(tmp_path / "home")
    for bad in ("1.5G", "garbage", "0", "12T", "-5"):
        result = _run(["run", "--dry-run", "--vram", bad], env)
        assert result.returncode == 2, (bad, result.stderr)
    assert not (tmp_path / "home" / "state.json").exists()


def test_2_status_on_an_empty_state(tmp_path: Path) -> None:
    result = _run(["status"], _env(tmp_path / "home"))
    assert result.returncode == 0, result.stderr
    assert "no reservations" in result.stdout


def test_3_status_json_schema(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    store.add_reservation(pid=os.getpid(), **_entry(vram_mb=9000))
    store.add_waiter(pid=os.getpid(), **_entry(vram_mb=4000))

    result = _run(["status", "--json"], _env(home))
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert set(doc) == {
        "device",
        "provider",
        "gpu",
        "available_mb",
        "reservations",
        "waiters",
        "counts",
    }
    assert doc["device"] == 0
    assert set(doc["gpu"]) == {"total_mb", "free_mb", "external_mb", "external_known"}
    assert doc["counts"] == {"reservations": 1, "waiters": 1}
    assert len(doc["reservations"]) == 1
    reservation = doc["reservations"][0]
    assert set(reservation) == {
        "id",
        "pid",
        "vram_mb",
        "exclusive",
        "priority",
        "seq",
        "age_s",
        "command",
    }
    assert reservation["vram_mb"] == 9000
    assert reservation["command"] == ["python", "train.py"]
    assert reservation["age_s"] >= 0
    assert doc["available_mb"] == 16000 - 9000


def test_4_queue_follows_admission_order(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    first = store.add_waiter(pid=os.getpid(), **_entry(vram_mb=1000, priority=1))
    high_a = store.add_waiter(pid=os.getpid(), **_entry(vram_mb=1000, priority=5))
    high_b = store.add_waiter(pid=os.getpid(), **_entry(vram_mb=1000, priority=5))
    expected = queue_order(store.read())
    assert expected == [high_a["id"], high_b["id"], first["id"]]

    result = _run(["queue", "--json"], _env(home))
    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout)["waiters"]
    assert [row["id"] for row in rows] == expected
    assert [row["position"] for row in rows] == [1, 2, 3]
    assert all(row["waiting_s"] >= 0 for row in rows)


def test_5_cancel_a_waiter_by_id(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    waiter = store.add_waiter(pid=os.getpid(), **_entry(vram_mb=2000))

    result = _run(["cancel", str(waiter["id"])], _env(home))
    assert result.returncode == 0, result.stderr
    assert _read_state(home)["waiters"] == {}


def test_6_cancel_a_reservation_signals_the_live_process(tmp_path: Path) -> None:
    home = tmp_path / "home"
    env = _env(home)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vramq.cli",
            "run",
            "--vram",
            "7000",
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
        deadline = time.monotonic() + 20
        rid = None
        while time.monotonic() < deadline:
            reservations = _read_state(home)["reservations"]
            if reservations:
                rid = next(iter(reservations))
                break
            time.sleep(0.05)
        assert rid is not None, "the runner never registered a reservation"

        result = _run(["cancel", rid, "--grace", "2"], env)
        assert result.returncode == 0, result.stderr
        assert proc.wait(timeout=20) != 0
    finally:
        if proc.poll() is None:
            proc.kill()
    assert _read_state(home)["reservations"] == {}


def test_7_cancel_unknown_pid_exits_5(tmp_path: Path) -> None:
    result = _run(["cancel", "999999"], _env(tmp_path / "home"))
    assert result.returncode == 5
    assert "999999" in result.stderr


def test_8_cancel_pid_zero_is_a_usage_error(tmp_path: Path) -> None:
    result = _run(["cancel", "0"], _env(tmp_path / "home"))
    assert result.returncode == 2
    assert result.stderr


def test_9_doctor_with_a_fake_gpu_exits_0(tmp_path: Path) -> None:
    result = _run(["doctor"], _env(tmp_path / "home"))
    assert result.returncode == 0, result.stderr
    assert "provider fake: ok" in result.stdout


def test_10_doctor_without_any_provider_exits_1(tmp_path: Path) -> None:
    result = _run(["doctor"], _env(tmp_path / "home", fake=None, path=""))
    assert result.returncode == 1
    for name in ("fake", "nvml", "smi"):
        assert name in result.stdout


def test_11_doctor_reports_corrupt_backups_as_a_warning(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    backup = home / "state.json.corrupt-20261206T000000"
    backup.write_text("{not json", encoding="utf-8")

    result = _run(["doctor"], _env(home))
    assert result.returncode == 0, result.stderr
    assert backup.name in result.stdout
    assert "warning" in result.stdout


def test_12_dry_run_prints_the_verdict_and_writes_nothing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = _run(["run", "--dry-run", "--vram", "9000"], _env(home))
    assert result.returncode == 0, result.stderr
    assert "run" in result.stdout
    assert not (home / "state.json").exists()


def test_13_dry_run_of_impossible_work_exits_6(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = _run(["run", "--dry-run", "--vram", "99999"], _env(home))
    assert result.returncode == 6
    assert "reject" in result.stdout
    assert not (home / "state.json").exists()


def test_14_every_readme_command_exists_in_the_cli(tmp_path: Path) -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## What it does", 1)[1].split("\n## ", 1)[0]
    commands = set()
    for raw in section.splitlines():
        line = raw.strip()
        if line.startswith("vramq "):
            commands.add(line.split()[1])
    assert commands, "README's 'What it does' section has no commands"

    parser = build_parser()
    subparsers = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    assert commands <= set(subparsers.choices)

    env = _env(tmp_path / "home")
    for command in sorted(commands):
        result = _run([command, "--help"], env)
        assert result.returncode == 0, (command, result.stderr)
