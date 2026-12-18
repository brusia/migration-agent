PY ?= .venv/bin/python
PROFILE := eai-phase-agent

.PHONY: help venv distribution distribution-check profile lint unit test evals

help:
	@echo "profile              install the Hermes profile from ./distribution"
	@echo "distribution         regenerate the phase skills and SOUL.md"
	@echo "lint unit test       ruff+mypy, unit tests, all tests"
	@echo "evals                eval harness report"

venv:
	uv venv --python 3.14 .venv
	uv pip install --python $(PY) -e ../hermes-agent -e 'backend/gate_plugin[test]' ruff mypy

distribution:
	$(PY) tools/build_distribution.py

distribution-check:
	$(PY) tools/build_distribution.py --check

profile:
	hermes profile install ./distribution -y
	@echo "Fill ~/.hermes/profiles/$(PROFILE)/.env (see .env.EXAMPLE), then: hermes -p $(PROFILE) chat"

lint:
	$(PY) -m ruff check backend tools evals
	$(PY) -m mypy backend/gate_plugin/src tools

unit:
	cd backend/gate_plugin && ../../$(PY) -m pytest -q -m "not hermes"

test:
	cd backend/gate_plugin && ../../$(PY) -m pytest -q

evals:
	$(PY) -m evals.run --report evals/REPORT.md
