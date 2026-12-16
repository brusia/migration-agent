PY ?= .venv/bin/python

.PHONY: help venv lint unit test

help:
	@echo "venv           create .venv and install Hermes + the gate_plugin"
	@echo "lint unit test  ruff+mypy, unit tests, all tests"

venv:
	uv venv --python 3.14 .venv
	uv pip install --python $(PY) -e ../hermes-agent -e 'backend/gate_plugin[test]' ruff mypy

lint:
	$(PY) -m ruff check backend
	$(PY) -m mypy backend/gate_plugin/src

unit:
	cd backend/gate_plugin && ../../$(PY) -m pytest -q -m "not hermes"

test:
	cd backend/gate_plugin && ../../$(PY) -m pytest -q
