"""Race test: 20 runners share one card that fits exactly one 9000 MB job."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BUSY = ROOT / "tests" / "fixtures" / "busy.py"
PROCESSES = 20
TIMEOUT = 120


def _max_concurrent(log: Path) -> int:
    events: list[tuple[float, int]] = []
    for line in log.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        events.append((float(line[1:]), 1 if line[0] == "+" else -1))
    events.sort(key=lambda event: (event[0], event[1]))
    current = peak = 0
    for _, delta in events:
        current += delta
        peak = max(peak, current)
    return peak


def test_twenty_runners_never_exceed_the_card(tmp_path: Path) -> None:
    home = tmp_path / "home"
    log = tmp_path / "busy.log"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    env["VRAMQ_HOME"] = str(home)
    env["VRAMQ_FAKE_GPU"] = "16000,16000"
    env["BUSY_LOG"] = str(log)

    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "vramq.cli",
                "run",
                "--vram",
                "9000",
                "--poll-interval",
                "0.1",
                "--",
                sys.executable,
                str(BUSY),
                "0.3",
                "0",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(PROCESSES)
    ]
    outputs = [proc.communicate(timeout=TIMEOUT) for proc in procs]

    assert [proc.returncode for proc in procs] == [0] * PROCESSES, outputs
    assert _max_concurrent(log) == 1

    state_path = home / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["reservations"] == {}
    assert state["waiters"] == {}
    assert state["next_seq"] == PROCESSES + 1
