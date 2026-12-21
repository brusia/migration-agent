# eai-migration-agent

Выпускной проект курса **ai-architector**.

Агент `eai-phase-agent` на ядре Hermes Agent ведёт инженера по 14-фазному протоколу работы над проектом:
12 фаз закрываются блокирующим quality gate (🚦 GATE A–L — без явного подтверждения инженера фаза не закрыта),
фазы 0 и 3 — контрольной точкой (✅ CHECKPOINT). В проекте: Profile Distribution, плагин `gate_plugin`
(механика GATE, проверка допусков, guardrails, телеметрия), демо-стенд с self-hosted LLM и наблюдаемостью,
Eval Harness и нагрузочный прогон.

- Расхождения реализации с ADR/C4, включая причину заглушек, — [docs/architecture-divergences.md](docs/architecture-divergences.md).
- Архитектура, ADR и C4 — репозиторий `ai-architecture`.

## Состав

| Путь | Что это |
|---|---|
| `distribution/` | Hermes Profile Distribution: `distribution.yaml`, `SOUL.md`, `config.yaml`, `skills/phase-00…13` — 14 фаз-заглушек |
| `backend/gate_plugin/` | Плагин: `phase_gate` (блокирующий GATE), Tolerance Judge, State Writer, Command Policy, Context Guard, API Check, Token Budget, Telemetry Exporter + тесты |
| `tools/` | `build_distribution.py` (генерация фаз и SOUL.md), `build_dashboard.py`, `check_distribution.py` |
| `evals/` | Eval Harness: 2 сценария (чистый проект, «ловушка»), реальный Hermes со скриптованными LLM-«нарушителем» и инженером, `REPORT.md` |
| `infra/compose/` | Демо-стенд: vLLM, OTel Collector, Tempo, Prometheus, Grafana (+дашборд), dcgm-exporter |
| `infra/helm/vllm/` | Опционально (не тестировался): vLLM в namespace платформенной команды (ADR-007); на GPU проверен только docker-compose |
| `loadtest/` | Нагрузочный прогон LLM-эндпоинта и генератор `REPORT.md` |
| `demo/` | Отчёт о прогоне GPU-стенда и скриншоты |

## Фазы — заглушки

Содержимое фаз намеренно обобщено: без специфики предметной области, стеков и библиотек. Каждая фаза —
цикл «выполни работу фазы N → запусти тесты и валидацию → пройди проверку фазы», а инженер видит от агента
сообщения вида:

> Реализована фаза 0, пора переходить к следующей.

> Реализована фаза 1. Запускаю тесты и валидацию, затем quality gate фазы 1 — покажу результат и попрошу
> подтверждение.

Протокол, под который агент построен, — внутренняя разработка команды-заказчика, публиковать его фазы в
выпускном проекте нельзя, поэтому в `distribution/` стоят заглушки. Суть проекта при этом не теряется:
блокирующий GATE, журнал статусов вне репозитория, guardrails, Tolerance Judge и телеметрия не зависят от
того, что написано в фазах. Реальная команда подставляет свой протокол в `tools/build_distribution.py`:

```bash
make distribution            # перегенерировать distribution/skills/ и distribution/SOUL.md
make distribution-check      # проверка в CI: закоммиченное совпадает с генерацией
```

Файлы генерируются и коммитятся, чтобы профиль ставился из одного этого репозитория.

## Запуск

Требования: Python 3.14 и `uv`; Hermes Agent `v2026.9.24` в `../hermes-agent`
(`git clone --branch v2026.9.24 https://github.com/NousResearch/hermes-agent ../hermes-agent`).
Для стенда: Linux, NVIDIA A100 80 GB (≥ 60 GB VRAM под веса FP8 + KV-cache), драйвер ≥ 550, Docker и
NVIDIA Container Toolkit.

```bash
make venv                         # .venv: Hermes + gate_plugin (entry point hermes_agent.plugins)
make up                           # vLLM (alias eai-agent) + наблюдаемость; `make up-obs` — без GPU
make profile                      # hermes profile install ./distribution
# ~/.hermes/profiles/eai-phase-agent/.env:
#   EAI_LLM_BASE_URL=http://localhost:8000/v1  EAI_LLM_API_KEY=demo-key  EAI_OTLP_ENDPOINT=http://localhost:4318
cd <репозиторий проекта> && hermes -p eai-phase-agent chat
```

`gate_plugin` ставится в то же Python-окружение, что и Hermes (`uv pip install ./backend/gate_plugin`):
дистрибуция профиля Python-пакеты не устанавливает, она закрепляет версию плагина и включает его в
`plugins.enabled`.

Grafana — `http://localhost:3000` (дашборд «Phase Agent: качество и эксплуатация»), трейсы — Explore →
Tempo, метрики плагина — `http://localhost:9464/metrics` (на хосте, внутри процесса Hermes).

## Проверка работоспособности

```bash
make lint            # ruff + mypy --strict
make unit            # unit и контрактные тесты (без LLM)
make test            # + интеграционные: реальный Hermes AIAgent со скриптованной LLM
make evals           # Eval Harness → evals/REPORT.md (инварианты ADR-004)
.venv/bin/python tools/check_distribution.py   # профиль ставится, 14 фаз, плагин загружен, shared metrics выключены
```

## Что проверено, а что нет

**Проверено в сборочном окружении** (macOS, без GPU и Docker): `make lint`, `make unit`, `make test`
(реальный Hermes AIAgent со скриптованной LLM), `make evals` (38/38 инвариантов ADR-004 в скриптованном
режиме), `check_distribution.py` (профиль, 14 фаз, плагин).

**Проверено на GPU-машине** (A100 80 GB, только docker-compose стенд `infra/compose/`): подъём vLLM и
наблюдаемости, сессия Hermes с GATE, guardrails и Tolerance Judge, Task Success Rate с реальной моделью
(`evals/REPORT.md`), нагрузочный прогон (`loadtest/REPORT.md`), скриншоты (`demo/README.md`).

**Не проверено:**

- **Helm-чарт** `infra/helm/vllm/` — поднимался только docker-compose вариант.
- **Сам стенд целиком**: vLLM под нагрузкой в составе платформы, отказные сценарии (падение сервисов,
  восстановление), обновление образа vLLM.
- **Долгий прогон агента** на реальном (не эталонном) проекте и фазы 4–12 на живой модели: в GPU-прогоне
  Task Success Rate покрыт фазами 0–4, остальное — только скриптованным режимом.
- **Совместимость с другими окружениями** (другие GPU/драйверы, версии vLLM) — проверено на одной A100
  80 GB с драйвером ≥ 550 и vLLM 0.35.

Чек-лист прогона на GPU-машине — [docs/gpu-stand-checklist.md](docs/gpu-stand-checklist.md).
