# Текущий прогресс (PROGRESS)

> **Правило для Claude Code:** Обновляй этот файл после каждой завершённой задачи перед коммитом.

**Текущая фаза:** Фаза 1 — Factorio 2.0 Mod & Мост (Bridge): код двустороннего моста и экспорта прототипов готов, ждёт живой проверки в игре.  
**Последнее обновление:** 2026-12-02  
**Статус тестов:** `pytest` — 42 passed, 0 failed (`test_bridge`, `test_mod`, `test_rcon`, `test_factorio_data`).  
**Проверка Lua:** `control.lua` v0.2.0 компилируется; чат-перехват, `/ai`, `remote.execute` и экспорт прототипов (`on_init`, `/ai-export`) проверены мок-окружением Factorio API (вне репозитория). В живой Factorio 2.0 мод **не запускался** (игры нет на машине); RCON-клиент проверен только на моке сокета, с настоящим сервером Factorio не соединялся.

## Выполнено
- [x] Каталог проекта, Git (`main`), `.gitignore`, базовая документация, `origin`
- [x] `requirements.txt` (pytest, pydantic, fastapi, uvicorn, watchdog) в `.venv` (Python 3.14.8)
- [x] Мод `mod/factorio_ai_assistant/` v0.2.0: `/ai`, `@ai` в чате, дельта-снапшоты, `remote.add_interface("factorio_ai")` (`reply`, `execute`, `version`), запись только на хосте
- [x] Python-мост `backend/bridge/`: `JournalReader` (журналы JSON Lines)
- [x] Экспорт прототипов Factorio 2.0 в `script-output/factorio_ai/prototypes.json`: `on_init`, `on_configuration_changed`, команда `/ai-export` (только хост)
  - recipes: `category`, `energy`, `allow_productivity`, `maximum_productivity`, ингредиенты/продукты
  - entities (с `crafting_speed` или `effect_receiver`): `crafting_speed`, `collision_box`, `effect_receiver.base_effect`, слоты, `allowed_effects`, `crafting_categories`
  - modules: `category`, `tier`, `effects`; beacons: `supply_area_distance`, `distribution_effectivity`, `profile`, слоты
- [x] RCON-клиент `backend/bridge/rcon.py` (Source RCON): `RconClient` — `reply()`, `execute()`, `ping()`, `export_prototypes()`, `remote_call()`; экранирование строк Lua; ошибки `RconError` / `RconAuthError`
- [x] `backend/factorio_data/` (`models.py`, `loader.py`): Pydantic-модели и `load_prototypes()`; пустые Lua-таблицы (`[]`) принимаются как `{}`; `PrototypesError` с понятным текстом
- [x] Тесты: `tests/test_rcon.py` (мок сокета-сервера), `tests/test_factorio_data.py` + фикстура `tests/fixtures/prototypes_factorio_2_0.json`

## Частично / не сделано (Фаза 1)
- [ ] Живая проверка в Factorio 2.0: установка мода, `/ai`, `@ai`, `/ai-export`, файлы в `script-output/factorio_ai/`, RCON (`--rcon-port`, `--rcon-password`)
- [ ] **Имена полей прототипов в Lua 2.0 написаны по документации, но не сверены с живой игрой** (`get_crafting_speed`/`crafting_speed`, `module_effects`, `effect_receiver`, `profile`, `helpers.game_version`). Часть читается через `safe()` и при расхождении даст `null`, а не ошибку — после первого дампа сверить файл с реальными данными
- [ ] Фикстура `prototypes_factorio_2_0.json` — синтетическая (структура мода + правдоподобные числа), не настоящий дамп; заменить реальным после первой живой выгрузки
- [ ] RCON: ответы длиннее одного пакета не склеиваются (для `reply`/`execute` короткие ответы достаточно); лимит тела запроса 4086 байт — длинные ответы ИИ нужно резать на части в вызывающем коде
- [ ] Алерты, конвейеры/подземные конвейеры, опоры ЛЭП в снапшоте
- [ ] Тест Multiplayer: что `is_host()` (игрок 1) совпадает с реальным хостом; что `helpers.write_file` в MP не пишет на клиентах
- [ ] Производительность скана на больших базах; ротация журналов

## Следующий шаг
1. Живая проверка Фазы 1 в одиночной игре, затем реальный дамп прототипов вместо синтетической фикстуры.
2. Фаза 2: модель мира поверх `backend/bridge/` и `backend/factorio_data/`.

## Решения и ограничения
- Протокол моста — `docs/ARCHITECTURE.md`, раздел «Протокол моста».
- `pytest.ini` задаёт `pythonpath = .`.
- Команды RCON идут как `/silent-command rcon.print(remote.call("factorio_ai", ...))`, чтобы результат вызова вернулся клиенту.
