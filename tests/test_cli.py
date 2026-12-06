"""CLI contract tests for the v0.1 skeleton."""

import os
import subprocess
import sys
from pathlib import Path

import vramq

SRC = Path(__file__).resolve().parents[1] / "src"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    return subprocess.run(
        [sys.executable, "-m", "vramq.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_version_flag_prints_version() -> None:
    result = run_cli("--version")

    assert result.returncode == 0
    # Derived, not hardcoded: the release bump must not break this test.
    assert result.stdout == f"vramq {vramq.__version__}\n"


def test_no_arguments_prints_usage_to_stdout() -> None:
    result = run_cli()

    assert result.returncode == 2
    assert "usage:" in result.stdout
    assert result.stderr == ""


def test_unknown_flag_prints_usage_to_stderr() -> None:
    result = run_cli("--nope")

    assert result.returncode == 2
    assert "usage:" in result.stderr
    assert result.stdout == ""
