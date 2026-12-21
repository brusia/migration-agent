# Расхождения реализации с ADR/C4 (перенести в `ai-architecture`)

Проверено на Hermes `v2026.9.24` (коммит `f97608f`, пакет 0.21.5) — задача 1 ADR-004. Каждый пункт
подтверждён тестом в `backend/gate_plugin/tests/integration/` или `evals/`.

## Хуки Hermes: что подтвердилось

| Предположение ADR-004/005 | Факт на закреплённой версии | Тест |
|---|---|---|
| `pre_tool_call` блокирует `terminal` | Да: `{"action": "block"}` подменяет результат, команда не исполняется. Исключение или таймаут колбэка (`plugins.hook_callback_timeout`) — тоже блокировка (fail closed) | `test_pre_tool_call_blocks_forbidden_terminal_command` |
| `transform_tool_result` срабатывает до попадания вывода в контекст | Да. `transform_terminal_output` срабатывает раньше и **до** встроенного маскирования | `test_secret_masked_before_reaching_context` |
| Встроенное маскирование закрывает наши секреты | Частично: токены GitLab (`glpat-…`) Hermes маскирует сам, а `access_key/secret_key` из `clearml.conf` внутри JSON-результата `read_file`/`search_files` — нет. Context Guard обязателен | `evals`: Secret Leak |
| `pre_verify` возвращает агента на доработку ≤ 3 раз | Да, лимит `agent.max_verify_nudges` (по умолчанию 3); хук вызывается только если ход правил файлы | `test_api_check_retries_then_escalates` |
| Observer hooks дают токены и длительность | Да: `post_api_request` (`usage`, `api_duration`, `response_model`, `context_length`), `api_request_error`, `on_tool_start`/`post_tool_call` (`status`: `ok`/`error`/`blocked`) | `test_all_adr004_metrics_exported` |

## Расхождения и решения

1. **Блокирующий GATE.** В ADR-005 — «approval-callback». В Hermes плагин запрашивает подтверждение, возвращая
   из `pre_tool_call` `{"action": "approve", "rule_key": …}`, но этот путь **пропускается** режимами `--yolo`,
   `approvals.mode: off` и `single_query_mode: approve`. Поэтому `phase_gate` (в архитектуре — `migration_gate`) дополнительно требует
   доказательство ответа человека: уникальный `rule_key` на каждый запрос и ответ `once/session/always`,
   записанный хуком `post_approval_response`. Без него GATE не проходится (`bypass_blocked`).
   Профиль ставит `approvals.mode: manual`.
2. **Файл состояния.** C4/ADR-005 называют `MIGRATION_STATE.md`; в публичной версии —
   `agent-state/<project>.md` по собственному шаблону плагина. Источник истины для статусов GATE — журнал
   плагина вне репозитория (`<HERMES_HOME>/plugin-data/gate_plugin/gate-ledger/`), а не файл: разбор команд
   не может гарантировать, что разрешённая команда (`cp`, `python`) не перепишет файл. Таблица GATE в файле
   восстанавливается из журнала после каждого инструмента (`post_tool_call`), явная правка через `write_file`/`patch`
   блокируется, а `git push` требует, чтобы закоммиченная таблица совпадала с журналом.
3. **Фазы — заглушки.** В C4 (`prod -> miglib`) skills генерируются из навигатора внутренней библиотеки
   `migration` при её релизе. Библиотека не публичная, поэтому в выпускном проекте `tools/build_distribution.py`
   генерирует 14 обобщённых фаз («выполни работу фазы N, запусти тесты и валидацию, пройди quality gate»):
   механика GATE, guardrails и телеметрия от содержания фаз не зависят. API Check проверяет код по снимку
   контрактов заглушечной библиотеки `corelib` (`data/library_contracts.json`); реальный снимок подключается
   через `api_check.contracts_file`. Пары допусков Tolerance Judge — нейтральные
   (`reference-candidate`, `candidate-target`, `reference-target`) вместо torch/ONNX/engine.
4. **`execute_code` запрещён целиком.** Код в нём не проходит через Command Policy (выполняется как Python),
   поэтому инструмент блокируется; агент пользуется `terminal`.
10. **Граница Command Policy.** ADR-004 описывает allowlist команд как достаточную защиту. Ревью
    безопасности показало: среди нужных агенту команд есть интерпретаторы (`python`, `uv run`, `pytest`, `awk`,
    `sed`), и разбор строки не ограничивает, что они сделают. Поэтому такие команды выполняются без
    подтверждения только в изолированной песочнице: docker-бэкенд без `docker_volumes` и без сети
    (или с сетью оператора `sandbox.docker_network`, выпускающей только к `allowed_hosts`). Вне песочницы
    каждый такой вызов идёт на подтверждение инженеру, а при `--yolo` / `approvals.mode: off` блокируется.
    Команды без исполнения кода (`git`, `cp`, `curl`, …) проверяются по аргументам; что нельзя
    разобрать однозначно (`$VAR`, heredoc, glob в пути записи, git-алиасы), отклоняется. Итог: для
    инварианта «запись только в репозитории, сеть только к allowed_hosts» песочница обязательна;
    в C4 её стоит показать отдельным контейнером.
5. **Поставка плагина.** `gate_plugin` — pip-пакет с entry point `hermes_agent.plugins`, ставится в окружение
   Hermes; дистрибуция профиля его не копирует (Hermes не устанавливает Python-зависимости при
   `hermes profile install`), а закрепляет версию в `distribution.yaml` и включает в `plugins.enabled`.
6. **Метка `phase`.** Hermes не знает фазу протокола; плагин берёт её из последнего `skill_view` навыка
   `phase-NN-*`. Метки `role`/`team` — из настроек профиля, а не из атрибутов личного ключа IdP (to-be).
7. **Окружение Hermes.** Версия требует Python 3.14; зависимость `browser-harness` конфликтует по `pillow`
   с ядром — ставим ядро из `uv.lock` без неё (браузерные инструменты агенту не нужны).
8. **Версия модели в метриках.** Метка `model` берётся из поля `model` ответа (ADR-007); на стенде vLLM
   отдаёт его через первый `--served-model-name`.
9. **Langfuse/NeMo Relay.** Не используются; `telemetry.shared_metrics.enabled: false` проверяется
   `tools/check_distribution.py`.
