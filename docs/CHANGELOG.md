# Changelog

Все заметные изменения в проекте документируются здесь.  
**Claude Code обязан** добавлять запись в секцию `[Unreleased]` после каждой выполненной задачи.

## [Unreleased]
### Added
- Инициализирован проект `Factorio_AI_Assistant` с нуля.
- Создана архитектурная документация (`CLAUDE.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`, `docs/PROGRESS.md`, `docs/SETUP.md`).
- Создан базовый скелет директорий (`app/`, `backend/`, `mod/`, `tests/`, `scripts/`).
- `requirements.txt`: pytest, pydantic, fastapi, uvicorn, watchdog; установлены в `.venv`.
- Каркас Lua-мода `mod/factorio_ai_assistant/` (Factorio 2.0): `info.json`, `control.lua` v0.1.0.
  - команда `/ai <текст>` и перехват чата `@ai <текст>` без фейкового игрока;
  - дельта-снапшоты вокруг игрока (сущности, рецепты, статус, электросеть, манипуляторы) каждые 300 тиков;
  - запись в `script-output/factorio_ai/requests.jsonl` и `snapshots.jsonl` через `helpers.write_file`;
  - `remote.add_interface("factorio_ai")`: `reply`, `execute` (`say`, `ping`), `version` для RCON;
  - мультиплеер: запись и сканирование только на хосте.
- Python-мост `backend/bridge/`: `events.py` (модели событий), `reader.py` (`JournalReader` — инкрементальное чтение, неполная строка ждёт `\n`, битые строки пропускаются и считаются, перезапуск при усечении файла, `default_script_output()`).
- Тесты: `tests/test_bridge.py` (мост), `tests/test_mod.py` (контракт мода: `info.json`, обязательные хуки, запрет `io.open`/сокетов); `pytest.ini`.

- Мод v0.2.0: экспорт прототипов Factorio 2.0 в `script-output/factorio_ai/prototypes.json` (recipes с `allow_productivity`; entities с `crafting_speed`, `collision_box`, `effect_receiver.base_effect`; modules; beacons с `supply_area_distance`, `distribution_effectivity`, `profile`) по `on_init`, `on_configuration_changed` и команде `/ai-export`; только на хосте.
- `backend/bridge/rcon.py`: RCON-клиент (Source RCON) — `RconClient.reply/execute/ping/export_prototypes/remote_call`, `RconError`, `RconAuthError`, экранирование строк Lua.
- `backend/factorio_data/` (`models.py`, `loader.py`): Pydantic-модели `PrototypeData` и `load_prototypes()`; пустые Lua-таблицы (`[]`) читаются как `{}`; `PrototypesError`.
- Тесты `tests/test_rcon.py` (мок сокета-сервера), `tests/test_factorio_data.py`, фикстура `tests/fixtures/prototypes_factorio_2_0.json` (синтетическая).

- Мод v0.3.0 (Фаза 2): в снапшот добавлены цели манипуляторов (`pickup_target`/`drop_target`), данные конвейеров, подземных и разделителей (`belt_type`, приоритеты), статистика электросетей (`networks[]`: generation, consumption, satisfaction) и алерты игрока (`alerts[]`).
- `backend/world/`: `WorldModel` — цифровой двойник завода (накат дельт, поиск по ключу/`unit_number`, сеточный индекс `near`/`in_box`/`at`, сводки по сетям и алертам).
- `backend/analysis/production.py`: детерминированный `ProductionCalculator` (скорость, модули, маяки с `profile`/`distribution_effectivity`, `effect_receiver.base_effect`, `allow_productivity`, баланс предметов).
- `backend/analysis/detector.py`: `ErrorDetector` (`NO_POWER`, `LOW_POWER`, `POWER_DEFICIT`, `NO_RECIPE`, `RECIPE_MISMATCH`, `UNKNOWN_RECIPE`, `OUTPUT_BLOCKED`, `ALERT`).
- Модели `NetworkState`, `AlertState` в `backend/bridge/events.py`; тесты `tests/test_world.py`, `tests/test_analysis.py`.

- `httpx` в `requirements.txt`.
- `backend/hardware/vram.py`: `VramMonitor` (nvidia-smi → `VramInfo`, безопасный fallback) и `can_load_local_model(required_vram_mb, reserve_mb=1500)`.
- `backend/ai/` (Фаза 3): модели диалога, `AIProvider`, провайдеры `OllamaProvider` / `AnthropicProvider` / `GeminiProvider` / `OpenAIProvider` на httpx, `AIRouter` (режимы local_only / cloud_only / hybrid, учёт VRAM, автовыгрузка локальной модели при критичной VRAM, переключение на облако при ошибке, `chat_with_tools`), `ToolRegistry` и `build_world_tools` (`get_world_summary`, `detect_errors`, `find_entities_near`, `calculate_production`), `providers_from_env`.
- Тесты `tests/test_vram.py`, `tests/test_ai_router.py` (`httpx.MockTransport`), `tests/test_ai_tools.py`.

### Changed
- `removed[]` в `snapshot_delta` теперь содержит только реально уничтоженные сущности; сущности, вышедшие из радиуса скана, не удаляются (иначе мир «забывал» завод при уходе игрока).
- Движущиеся сущности (персонажи, транспорт, роботы) больше не попадают в снапшоты.
- `status` сущности экспортируется именем (`no_power`, …) независимо от того, число это или строка.

### Notes
- Мод проверен без игры: компиляция `control.lua` и мок-харнесс Factorio API (вне репозитория). Живой запуск в Factorio 2.0 ещё не выполнен; RCON-клиент проверен только на моке сокета.
- Фаза 4 (задача №5): автопостройщик, проактивный мониторинг, `AssistantService`.
  - Мод v0.4.0: действия `remote.call("factorio_ai","execute",json)` — `place_ghost`, `set_recipe` (по `unit_number`), `deconstruct` (сущность/область, `order_deconstruction`), `place_blueprint` (через временный инвентарь и `build_blueprint`, без фейкового игрока; blueprint грузится кусками `session/part/parts`). Только хост, только сила `player`, JSON-ответы; прежние `ping`/`say` не изменены.
  - `backend/agent/builder.py`: Pydantic-план `BuildPlan`, кодировщик blueprint-строк (`'0' + base64(zlib(json))`), `Builder` (отправка через `RconClient.execute`, при недоступном RCON — blueprint-строка для ручного импорта), инструменты `place_ghost`/`set_recipe` в `ToolRegistry` с лимитом действий на запрос. `deconstruct` и `place_blueprint` ИИ не доступны.
  - `backend/agent/proactive.py`: `ProactiveMonitor` — кулдауны по `(code, объект/сеть)` в игровых тиках, группировка, пауза между сообщениями.
  - `backend/agent/service.py`: `AssistantService` — журналы → `WorldModel` → `/ai` через `AIRouter.chat_with_tools` → ответ кусками под лимит чата → проактивные подсказки; очередь ответов при сбое RCON; старые запросы при старте не отвечаются.
  - `WorldModel.players` (позиция игрока), `RconClient.remote_call_command/command_fits`.
  - Тесты: `test_builder.py`, `test_agent.py`, `test_mod_lua.py` (Lua-мок на `lupa`, `requirements-dev.txt`).
