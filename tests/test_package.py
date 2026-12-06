"""Package-level tests for the v0.1 skeleton."""

import sys
import tomllib
from pathlib import Path

import vramq

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_import_does_not_load_pynvml() -> None:
    assert "pynvml" not in sys.modules


def test_pyproject_version_matches_package_version() -> None:
    with PYPROJECT.open("rb") as fh:
        pyproject = tomllib.load(fh)

    assert pyproject["project"]["version"] == vramq.__version__
