# Текущий прогресс (PROGRESS)

> **Правило для Claude Code:** Обновляй этот файл после каждой завершённой задачи перед коммитом.

**Текущая фаза:** Фаза 1 — Factorio 2.0 Mod & Мост (Bridge), старт. Фаза 0 завершена.  
**Последнее обновление:** 2026-12-02  
**Статус тестов:** `pytest` — 14 passed, 0 failed (`tests/test_bridge.py`, `tests/test_mod.py`).  
**Проверка Lua:** `control.lua` компилируется (Lua-рантайм, без игры); поведение чат-перехвата, команды `/ai` и `remote.execute` проверено мок-окружением Factorio API. В живой Factorio 2.0 мод **не запускался** (игры нет на машине).

## Выполнено
- [x] Создана директория проекта `C:\Users\I_Saver1x_I\SPECIAL_PROJECTS\Factorio_AI_Assistant`
- [x] Инициализирован Git (`main`) и создан `.gitignore`
- [x] Создана базовая документация: `CLAUDE.md`, `README.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`, `docs/SETUP.md`, `docs/CHANGELOG.md`
- [x] `requirements.txt` (pytest, pydantic, fastapi, uvicorn, watchdog) установлен в существующий `.venv` (Python 3.14.8)
- [x] Подключён `origin` (`https://github.com/Saver1x/Factorio_AI_Assistant.git`)
- [x] Каркас мода `mod/factorio_ai_assistant/`: `info.json` (`factorio_version: "2.0"`), `control.lua` v0.1.0
- [x] Команда `/ai <текст>` и перехват чата `@ai <текст>` через `on_console_chat` (без фейкового игрока); пустой запрос — подсказка
- [x] Исходящий канал: запросы в `script-output/factorio_ai/requests.jsonl`, дельта-снапшоты вокруг игрока в `snapshots.jsonl` (каждые 300 тиков, радиус 64; сущности, рецепт, статус, электросеть, точки манипулятора)
- [x] Входящий канал: `remote.add_interface("factorio_ai")` с `reply`, `execute` (`say`, `ping`), `version`
- [x] Мультиплеер: запись и сканирование только на хосте (`is_host()` — игрок с индексом 1)
- [x] Python-мост `backend/bridge/`: инкрементальное чтение журналов, pydantic-модели событий, пропуск битых строк, перезапуск при усечении файла

## Частично / не сделано (Фаза 1)
- [ ] Экспорт прототипов Factorio 2.0 (`recipes`, `entities`, `modules`, `beacons`, `allow_productivity`, `base_effects`) — не начат
- [ ] Экспорт алертов и конвейеров/подземных конвейеров, опор ЛЭП — в снапшоте пока только сущности, рецепты, статус, сети и манипуляторы
- [ ] Проверка в живой игре: установка мода, `/ai` в чате, снапшот в `script-output`, `remote.call` по RCON
- [ ] Тест Multiplayer: что `is_host()` (игрок 1) совпадает с реальным хостом; что `helpers.write_file` в MP не пишет на клиентах
- [ ] Производительность скана: на больших базах сериализация всех сущностей радиуса каждые 5 с — измерить и, при необходимости, сократить

## Следующий шаг
1. Живая проверка мода в Factorio 2.0 (одиночная игра): `/ai`, `@ai`, файлы в `script-output/factorio_ai/`, `remote.call` через RCON.
2. Экспорт прототипов (отдельный скрипт/дамп, не эвристики — CLAUDE.md, раздел 4).
3. Фаза 2: модель мира поверх `backend/bridge/` (события → пространственный индекс).

## Решения и ограничения
- Протокол моста описан в `docs/ARCHITECTURE.md`, раздел «Протокол моста».
- Журналы растут (append-only); ротация и очистка при новой игре пока не сделаны.
- `pytest.ini` задаёт `pythonpath = .`, поэтому `backend` импортируется из тестов без установки пакета.
