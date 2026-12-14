PY ?= python3

.PHONY: check fmt test lint type coverage demo

check: lint type test coverage

fmt:
	$(PY) -m ruff format src tests

lint:
	$(PY) -m ruff format --check src tests
	$(PY) -m ruff check src tests

type:
	$(PY) -m pyright

test:
	$(PY) -m pytest -q

coverage:
	$(PY) -m pytest -q --cov=vramq.admission --cov-report=term-missing --cov-fail-under=100

demo:
	PY=$(PY) bash demo.sh
