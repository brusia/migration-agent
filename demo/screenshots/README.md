# Скриншоты

Снимаются на GPU-стенде по [SCENARIO.md](../SCENARIO.md); пошаговые инструкции, когда и что снимать,
порядок относительно сессии агента — в [docs/gpu-stand-todo.md](../../docs/gpu-stand-todo.md)
(этап 4). Два снимка делаются **во время** сессии агента: `gate-prompt.png` и
`prometheus-targets.png` (target `gate_plugin` живёт, пока запущен Hermes).

| Сервис | Файл | Что видно |
|---|---|---|
| Hermes + gate_plugin | `gate-prompt.png` | запрос подтверждения 🚦 GATE в чате |
| Prometheus | `prometheus-targets.png` | `localhost:9090/targets`: vllm, dcgm, tempo, gate_plugin — все UP |
| GPU (dcgm-exporter) | `gpu.png` | `nvidia-smi` под нагрузкой |
| vLLM | `vllm-logs.png` | загрузка модели, KV-cache, запросы 200 |
| Grafana | `dashboard.png` | строки «Golden signals» + «Agent quality (online)» |
| Grafana | `dashboard-security.png` | строка «Security»: guard events, blocked tool calls |
| Tempo (Grafana Explore) | `trace.png` | трейс `agent.turn → llm.request → tool.call → guard.* / gate.confirm` |
| otel-collector | `otel-collector.png` (опционально) | логи экспорта трейсов в Tempo |

Все 7 обязательных скриншотов сняты на GPU-стенде (A100 80 GB, GPU 2) в декабре 2026.
