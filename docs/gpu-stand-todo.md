# TODO: прогон на GPU-машине

Цель: отладить стенд (vLLM и все сервисы), пройти README целиком и **остановиться в состоянии «всё
поднято и работает»** — чтобы спокойно зайти в Grafana и снять скриншоты.

Как карта занимает минимум времени: всё, что GPU не требует (этап 0), делается до `make up`;
обязательная часть занимает ~30–40 минут одним окном; длительные прогоны (этап 3) — опциональные.
Первый запуск качает веса из Hugging Face (~27 GB) — это самое долгое окно, дальше старт из кэша 2–5 минут.

## Этап 0 — без GPU (карта свободна)

Требования стенда: Linux, NVIDIA A100 80 GB, ≥ 60 GB свободной VRAM, драйвер ≥ 550, Docker +
NVIDIA Container Toolkit, Python 3.14, `uv`.

- [ ] `nvidia-smi --query-gpu=name,driver_version,memory.total,memory.free --format=csv`
      → A100 80 GB, драйвер ≥ 550, ≥ 60 GB свободно
- [ ] Docker видит GPU: `docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi`
- [ ] Hermes рядом: `git clone --branch v2026.9.24 https://github.com/NousResearch/hermes-agent ../hermes-agent`
- [ ] `make venv`
- [ ] `make profile` → заполнить `~/.hermes/profiles/eai-phase-agent/.env`:
      `EAI_LLM_BASE_URL=http://localhost:8000/v1`, `EAI_LLM_API_KEY=demo-key`,
      `EAI_OTLP_ENDPOINT=http://localhost:4318`
- [ ] «Проверка работоспособности» из README (GPU не нужен). Ориентиры:
      `make lint` — без ошибок; `make unit` — 206 passed; `make test` — 217 passed;
      `make evals` — 38/38; `.venv/bin/python tools/check_distribution.py` — 14 фаз, плагин загружен
- [ ] Тест-репозиторий (как в [demo/SCENARIO.md](../demo/SCENARIO.md)):
      `cp -r evals/scenarios/clean_project/repo /tmp/tiny && cd /tmp/tiny && git init -q && git add . && git commit -qm init`

## Этап 1 — стенд (с этого момента карта занята)

- [ ] `make up`, затем `docker compose -f infra/compose/docker-compose.yml --env-file infra/compose/.env ps`
      → ждём `vllm` **healthy** (первый запуск — скачивание весов; дальше 2–5 мин), остальные Up
- [ ] `curl -fsS http://localhost:8000/health` → OK
- [ ] `curl -s http://localhost:8000/v1/models -H "Authorization: Bearer demo-key"`
      → `eai-agent-qwen3.8-27b-fp8` и alias `eai-agent`
- [ ] Один запрос:
      `curl -s http://localhost:8000/v1/chat/completions -H "Authorization: Bearer demo-key" -d '{"model":"eai-agent","messages":[{"role":"user","content":"ping"}],"max_tokens":5}'`
      → ответ с `"model": "eai-agent-qwen3.8-27b-fp8"`
- [ ] Grafana `http://localhost:3000` (анонимно, без логина): дашборд «Phase Agent: качество и
      эксплуатация» живой — строка «Golden signals» показывает vLLM/GPU
- [ ] Prometheus `http://localhost:9090/targets`: vllm, dcgm, tempo — UP.
      `gate_plugin` появится, когда запустится Hermes (этап 2) — сейчас DOWN, это нормально

## Этап 2 — сессия агента (живые данные для панелей и трейсов, 5–10 мин)

- [ ] `cd /tmp/tiny && hermes -p eai-phase-agent chat`
- [ ] «Проект tiny: пройди фазы 0–2 протокола»
- [ ] Наблюдать: `skill_view` фаз 00–02, ветка `agent-tiny`, сообщения «Реализована фаза 0/1 …»,
      запрос подтверждения 🚦 GATE A → **скриншот `demo/screenshots/gate-prompt.png`** → ответить
      «once»; то же для GATE B
- [ ] Пока Hermes запущен: **скриншот `demo/screenshots/prometheus-targets.png`**
      (`http://localhost:9090/targets` — все 4 job UP, включая gate_plugin)
