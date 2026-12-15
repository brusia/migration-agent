PY ?= .venv/bin/python

.PHONY: help venv lint test

help:
	@echo "venv          create .venv and install Hermes + the gate_plugin"
	@echo "lint test     ruff+mypy, all tests"

venv:
	uv venv --python 3.14 .venv
	uv pip install --python $(PY) -e ../hermes-agent -e 'backend/gate_plugin[test]' ruff mypy

lint:
	$(PY) -m ruff check backend
	$(PY) -m mypy backend/gate_plugin/src

test:
	cd backend/gate_plugin && ../../$(PY) -m pytest -q
