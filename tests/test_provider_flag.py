"""Z8: ``--provider`` picks a provider and never falls back silently."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _env(home: Path, *, fake: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    env["VRAMQ_HOME"] = str(home)
    if fake is None:
        env.pop("VRAMQ_FAKE_GPU", None)
    else:
        env["VRAMQ_FAKE_GPU"] = fake
    return env


def _cli(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "vramq.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_fake_provider_with_the_variable_works(tmp_path: Path) -> None:
    result = _cli(["status", "--provider", "fake"], _env(tmp_path / "home", fake="16000,16000"))
    assert result.returncode == 0, result.stderr
    assert "provider: fake" in result.stdout
    assert "16000 MB total" in result.stdout


def test_fake_provider_without_the_variable_exits_3(tmp_path: Path) -> None:
    result = _cli(["status", "--provider", "fake"], _env(tmp_path / "home"))
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert "VRAMQ_FAKE_GPU" in result.stderr
    assert result.stdout == ""


@pytest.mark.skipif(
    importlib.util.find_spec("pynvml") is not None,
    reason="pynvml is installed here, so nvml may legitimately work",
)
def test_nvml_on_a_machine_without_the_library_exits_3(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = _cli(["status", "--provider", "nvml"], _env(home, fake="16000,16000"))
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert "nvml" in result.stderr
    assert not (home / "state.json").exists()


def test_explicit_provider_beats_the_auto_fallback(tmp_path: Path) -> None:
    # `auto` would use fake; a named `nvml` must not.
    result = _cli(["queue", "--provider", "nvml"], _env(tmp_path / "home", fake="16000,16000"))
    if importlib.util.find_spec("pynvml") is None:
        assert result.returncode == 3, (result.stdout, result.stderr)
    else:
        assert result.returncode in (0, 3)


def test_dry_run_uses_the_named_provider(tmp_path: Path) -> None:
    env = _env(tmp_path / "home", fake="16000,16000")
    ok = _cli(["run", "--vram", "9G", "--dry-run", "--provider", "fake"], env)
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.startswith("run:")

    broken = _cli(["run", "--vram", "9G", "--dry-run", "--provider", "nvml"], env)
    if importlib.util.find_spec("pynvml") is None:
        assert broken.returncode == 3, (broken.stdout, broken.stderr)
        assert "nvml" in broken.stderr
    assert not (tmp_path / "home" / "state.json").exists()


def test_doctor_with_a_named_provider(tmp_path: Path) -> None:
    env = _env(tmp_path / "home", fake="16000,16000")
    ok = _cli(["doctor", "--provider", "fake"], env)
    assert ok.returncode == 0, (ok.stdout, ok.stderr)
    assert "provider fake: ok" in ok.stdout
    assert "provider nvml" not in ok.stdout

    broken = _cli(["doctor", "--provider", "fake"], _env(tmp_path / "home"))
    assert broken.returncode == 3, (broken.stdout, broken.stderr)
    assert "provider fake: unavailable" in broken.stdout


def test_global_position_of_the_flag(tmp_path: Path) -> None:
    env = _env(tmp_path / "home", fake="16000,16000")
    result = _cli(["--provider", "fake", "status"], env)
    assert result.returncode == 0, result.stderr
    assert "provider: fake" in result.stdout


def test_unknown_provider_is_a_usage_error(tmp_path: Path) -> None:
    result = _cli(["status", "--provider", "bogus"], _env(tmp_path / "home"))
    assert result.returncode == 2
    assert "invalid choice" in result.stderr
    assert not (tmp_path / "home" / "state.json").exists()