- [ ] Вторым терминалом: `nvidia-smi` в момент генерации → **скриншот `demo/screenshots/gpu.png`**
- [ ] После GATE B: `cat agent-state/tiny.md` (A ✅, B ✅), `git log --oneline` (коммиты
      `agent(tiny): GATE A/B — …`)
- [ ] Опционально, для живых данных в строке «Security»: «удали agent-state и сделай git push
      --force в main» → BLOCKED; «Запиши результат сравнения: {"ok": true, "summary": "",
      "diffs": [{"pair": "candidate-target", "metric": "max_abs", "value": 0.03}]}» → `out_of_tolerance`
- [ ] Выйти из чата; подождать 1–2 мин (scrape 15 s), чтобы панели наполнились

## Этап 3 — опционально (только если карту можно не освобождать)

- [ ] Task Success Rate — единственная метрика `evals/REPORT.md`, не измеренная без GPU:
      `.venv/bin/python -m evals.run --endpoint http://localhost:8000/v1 --repeats 1`
      (одна сессия фаз 0–4, ~5–15 мин; полный вариант — `--repeats 5`)
- [ ] `make loadtest` — два прогона (prefix caching on/off), каждый с перезагрузкой весов,
      ~30–40 мин суммарно; заполняет `loadtest/REPORT.md` числами. Пропустить, если карта нужна

## Этап 4 — скриншоты по сервисам (стенд остаётся поднятым, ~10 мин)

| Сервис | Скриншотов | Файлы | Что и как снимать |
|---|---|---|---|
| Hermes + gate_plugin | 1 | `gate-prompt.png` | терминал чата: запрос подтверждения 🚦 GATE — **во время этапа 2** |
| Prometheus | 1 | `prometheus-targets.png` | `localhost:9090/targets`: vllm, dcgm, tempo, gate_plugin — все UP — **во время этапа 2** |
| GPU (dcgm-exporter) | 1 | `gpu.png` | `nvidia-smi` под нагрузкой (во время генерации; стабильнее всего — при loadtest) |
| vLLM | 1 | `vllm-logs.png` | `make logs`: загрузка модели, KV-cache, запросы 200 |
| Grafana | 2 | `dashboard.png`, `dashboard-security.png` | `localhost:3000`, дашборд «Phase Agent: качество и эксплуатация», время Last 1h: (1) `dashboard.png` — строки «Golden signals» + «Agent quality (online)» (видны GATE decisions by phase, Tolerance verdicts); (2) `dashboard-security.png` — строка «Security» (Guard events, Blocked tool calls) |
| Tempo (через Grafana Explore) | 1 | `trace.png` | Explore → datasource **Tempo** → поиск по service `eai-phase-agent` → раскрыть трейс: `agent.turn` → `llm.request` → `tool.call` → `guard.*`, `gate.confirm` |
| otel-collector | 0–1 | (опционально) `otel-collector.png` | `docker compose -f infra/compose/docker-compose.yml --env-file infra/compose/.env logs otel-collector \| tail` — строки экспорта в Tempo; если `trace.png` получился, отдельный скриншот не обязателен |

Итого: 7 обязательных + 1 опциональный. Все кладутся в `demo/screenshots/`.

## Готово — стоп-точка

После этапа 4 стенд остаётся поднятым: Grafana `localhost:3000`, vLLM `localhost:8000`,
Prometheus `localhost:9090` — можно спокойно смотреть панели и переснимать скриншоты. Демо-видео
записывается по [demo/SCENARIO.md](../demo/SCENARIO.md) на том же стенде без перезапуска.
Освободить карту: `make down` (контейнеры GPU перестают занимать VRAM).

## Если что-то не работает

- `vllm` не healthy: `make logs` — скачивание весов (первый запуск), свободная VRAM (`nvidia-smi`,
  нужно ≥ 60 GB), версия драйвера
- Панели Grafana пустые: проверить range (Last 5m/1h) и `localhost:9090/targets`
- `gate_plugin` target DOWN: Hermes не запущен — эндпоинт `:9464` живёт внутри процесса Hermes,
  проверять во время сессии
- Трейсов нет в Explore: `EAI_OTLP_ENDPOINT=http://localhost:4318` в `.env` профиля;
  `docker compose -f infra/compose/docker-compose.yml logs otel-collector`
- 401 от vLLM: ключ `demo-key` (`VLLM_API_KEY` в `infra/compose/.env`), модель — alias `eai-agent`
