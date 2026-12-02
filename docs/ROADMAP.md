# Дорожная карта (Roadmap)

## Фаза 0: Среда разработки и фундамент (Текущая)
- [x] Создание структуры проекта в `C:\Users\I_Saver1x_I\SPECIAL_PROJECTS\Factorio_AI_Assistant`
- [x] Инициализация Git-репозитория и `.gitignore`
- [x] Написание `CLAUDE.md`, `ARCHITECTURE.md`, `ROADMAP.md`, `SETUP.md`
- [x] Настройка Python `.venv` и базовых зависимостей (`pytest`, `pydantic`, `fastapi`, `uvicorn`, `watchdog`)
- [x] Подключение удалённого репозитория GitHub (`origin`) и первый push (Задача №1)

## Фаза 1: Factorio 2.0 Mod & Мост (Bridge)
- [x] Каркас мода `mod/factorio_ai_assistant` (`info.json`, `control.lua`) под Factorio 2.0 / Space Age
- [x] Перехват команды `/ai` в чате игры + вывод ответов без создания фейкового игрока (код готов; живой тест — см. PROGRESS)
- [x] Экспорт прототипов Factorio 2.0 (`recipes`, `entities`, `modules`, `beacons`, `allow_productivity`, `base_effects`) — код и загрузчик `backend/factorio_data/` готовы; имена полей сверить с живым дампом
- [~] Инкрементальный экспорт карты (здания, конвейеры, манипуляторы, электросети, алерты) в `script-output/factorio_ai/` — сущности, рецепты, статус, сети, манипуляторы готовы; алерты и конвейеры — нет
- [x] RCON-мост для входящих команд (ответы в чат + `remote.call`): Python-клиент `backend/bridge/rcon.py` + `reply`/`execute` в моде (на живом сервере не проверен); действия на карте (призраки, снос) — Фаза 4
- [ ] Тест режима Multiplayer (проверка работы только на хосте) — код готов, в игре не проверен
- [x] Python-мост `backend/bridge/` (чтение JSON-событий из `script-output/factorio_ai/`) и `tests/test_bridge.py`

## Фаза 2: Цифровой двойник завода (World Model) и математика
- [x] Загрузчик и валидатор датасета прототипов Factorio 2.0 (`backend/factorio_data/`)
- [x] Пространственная модель карты (индекс сущностей по координатам и `unit_number`) — `backend/world/`
- [~] Граф логистики (связи: конвейер → манипулятор → ассемблер → манипулятор → конвейер) — данные есть (`direction`, `pickup/drop`, `pickup_target/drop_target`, `belt_type`), сам граф и трассировка лент не построены
- [~] Граф электросетей (подсети, генерация, пиковая нагрузка, просадки) — статистика по сетям и сводка (`network_summary`, `POWER_DEFICIT`) есть; топология опор ЛЭП и пиковая нагрузка — нет
- [~] Детерминированный калькулятор баланса, узких мест и ошибок (включая маяки и Space Age эффекты) — `ProductionCalculator` (скорость, модули, маяки с `profile`/`distribution_effectivity`, `base_effect`, `allow_productivity`) и `ErrorDetector` готовы; нет потребления энергии машин, качества, узких мест по лентам

## Фаза 3: Гибридный ИИ-роутер (Local GPU + Cloud APIs)
- [x] Единый интерфейс `AIProvider` с поддержкой Tool Calling (`backend/ai/`, `AIRouter`: local_only / cloud_only / hybrid)
- [x] Провайдер **Ollama (Local GPU)** с мониторингом 8 GB VRAM (`nvidia-smi`; NVML не используется) — проверен на моке HTTP; `nvidia-smi` проверен на реальной RTX 4060; живой Ollama не запускался
- [x] Провайдеры **Anthropic (Claude)**, **Google (Gemini)**, **OpenAI (ChatGPT)** — формат запросов/ответов проверен на `httpx.MockTransport`, к живым API не обращались
- [x] Инструменты (Tools) для ИИ: `get_world_summary`, `detect_errors`, `find_entities_near`, `calculate_production`; не сделаны инструменты электрики по топологии и логистики (нет самих графов)

## Фаза 4: Проактивный ассистент и Автопостройщик (Builder)
- [x] Проактивный цикл мониторинга (обнаружение ошибок без спама, с кулдаунами): `backend/agent/proactive.py`, на моках
- [x] Генератор планов построек и Blueprint-строк: `backend/agent/builder.py`, на моках
- [x] Исполнение построек в игре (призраки / смена рецептов / пометка на снос / blueprint) через Lua-мод v0.4.0 и `AssistantService` — проверено только на Lua-моке, в живой игре нет

## Фаза 5: Нативное Desktop-приложение (Tauri v2 + Rust + React/TS)
- [ ] Инициализация Tauri-оболочки (Rust backend + React/TS UI)
- [ ] Монитор железа (VRAM, RAM, статус Ollama и Factorio)
- [ ] Настройки API-ключей и выбор локальных/облачных моделей
- [ ] 1-Click Launcher для запуска Factorio с RCON-мостом
- [ ] Визуализация состояния завода, лог чата с ИИ и отладочная панель
