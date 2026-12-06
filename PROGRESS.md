# Progress log

Task | files | measurement | numbers | commit
---- | ----- | ----------- | ------- | ------
Z1 | pyproject.toml, src/vramq/{__init__,cli}.py, .github/workflows/ci.yml, tests/{conftest,test_cli,test_package}.py | `make check PY=.venv/bin/python` (ruff format/check + pyright + pytest); fresh `.venv`: `pip install -e ".[dev]"` + `vramq --version` | 16 files formatted, ruff clean, pyright 0 errors, 5 passed; `vramq --version` -> 0.1.0; no args/unknown flag -> exit 2; `import vramq` without pynvml | 9c42c91
Z1.1 (Hermes) | tests/test_cli.py | świeży venv `/tmp/vq1`: `pip install -e ".[dev]"` → `vramq --version` = `vramq 0.1.0` exit 0; `vramq` bez argumentów exit 2, usage 30 B na stdout, stderr pusty; `--nope` exit 2, 75 B na stderr, stdout pusty; `import vramq` → `pynvml` nie w `sys.modules`, a `pip list` w venv nie ma żadnego pakietu nvidia. Naprawione: test wersji porównywał do twardego `0.1.0` (pękałby przy każdym bumpie) → teraz `vramq.__version__` | 5 testów, ruff 16 plików, pyright 0 | commit po Z1
Z2 | src/vramq/state.py, tests/test_state.py | `make check PY=.venv/bin/python`; standalone spawn check for the 20-waiter case | 18 files formatted, ruff clean, pyright 0 errors, 17 passed (12 Z2 + 5 Z1); 20 waiters after test 3, 20 unique seq, 3 worker PIDs, 0 `.tmp` left; state.json 0600, home 0700 | 11c2363
