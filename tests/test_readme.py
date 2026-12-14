"""Z7: the README must be true for this commit, and demo.sh must be repeatable."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import vramq
from vramq import cli, runner
from vramq.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
README = ROOT / "README.md"
DESIGN = ROOT / "docs" / "design.md"
DEMO = ROOT / "demo.sh"

_BASH_FENCES = {"```bash", "```sh", "```shell"}
_SIZE = re.compile(r"--vram\s+(\d+[KkMmGg])\b")


def _env(home: Path, *, fake: str | None = "16000,16000") -> dict[str, str]:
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


def _bash_blocks(text: str) -> list[list[str]]:
    """Every fenced bash/sh/shell block, as lists of lines."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("```"):
            if current is not None:
                current.append(line)
            continue
        if current is None:
            current = [] if stripped in _BASH_FENCES else None
        else:
            blocks.append(current)
            current = None
    return blocks


def _readme_commands(text: str) -> set[str]:
    """Subcommands used by ``vramq ...`` lines inside README bash blocks."""
    commands: set[str] = set()
    for block in _bash_blocks(text):
        for raw in block:
            line = raw.split("#", 1)[0].strip()
            if not line.startswith("vramq "):
                continue
            words = line.split()
            if len(words) > 1 and not words[1].startswith("-"):
                commands.add(words[1])
    return commands


def _subcommands() -> set[str]:
    parser = build_parser()
    action = next(item for item in parser._actions if isinstance(item, argparse._SubParsersAction))
    return set(action.choices)


def test_1_every_readme_command_is_a_real_subcommand(tmp_path: Path) -> None:
    commands = _readme_commands(README.read_text(encoding="utf-8"))
    assert commands, "README has no fenced 'vramq ...' command"
    assert commands <= _subcommands(), commands - _subcommands()

    env = _env(tmp_path / "home")
    for command in sorted(commands):
        result = _cli([command, "--help"], env)
        assert result.returncode == 0, (command, result.stderr)
        assert command in result.stdout


def test_2_status_line_matches_the_package_version() -> None:
    match = re.search(r"\*\*Status: (v[0-9][^ *]*)", README.read_text(encoding="utf-8"))
    assert match is not None, "README has no '**Status: vX.Y.Z' line"
    assert match.group(1) == f"v{vramq.__version__}"


def test_3_readme_sizes_pass_dry_run(tmp_path: Path) -> None:
    sizes = sorted(set(_SIZE.findall(README.read_text(encoding="utf-8"))))
    assert sizes, "README has no '--vram SIZE' example"
    env = _env(tmp_path / "home")
    for size in sizes:
        result = _cli(["run", "--vram", size, "--dry-run"], env)
        assert result.returncode in (0, 6), (size, result.returncode, result.stderr)
        assert result.stdout.split(":", 1)[0] in ("run", "reject"), (size, result.stdout)


def test_4_exit_code_table_covers_the_code_constants() -> None:
    text = README.read_text(encoding="utf-8")
    section = text.split("## Exit codes", 1)[1].split("\n## ", 1)[0]
    documented = {int(code) for code in re.findall(r"^\|\s*(\d{1,3})\s*\|", section, re.MULTILINE)}
    constants = {
        cli.EXIT_OK,
        cli.EXIT_PROBLEMS,
        cli.EXIT_USAGE,
        cli.EXIT_NO_ENTRY,
        runner.EXIT_UNKNOWN_VRAM,
        runner.EXIT_TIMEOUT,
        runner.EXIT_NEVER_FITS,
        runner.EXIT_STATE,
        runner.EXIT_SPAWN,
    }
    assert documented == constants, (sorted(documented), sorted(constants))
    assert {0, 2, 3, 4, 5, 6, 7, 127} <= documented


def test_5_cancel_never_signals_a_foreign_process(tmp_path: Path) -> None:
    text = README.read_text(encoding="utf-8")
    assert "Kill" in text and "cancel" in text, "README lost the 'does not kill' row"

    foreign = subprocess.Popen(["sleep", "30"])
    try:
        result = _cli(["cancel", str(foreign.pid)], _env(tmp_path / "home"))
        assert result.returncode == 5, (result.stdout, result.stderr)
        assert foreign.poll() is None, "cancel killed a process it did not start"
    finally:
        foreign.kill()
        foreign.wait()


def test_6_demo_is_repeatable_and_leaves_an_empty_state(tmp_path: Path) -> None:
    runs = []
    for home in (tmp_path / "home1", tmp_path / "home2"):
        runs.append(
            subprocess.run(
                ["bash", str(DEMO)],
                capture_output=True,
                text=True,
                env=_env(home),
                cwd=ROOT,
                timeout=120,
                check=False,
            )
        )
    for result in runs:
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert "all 5 steps behaved as expected" in result.stdout
    assert runs[0].stdout == runs[1].stdout, "demo.sh output is not deterministic"
    assert runs[0].stderr == runs[1].stderr

    state = json.loads((tmp_path / "home2" / "state.json").read_text(encoding="utf-8"))
    assert state["reservations"] == {}
    assert state["waiters"] == {}


def test_7_demo_stays_out_of_the_default_cache_dir(tmp_path: Path) -> None:
    cache = Path.home() / ".cache" / "vramq"

    def listing() -> tuple[bool, list[str]]:
        if not cache.exists():
            return (False, [])
        return (True, sorted(str(path) for path in cache.rglob("*")))

    before = listing()
    result = subprocess.run(
        ["bash", str(DEMO)],
        capture_output=True,
        text=True,
        env=_env(tmp_path / "home"),
        cwd=ROOT,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert listing() == before, "demo.sh wrote into ~/.cache/vramq"
    assert (tmp_path / "home" / "state.json").exists()


def test_8_readme_has_no_forbidden_install_or_formula() -> None:
    text = README.read_text(encoding="utf-8")
    assert "reserve_pct" not in text
    assert "python -m pip install vramq" in text
    assert "no PyPI release" not in text, "0.1.0 is published; the README must say so"


def test_9_design_notes_the_rejected_alternatives() -> None:
    text = DESIGN.read_text(encoding="utf-8")
    section = text.split("## Rejected alternatives", 1)[1].split("\n## ", 1)[0]
    assert "MIG" in section
    assert "kill" in section.lower() and "process" in section.lower()


def test_10_make_demo_runs() -> None:
    make = shutil.which("make")
    assert make is not None, "make is not installed"
    result = subprocess.run(
        [make, "demo", f"PY={sys.executable}"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "all 5 steps behaved as expected" in result.stdout
