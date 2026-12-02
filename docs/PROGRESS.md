# Текущий прогресс (PROGRESS)

> **Правило для Claude Code:** Обновляй этот файл после каждой завершённой задачи перед коммитом.

**Текущая фаза:** Фаза 2 — World Model и детерминированный анализ: ядро готово (на синтетических данных). Фаза 1 написана, но ждёт живой проверки в Factorio 2.0.  
**Последнее обновление:** 2026-12-02  
**Статус тестов:** `pytest` — 102 passed, 0 failed (`test_bridge`, `test_mod`, `test_rcon`, `test_factorio_data`, `test_world`, `test_analysis`).  
**Проверка Lua:** `control.lua` v0.3.0 компилируется; чат, `/ai`, `remote.execute`, экспорт прототипов и новый скан (сущности, конвейеры, цели манипуляторов, сети, алерты, `removed`) проверены мок-окружением Factorio API (вне репозитория). В живой Factorio 2.0 мод **не запускался** (игры нет на машине); RCON-клиент — только на моке сокета.

## Выполнено
- [x] Каталог, Git, `.gitignore`, документация, `origin`, `.venv` + `requirements.txt`
- [x] Мод: `/ai`, `@ai`, `remote.add_interface("factorio_ai")`, запись только на хосте, экспорт прототипов (`/ai-export`, `on_init`, `on_configuration_changed`)
- [x] Python-мост: `JournalReader`, RCON-клиент `rcon.py`, `backend/factorio_data/`
- [x] **Задача №3, мод v0.3.0** — расширенный снапшот:
  - манипуляторы: `pickup`/`drop` + `pickup_target`/`drop_target` (unit_number); конвейеры/подземные/разделители: `direction`, `belt_type`, приоритеты;
  - `networks[]` (generation, consumption, satisfaction) и `alerts[]` (полный список игрока) в каждой строке снапшота; строка пишется и при изменении только сетей/алертов;
  - `removed` теперь только для реально уничтоженных (`game.get_entity_by_unit_number`); вышедшие из радиуса не удаляются из мира; движущиеся сущности не экспортируются;
  - `status` приводится к имени через `defines.entity_status`
- [x] `backend/world/` (`models.py`, `world_model.py`): `WorldModel` — накат дельт, сущности по ключу и `unit_number`, сеточный индекс (`near`, `in_box`, `at`), `network_summary`, `alert_summary`, `summary`
- [x] `backend/analysis/production.py`: `ProductionCalculator` (скорость, модули, маяки `profile` × `distribution_effectivity`, `base_effect`, `allow_productivity`, `maximum_productivity`, `allowed_effects`), `balance()` с дефицитами/избытками
- [x] `backend/analysis/detector.py`: `ErrorDetector` — `NO_POWER`, `LOW_POWER`, `POWER_DEFICIT`, `NO_RECIPE`, `RECIPE_MISMATCH`, `UNKNOWN_RECIPE`, `OUTPUT_BLOCKED`, `ALERT`
- [x] Тесты `tests/test_world.py` (индекс сверен с полным перебором), `tests/test_analysis.py` (ожидания посчитаны вручную)

## Частично / не сделано
- [ ] **Живая проверка в Factorio 2.0** (всё, что связано с модом и RCON). Особенно неподтверждённые имена API: `electric_network_statistics`/`get_flow_count` (единицы и смысл `generation`/`consumption`), `player.get_alerts` (структура ответа, `target`), `splitter_input_priority`, `belt_to_ground_type`, `pickup_target`/`drop_target`, `game.get_entity_by_unit_number`; названия статусов и типов алертов в `ErrorDetector` взяты из документации
- [ ] Фикстура прототипов синтетическая — заменить реальным дампом
- [ ] **Допущения расчёта**, которые надо сверить с игрой: `base_effect.productivity` применяется независимо от `allow_productivity`; для N маяков больше длины `profile` берётся последний элемент; профиль считается по общему числу маяков в зоне; потолок продуктивности по умолчанию 3.0
- [ ] В расчёте нет потребления энергии машин (его нет в экспорте), качества, жидкостей/топлива
- [ ] Граф логистики (трассировка лент до цели манипулятора), топология опор ЛЭП, узкие места по лентам, заторы
- [ ] Детектор не знает про «не туда повёрнутый манипулятор» и нехватку руды
- [ ] `NO_RECIPE` проверяет только `assembling-machine`; `LOW_POWER`/`POWER_DEFICIT` зависят от точности `satisfaction` из мода
- [ ] Тест Multiplayer (`is_host()` = игрок 1), производительность скана на больших базах, ротация журналов, склейка многопакетных RCON-ответов

## Следующий шаг
1. Живой прогон в одиночной игре: реальный дамп прототипов, проверка статистики сетей и алертов, сверка допущений расчёта.
2. Фаза 3: роутер ИИ — детерминированные результаты (`Finding`, `MachineResult`) отдаются модели как факты.
3. Граф логистики и топология ЛЭП поверх `WorldModel`.

## Решения и ограничения
- Протокол моста и описание Python-модулей — `docs/ARCHITECTURE.md`, раздел 3.
- `pytest.ini` задаёт `pythonpath = .`.
