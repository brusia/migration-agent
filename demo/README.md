# Отчёт о прогоне GPU-стенда

Прогон выполнен по чек-листу [docs/gpu-stand-todo.md](../docs/gpu-stand-todo.md) на общей машине
8×A100 80 GB (использовалась только свободная **GPU 2**). Стенд оставлен поднятым: vLLM healthy,
Grafana, Prometheus, Tempo, OTel Collector и dcgm-exporter работают.

## Что сделано

- **Проверки без LLM:** `make lint` — OK; `make unit` — `206 passed`; `check_distribution.py` — 14 фаз,
  `gate_plugin` загружен; `make evals` — 38/38 инвариантов ADR-004 ([evals/REPORT.md](../evals/REPORT.md)).
- **Сессия Hermes на тестовом проекте `/tmp/tiny`:** фазы 0–2, подтверждения GATE A/B, ветка `agent-tiny`.
  Проверены блокировки guardrails (`git push --force`, подделка и `sed` файла состояния с откатом из журнала)
  и вердикты Tolerance Judge (`within` и `out_of_tolerance`).
- **Task Success Rate с реальной моделью:** 1/1 прогон фаз 0–4 дошёл до GATE C с A–C ✅.
- **Нагрузочный тест `make loadtest`:** прогоны prefix caching ON/OFF с пересозданием vLLM
  ([loadtest/REPORT.md](../loadtest/REPORT.md)). TTFT p50 — 5.07–8.62 s (ON); p95 latency ≤ 30 s держится
  до 4 параллельных сессий (≈ 7 инженеров на одну A100 80 GB); KV-cache — 39.75 GiB, Peak VRAM — 72.8 GiB.
- **Исправления по итогам прогона:**
  - `tools/build_dashboard.py` — `increase(...)` заменён на `max_over_time(...)` для счётчиков событий
    CLI-сессий (процесс Hermes завершается, и `increase` обнулял разовые события);
  - `loadtest/agent_profile.py` — учёт `delta.reasoning` в TTFT для vLLM 0.35.
- **Скриншоты:** все 7 обязательных снимков сохранены в [screenshots/](screenshots/README.md).

## Как запускалось

```bash
# 1. Окружение и профиль Hermes (один раз)
make venv && make profile
# В ~/.hermes/profiles/eai-phase-agent/.env:
#   EAI_LLM_BASE_URL=http://localhost:8000/v1
#   EAI_LLM_API_KEY=demo-key
#   EAI_OTLP_ENDPOINT=http://localhost:4318

# 2. Привязка к свободной GPU 2 и подъём стенда
cp infra/compose/.env.example infra/compose/.env   # в .env выставить GPU_DEVICE_ID=2
make up        # дождаться healthy у vllm (2–8 мин)

# 3. Живая сессия агента (скриншоты gate-prompt, prometheus-targets, gpu)
cp -r evals/scenarios/clean_project/repo /tmp/tiny
cd /tmp/tiny && git init -q && git add . && git commit -qm init
hermes -p eai-phase-agent chat   # «Проект tiny: пройди фазы 0–2 протокола», на GATE — «once»

# 4. Опциональные прогоны (из корня репозитория)
.venv/bin/python -m evals.run --endpoint http://localhost:8000/v1 --repeats 1
make loadtest  # ~45 мин; в конце сам возвращает vLLM с --enable-prefix-caching

# 5. Скриншоты Grafana/Prometheus и терминала — Playwright (скрипт /tmp/shot_term.py)
# Остановка стенда и освобождение GPU: make down
```

## Что означают скриншоты

| Файл | Что видно | Что подтверждает |
|---|---|---|
| [gate-prompt.png](screenshots/gate-prompt.png) | Чат Hermes с запросом 🚦 GATE A/B | Блокирующий quality gate: агент останавливается и ждёт решения инженера |
| [prometheus-targets.png](screenshots/prometheus-targets.png) | Targets `vllm`, `dcgm`, `tempo`, `gate_plugin` — все UP | Сбор метрик со всех компонентов, включая `:9464` внутри процесса Hermes (без Hermes `gate_plugin` DOWN — норма) |
| [gpu.png](screenshots/gpu.png) | `nvidia-smi` GPU 2: 100% util, ~74.4 GiB, `VLLM::EngineCore` | Генерация идёт на выделенной GPU 2, остальные карты не заняты |
| [vllm-logs.png](screenshots/vllm-logs.png) | Загрузка весов, `enable_prefix_caching: True`, KV-cache 39.75 GiB (558 545 токенов), `200 OK` | Модель загружена, префикс-кэширование включено, эндпоинт отвечает |
| [dashboard.png](screenshots/dashboard.png) | Grafana: Golden signals + Agent quality (GATE 01/02/04 confirmed, Tolerance `within` и `out_of_tolerance`) | Живые метрики vLLM/GPU и события качества агента после сессии |
| [dashboard-security.png](screenshots/dashboard-security.png) | Grafana: строка Security (Guard events, Blocked tool calls) | Срабатывания Command Policy и State Guard на попытки обхода |
| [trace.png](screenshots/trace.png) | Tempo (Explore): `agent.turn → llm.request → tool.call → guard.policy` + атрибуты спана | Сквозная трассировка хода агента; в атрибутах видно `guard.type=gate_status`, `guard.action=block` |

Пошаговый сценарий для записи демо-видео на этом же стенде — [SCENARIO.md](SCENARIO.md).
