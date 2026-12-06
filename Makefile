PY ?= python3

.PHONY: check fmt test lint type coverage

check: lint type test coverage

fmt:
	$(PY) -m ruff format .

lint:
	$(PY) -m ruff format --check
	$(PY) -m ruff check .

type:
	$(PY) -m pyright

test:
	$(PY) -m pytest -q

coverage:
	$(PY) -m pytest -q --cov=vramq.admission --cov-report=term-missing --cov-fail-under=100
