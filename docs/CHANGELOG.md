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

### Notes
- Мод проверен без игры: компиляция `control.lua` и мок-харнесс Factorio API (вне репозитория). Живой запуск в Factorio 2.0 ещё не выполнен.
