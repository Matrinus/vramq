PY ?= python3

.PHONY: check fmt test lint type

check: lint type test

fmt:
	ruff format .

lint:
	ruff format --check
	ruff check .

type:
	pyright

test:
	pytest -q
