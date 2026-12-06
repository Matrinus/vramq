# Progress log

Task | files | measurement | numbers | commit
---- | ----- | ----------- | ------- | ------
Z1 | pyproject.toml, src/vramq/{__init__,cli}.py, .github/workflows/ci.yml, tests/{conftest,test_cli,test_package}.py | `make check PY=.venv/bin/python` (ruff format/check + pyright + pytest); fresh `.venv`: `pip install -e ".[dev]"` + `vramq --version` | 16 files formatted, ruff clean, pyright 0 errors, 5 passed; `vramq --version` -> 0.1.0; no args/unknown flag -> exit 2; `import vramq` without pynvml | 9c42c91
