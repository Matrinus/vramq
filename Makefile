PY ?= python3

.PHONY: check fmt test lint type

check: lint type test

fmt:
	$(PY) -m ruff format .

lint:
	$(PY) -m ruff format --check
	$(PY) -m ruff check .

type:
	$(PY) -m pyright

test:
	$(PY) -m pytest -q
