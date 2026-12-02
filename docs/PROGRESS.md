# Текущий прогресс (PROGRESS)

> **Правило для Claude Code:** Обновляй этот файл после каждой завершённой задачи перед коммитом.

**Текущая фаза:** Фаза 4 — автопостройщик, проактивный мониторинг и `AssistantService` написаны и проверены на моках. Фазы 1–4 ждут живой проверки в Factorio 2.0.  
**Последнее обновление:** 2026-12-02  
**Статус тестов:** `pytest` — 316 passed, 0 failed (добавлены `test_mod_lua`, `test_builder`, `test_agent`; Lua-тесты требуют `lupa` из `requirements-dev.txt`, иначе пропускаются).  
**Что проверено вживую:** `VramMonitor` на реальном `nvidia-smi` (RTX 4060: 8188 МБ всего, ~5900 свободно). **Не проверялось вживую:** мод в Factorio, RCON, Ollama, Anthropic/Gemini/OpenAI (ключей и запущенного Ollama нет) — всё это покрыто только моками.

## Выполнено
- [x] Каталог, Git, `.gitignore`, документация, `origin`, `.venv` + `requirements.txt` (теперь и `httpx`)
- [x] Фаза 1: мод v0.3.0 (`/ai`, `@ai`, remote-интерфейс, экспорт прототипов, снапшоты), `JournalReader`, RCON-клиент, `backend/factorio_data/`
- [x] Фаза 2: `WorldModel`, `ProductionCalculator`, `ErrorDetector`
- [x] **Задача №4 — Фаза 3:**
  - `backend/hardware/vram.py`: `VramMonitor.query()` и `can_load_local_model(required_vram_mb, reserve_mb=1500)`; без GPU/`nvidia-smi` — `available=False`, локальная модель не грузится
  - `backend/ai/models.py`, `base.py`: `Message`, `ToolDefinition`, `ToolCall`, `AIResponse`, `RoutingMode`, `AIProvider`, иерархия ошибок
  - `backend/ai/providers.py`: `OllamaProvider` (tool calling, `keep_alive`, `unload()` через `keep_alive=0`, `is_loaded()` по `/api/ps`), `AnthropicProvider`, `GeminiProvider`, `OpenAIProvider`; ключ не попадает в `repr`, URL и сообщения об ошибках; `providers_from_env()`
  - `backend/ai/router.py`: `AIRouter` (local_only / cloud_only / hybrid), решение по VRAM, автовыгрузка при критичной VRAM, failover локальная → облако и между облаками, `last_trace`, `chat_with_tools()`
  - `backend/ai/tools.py`: `ToolRegistry` (валидация аргументов, ошибки как JSON для модели, обрезка результатов) и инструменты `get_world_summary`, `detect_errors`, `find_entities_near`, `calculate_production`
  - Тесты: `test_vram.py` (мок `nvidia-smi`, граничные значения резерва), `test_ai_router.py` (`httpx.MockTransport` для всех четырёх провайдеров + роутер), `test_ai_tools.py`

- [x] **Задача №5 — Фаза 4:** мод v0.4.0 (`place_ghost`, `set_recipe`, `deconstruct`, `place_blueprint` с загрузкой кусками), `backend/agent/{builder,proactive,service}.py`, `WorldModel.players`. Безопасность: только призраки/пометки, сила `player`, только хост, лимит 20 действий на запрос, `deconstruct` и `place_blueprint` не отданы ИИ.
  - **Не подтверждено в живой игре** (проверено только на Lua-моке): `can_place_entity` с `build_check_type.ghost_place`, параметр `recipe` у `entity-ghost`, `set_recipe` с возвратом предметов, `deconstruct_area`/`order_deconstruction`, `import_stack`/`build_blueprint`, формат версии в blueprint-строке, определение хоста в MP по индексу игрока 1.

## Частично / не сделано
- [ ] **Живые проверки**: Factorio 2.0 (мод, RCON), Ollama (`/api/chat`, `/api/ps`, выгрузка), три облачных API. Форматы запросов/ответов написаны по документации и проверены только на моках; имена моделей по умолчанию (`claude-sonnet-5-5`, `gemini-2.5-flash`, `gpt-4o-mini`) не сверялись с живыми API — задаются аргументом или переменными окружения
- [ ] `required_vram_mb` локальной модели задаётся вручную (`OllamaProvider(required_vram_mb=...)`, `OLLAMA_VRAM_MB` или `AIRouter(local_vram_mb=...)`); автоматического определения размера модели нет. Без значения проверяется только резерв
- [ ] NVML не используется (только `nvidia-smi`); при нескольких GPU берётся индекс 0
- [ ] Провайдеры без стриминга и без повторных попыток (failover делает роутер); нет учёта стоимости/лимитов токенов
- [ ] Хранение API-ключей (keyring / зашифрованный конфиг) — только чтение из окружения; профиль роутинга пока не хранится в настройках
- [ ] Нет серверного API (FastAPI) и точки входа, которая собирает `AssistantService` из окружения (RCON-пароль, провайдеры) и запускает `serve()`
- [ ] Из Фаз 1–2 остаётся всё, что записано ранее: живая проверка мода, допущения расчёта (`base_effect`, `profile`), граф логистики и ЛЭП, тест мультиплеера, ротация журналов

## Следующий шаг
1. Живой прогон: Ollama + одна облачная модель, проверка VRAM-решений при запущенной Factorio.
2. Точка входа приложения для `AssistantService.serve()` и живая проверка построек в Factorio (Фаза 4 → 5).
3. Живая проверка мода и RCON в Factorio 2.0, замена синтетической фикстуры реальным дампом прототипов.

## Решения и ограничения
- Провайдеры синхронные (httpx.Client): вызываются из потока, тесты без `pytest-asyncio`.
- Протокол моста и Python-модули — `docs/ARCHITECTURE.md`, раздел 3.
- `pytest.ini` задаёт `pythonpath = .`.
