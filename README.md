# eai-migration-agent

Выпускной проект курса **ai-architector**.

Агент `eai-phase-agent` на ядре Hermes Agent ведёт инженера по фазному протоколу работы над проектом:
каждая фаза закрывается блокирующим quality gate — без явного подтверждения инженера фаза не закрыта.

Каркас проекта: настройки ruff и mypy, Makefile (`make venv`, `make lint`, `make test`). Плагин
`gate_plugin`, профиль агента и тесты — в следующих коммитах.
