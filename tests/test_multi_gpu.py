"""Z9 multi-GPU contract: per-device queues, ``--device``, state v2 migration."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from vramq import gpu
from vramq.admission import Request, evaluate, next_to_admit, queue_order
from vramq.state import StateStore, StateVersionError

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
FIXTURES = Path(__file__).parent / "fixtures" / "smi"

EXIT_OK = 0
EXIT_UNKNOWN_VRAM = 3
EXIT_NO_ENTRY = 5
EXIT_NEVER_FITS = 6


def _env(home: Path, *, fake: str = "16000,16000;8000,6000") -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    env["VRAMQ_HOME"] = str(home)
    env["VRAMQ_FAKE_GPU"] = fake
    return env


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "vramq.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30.0,
        check=False,
    )


def _fake_smi(responses: list[tuple[str, str, int]]) -> tuple[Any, list[list[str]]]:
    """Fake ``subprocess.run`` returning one (stdout, stderr, code) per call."""
    calls: list[list[str]] = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        stdout, stderr, code = responses[len(calls)]
        calls.append(list(args))
        return subprocess.CompletedProcess(args, code, stdout, stderr)

    return run, calls


# 1 — fake multi-device specs


def test_fake_multi_device_specs() -> None:
    one = gpu.FakeProvider("16000,16000")
    assert one.device_count() == 1
    first = one.read()
    assert first.index == 0
    assert (first.total_mb, first.free_mb) == (16000, 16000)

    two_spec = "16000,16000;8000,6000"
    assert gpu.FakeProvider(two_spec).device_count() == 2
    snap0 = gpu.FakeProvider(two_spec).read()
    snap1 = gpu.FakeProvider(two_spec, index=1).read()
    assert snap0.index == 0 and (snap0.total_mb, snap0.free_mb) == (16000, 16000)
    assert snap1.index == 1 and (snap1.total_mb, snap1.free_mb) == (8000, 6000)

    three = gpu.FakeProvider("16000,16000;8000,6000;4000,3800,200,RTX", index=2)
    assert three.device_count() == 3
    snap2 = three.read()
    assert snap2.index == 2
    assert snap2.name == "RTX"
    assert (snap2.total_mb, snap2.free_mb, snap2.external_mb) == (4000, 3800, 200)


# 2 — fake out-of-range device


def test_fake_out_of_range_device() -> None:
    provider = gpu.FakeProvider("16000,16000;8000,6000", index=2)
    with pytest.raises(gpu.ProviderUnavailable, match=r"device 2 not found \(2 devices\)"):
        provider.read()


# 3 — fake empty device part


def test_fake_empty_device_part_is_a_config_error() -> None:
    with pytest.raises(gpu.GpuConfigError):
        gpu.FakeProvider("16000,16000;").read()


# 4 — NVML multi-device


class _MultiNvml:
    """NVML stub with two devices of different size; handles are indices."""

    def __init__(self, devices: list[tuple[str, int, int]]) -> None:
        self._devices = devices

    def nvmlInit(self) -> None:
        pass

    def nvmlShutdown(self) -> None:
        pass

    def nvmlDeviceGetCount(self) -> int:
        return len(self._devices)

    def nvmlDeviceGetHandleByIndex(self, index: int) -> int:
        return index

    def nvmlDeviceGetName(self, handle: int) -> str:
        return self._devices[handle][0]

    def nvmlDeviceGetMemoryInfo(self, handle: int) -> Any:
        _, total, free = self._devices[handle]
        mb = 1024 * 1024  # NVML reports bytes
        return type("Info", (), {"total": total * mb, "free": free * mb})()


def test_nvml_multi_device() -> None:
    module = _MultiNvml([("GPU A", 24576, 20000), ("GPU B", 12288, 10000)])
    assert gpu.NvmlProvider(module=module).device_count() == 2
    snap0 = gpu.NvmlProvider(module=module).read()
    snap1 = gpu.NvmlProvider(module=module, index=1).read()
    assert snap0.index == 0 and snap0.name == "GPU A"
    assert (snap0.total_mb, snap0.free_mb) == (24576, 20000)
    assert snap1.index == 1 and snap1.name == "GPU B"
    assert (snap1.total_mb, snap1.free_mb) == (12288, 10000)


def test_nvml_without_count_attribute_reports_one_device() -> None:
    class NoCount:
        def nvmlInit(self) -> None:
            pass

        def nvmlShutdown(self) -> None:
            pass

    assert gpu.NvmlProvider(module=NoCount()).device_count() == 1


# 5 — smi multi-device fixtures


def test_smi_multi_and_single_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    multi = (FIXTURES / "multi.txt").read_text(encoding="utf-8")
    single = (FIXTURES / "single.txt").read_text(encoding="utf-8")

    # device_count asks for one index row per device; read asks twice per call.
    run, calls = _fake_smi(
        [(multi, "", 0), (multi, "", 0), ("", "", 0), (multi, "", 0), ("", "", 0)]
    )
    monkeypatch.setattr(gpu.subprocess, "run", run)
    provider = gpu.SmiProvider(pid=os.getpid())
    assert provider.device_count() == 2
    snap0 = gpu.SmiProvider(pid=os.getpid(), index=0).read()
    snap1 = gpu.SmiProvider(pid=os.getpid(), index=1).read()
    assert snap0.index == 0 and snap0.name == "NVIDIA GeForce RTX 4090"
    assert (snap0.total_mb, snap0.free_mb) == (24564, 24000)
    assert snap1.index == 1 and snap1.name == "NVIDIA GeForce RTX 3060"
    assert (snap1.total_mb, snap1.free_mb) == (12288, 12000)
    assert calls[3][1:3] == ["-i", "1"]  # the index=1 read queries card 1

    run, calls = _fake_smi([(single, "", 0), (single, "", 0), ("", "", 0)])
    monkeypatch.setattr(gpu.subprocess, "run", run)
    assert gpu.SmiProvider(pid=os.getpid()).device_count() == 1
    snap = gpu.SmiProvider(pid=os.getpid()).read()
    assert snap.index == 0 and snap.total_mb == 16311 and snap.free_mb == 15980


# 6 — state v1 migrates to v2 on the next mutate, losing nothing


def test_v1_state_migrates_on_mutate(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    pid = os.getpid()
    document = {
        "version": 1,
        "next_seq": 3,
        "updated_at": "2026-12-06T00:00:00Z",
        "reservations": {
            "r1": {
                "id": "r1",
                "pid": pid,
                "vram_mb": 9000,
                "exclusive": False,
                "priority": 0,
                "seq": 1,
                "command": ["python", "train.py"],
                "started_at": "2026-12-06T00:00:00Z",
            }
        },
        "waiters": {
            "w1": {
                "id": "w1",
                "pid": pid,
                "vram_mb": 4000,
                "exclusive": False,
                "priority": 0,
                "seq": 2,
                "command": ["wait"],
                "since": "2026-12-06T00:00:00Z",
            }
        },
    }
    (home / "state.json").write_text(json.dumps(document), encoding="utf-8")

    store = StateStore(home)
    state = store.read()
    # v1 entries without device read as device 0 in memory...
    assert state["reservations"]["r1"]["device"] == 0
    assert state["waiters"]["w1"]["device"] == 0
    # ...and the next mutate rewrites the file as v2 with device everywhere.
    store.mutate(lambda state: None)
    saved = json.loads((home / "state.json").read_text(encoding="utf-8"))
    assert saved["version"] == 2
    assert saved["reservations"]["r1"]["device"] == 0
    assert saved["waiters"]["w1"]["device"] == 0
    assert saved["next_seq"] == 3
    assert saved["reservations"]["r1"]["vram_mb"] == 9000
    assert saved["waiters"]["w1"]["command"] == ["wait"]


# 7 — version 3 refused; device survives a round trip


def test_v3_state_rejected_and_device_persisted(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    (home / "state.json").write_text(
        json.dumps(
            {
                "version": 3,
                "next_seq": 1,
                "updated_at": "2026-12-06T00:00:00Z",
                "reservations": {},
                "waiters": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(StateVersionError):
        store.read()

    fresh = StateStore(tmp_path / "other")
    reservation = fresh.add_reservation(
        pid=os.getpid(),
        vram_mb=1000,
        exclusive=False,
        priority=0,
        command=["x"],
        device=1,
    )
    assert reservation["device"] == 1
    saved = json.loads((tmp_path / "other" / "state.json").read_text(encoding="utf-8"))
    assert saved["version"] == 2
    assert saved["reservations"][reservation["id"]]["device"] == 1
    assert fresh.read()["reservations"][reservation["id"]]["device"] == 1


# 8 — admission only counts entries of the selected device


def test_admission_filters_by_device() -> None:
    card = gpu.Gpu(name="fake", total_mb=16000, free_mb=16000, external_mb=0, external_known=True)
    state: dict[str, Any] = {
        "version": 2,
        "next_seq": 3,
        "updated_at": "2026-12-06T00:00:00Z",
        "reservations": {
            "r1": {
                "id": "r1",
                "pid": 1,
                "vram_mb": 9000,
                "exclusive": False,
                "priority": 0,
                "seq": 1,
                "command": ["x"],
                "started_at": "2026-12-06T00:00:00Z",
                "device": 1,
            }
        },
        "waiters": {
            "w1": {
                "id": "w1",
                "pid": 2,
                "vram_mb": 5000,
                "exclusive": False,
                "priority": 5,
                "seq": 2,
                "command": ["y"],
                "since": "2026-12-06T00:00:00Z",
                "device": 1,
            }
        },
    }
    # A reservation and a waiter on device 1 are invisible to device 0.
    decision = evaluate(Request(vram_mb=7000), state, card, device=0)
    assert decision.verdict == "run"
    assert decision.ahead == 0
    assert decision.available_mb == 16000
    assert queue_order(state, device=0) == []
    assert next_to_admit(state, card, device=0) is None
    # Device 1 sees its own card: the 9000 MB reservation leaves 7000 available,
    # so the 5000 MB waiter at the head fits.
    assert queue_order(state, device=1) == ["w1"]
    assert next_to_admit(state, card, device=1) == "w1"


# 9 — CLI run on device 1 of a two-card fake


def test_cli_run_device_balance(tmp_path: Path) -> None:
    env = _env(tmp_path / "home", fake="16000,16000;8000,8000")
    ok = _run(["run", "--device", "1", "--vram", "7000", "--dry-run", "--", "true"], env)
    assert ok.returncode == EXIT_OK, ok.stderr
    assert ok.stdout.startswith("run:")
    # Device 1 has 8000 MB total; 7500 MB exceeds 8000 - 512 margin.
    bad = _run(["run", "--device", "1", "--vram", "7500", "--dry-run", "--", "true"], env)
    assert bad.returncode == EXIT_NEVER_FITS
    assert bad.stdout.startswith("reject: needs 7500 MB")


# 10 — CLI status --json shows only the selected card and a top-level device


def test_cli_status_json_device(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    pid = os.getpid()
    store.add_reservation(
        pid=pid,
        vram_mb=9000,
        exclusive=False,
        priority=0,
        command=["python", "train.py"],
        device=1,
    )
    store.add_waiter(pid=pid, vram_mb=1000, exclusive=False, priority=0, command=["wait"], device=0)
    result = _run(["status", "--json", "--device", "1"], _env(home, fake="16000,16000;8000,8000"))
    assert result.returncode == EXIT_OK, result.stderr
    doc = json.loads(result.stdout)
    assert doc["device"] == 1
    assert doc["counts"] == {"reservations": 1, "waiters": 0}
    assert doc["reservations"][0]["vram_mb"] == 9000


# 11 — CLI status with an out-of-range device


def test_cli_status_out_of_range_device(tmp_path: Path) -> None:
    result = _run(["status", "--device", "5"], _env(tmp_path / "home"))
    assert result.returncode == EXIT_UNKNOWN_VRAM
    assert result.stdout == ""
    assert result.stderr.strip() == "device 5 not found (2 devices)"


# 12 — cancel only looks at the selected device


def test_cli_cancel_other_device_not_found(tmp_path: Path) -> None:
    home = tmp_path / "home"
    store = StateStore(home)
    reservation = store.add_reservation(
        pid=os.getpid(), vram_mb=1000, exclusive=False, priority=0, command=["x"], device=1
    )
    result = _run(["cancel", reservation["id"], "--device", "0"], _env(home))
    assert result.returncode == EXIT_NO_ENTRY
    assert "no reservation or waiter with id" in result.stderr
