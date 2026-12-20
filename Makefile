COMPOSE := docker compose -f infra/compose/docker-compose.yml --env-file infra/compose/.env
PY ?= .venv/bin/python
PROFILE := eai-phase-agent

.PHONY: help venv up up-obs down logs distribution distribution-check dashboard profile lint unit test evals loadtest

help:
	@echo "up / up-obs / down   demo stand (GPU: vLLM + observability; up-obs: observability only)"
	@echo "profile              install the Hermes profile from ./distribution"
	@echo "distribution         regenerate the phase skills and SOUL.md"
	@echo "lint unit test       ruff+mypy, unit tests, all tests (incl. real Hermes with a scripted LLM)"
	@echo "evals loadtest       eval harness report, vLLM load test"

venv:
	uv venv --python 3.14 .venv
	uv pip install --python $(PY) -e ../hermes-agent -e 'backend/gate_plugin[test]' ruff mypy

infra/compose/.env:
	cp infra/compose/.env.example $@

up: infra/compose/.env
	$(COMPOSE) --profile gpu up -d

up-obs: infra/compose/.env
	$(COMPOSE) up -d

down:
	$(COMPOSE) --profile gpu down

logs:
	$(COMPOSE) --profile gpu logs -f vllm

distribution:
	$(PY) tools/build_distribution.py

distribution-check:
	$(PY) tools/build_distribution.py --check

dashboard:
	$(PY) tools/build_dashboard.py

profile:
	hermes profile install ./distribution -y
	@echo "Fill ~/.hermes/profiles/$(PROFILE)/.env (see .env.EXAMPLE), then: hermes -p $(PROFILE) chat"

lint:
	$(PY) -m ruff check backend tools evals loadtest
	$(PY) -m mypy backend/gate_plugin/src tools

unit:
	# -m "not hermes" filters after import: pytest.importorskip("run_agent") still imports Hermes,
	# whose self-managed bootstrap would otherwise re-exec pytest into its own venv (no pytest there).
	cd backend/gate_plugin && HERMES_DISABLE_LAZY_INSTALLS=1 ../../$(PY) -m pytest -q -m "not hermes"

test:
	cd backend/gate_plugin && ../../$(PY) -m pytest -q

evals:
	$(PY) -m evals.run --report evals/REPORT.md

loadtest:
	loadtest/run.sh
