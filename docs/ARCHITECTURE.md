# Архитектура Factorio AI Assistant

## 1. Общая схема системы

```mermaid
flowchart LR
    subgraph Factorio["Factorio 2.0 / Space Age (Solo or MP Host)"]
        MOD["Lua Mod (factorio_ai_assistant)\nChat hook + Map Scanner + Ghost/Entity Builder"]
        OUT["script-output/factorio_ai/\n(Delta snapshots + Chat events)"]
        RCON["RCON Server\n(--rcon-port)"]
    end

    subgraph DesktopApp["Native Desktop App (Tauri v2 Rust + React/TS)"]
        UI["Desktop UI\n(Settings, API Keys, VRAM Monitor, Map/Graph View, Chat)"]
        HW["Hardware / Process Guard\n(VRAM monitor, Factorio Launcher, File Watcher, RCON Client)"]
    end

    subgraph Backend["Python 3.14 Core Engine (Sidecar / Local IPC)"]
        WORLD["Factory World Model\n(Spatial Grid, Belts, Power Grid, Production Graph)"]
        MATH["Analyzers\n(Bottlenecks, Ratios, Power Deficit, Error Detector)"]
        AGENT["Proactive & Reactive Agent\n(Tool Calling + Blueprint/Build Planner)"]
        AI["AI Router\n(Ollama Local GPU | Claude | Gemini | ChatGPT)"]
    end

    MOD -->|"helpers.write_file"| OUT
    OUT -->|"File Watcher"| HW
    HW -->|"RCON commands"| RCON
    RCON -->|"remote.call"| MOD

    UI <-->|"Tauri IPC"| HW
    HW <-->|"WebSocket / HTTP"| WORLD
    WORLD --> MATH --> AGENT
    AGENT <--> AI
```

---

## 2. Компоненты системы

### 2.1. Lua-мод (`mod/factorio_ai_assistant/`)
Работает внутри Factorio (Singleplayer и Multiplayer на стороне хоста):
- **Чат-интерфейс без фейкового игрока:** перехватывает команды `/ai <вопрос/приказ>` и чат-сообщения через `on_console_chat`, выводит ответы ИИ в чат через `game.print` / `player.print` с префиксом `[AI]`.
- **Экспорт прототипов и карты:**
  - При старте / смене модов экспортирует реальные прототипы Factorio 2.0 (`recipes`, `entities`, `modules`, `beacons`, `items`, `allow_productivity`, `effect_receiver.base_effect`).
  - Периодически и по событиям (`on_built_entity`, `on_player_mined_entity`, `on_entity_settings_pasted`, тиковый скан) сбрасывает **дельта-снимки карты** в `script-output/factorio_ai/`:
    - координаты, `direction`, `recipe`, модули, `unit_number`;
    - конвейеры, подземные конвейеры, разделители, манипуляторы (pickup/drop позиции);
    - опоры ЛЭП и статистика электросетей (потребление vs генерация, перегрузки, обесточенные машины);
    - алерты (нет энергии, нет ресурсов, нет места на выходе, уничтожение).
- **Исполнитель построек (Builder):**
  - Принимает команды (через RCON `remote.call("factorio_ai", "execute", json)`):
    - постановка призраков (`ghost`), снос, поворот, смена рецепта, вставка blueprint-строки на карту.
- **Мультиплеер (Host-only):**
  - В сетевой игре мод активно пишет снапшоты и принимает RCON только на **хосте**. Все игроки видят ответы `[AI]` в общем чате (или локально), но GPU и API-ключи расходуются исключительно у хоста.

### 2.2. Нативное десктопное приложение (`app/` — Tauri v2: Rust + React/TS)
Почему **Tauri (Rust)**, а не Electron:
- Минимальное потребление RAM/VRAM (критично при 16 GB RAM и 8 GB VRAM, когда одновременно запущены Factorio и локальная LLM).
- Прямой системный доступ на уровне Rust:
  - **VRAM & GPU Guard:** опрос `nvidia-smi` / NVML в реальном времени. Если свободной VRAM мало (Factorio загрузил тяжёлую сцену), локальная модель автоматически выгружается или запрос маршрутизируется в облачный API / лёгкую модель.
  - **One-Click Factorio Launcher:** кнопка запуска Factorio с нужными флагами (`--rcon-port`, `--rcon-password`) для мгновенной двусторонней связи как в соло (локальный сервер + автоконнект), так и в мультиплеере.
  - **File Watcher & RCON Client:** сверхбыстрое чтение дельт из `script-output/factorio_ai/` и отправка команд в игру по RCON.
  - **Безопасное хранение API-ключей:** системный keyring / локальный зашифрованный конфиг.

### 2.3. Ядро анализа и ИИ (`backend/` — Python 3.14)
- **`backend/world/` — Цифровой двойник завода (World Model):**
  - Пространственный индекс (R-tree / Grid) всех сущностей по `unit_number` и координатам `(x, y)`.
  - Граф потоков: откуда и куда идут конвейеры/трубы, какие манипуляторы какой сундук/машину/ленту обслуживают.
  - Топология электросетей (отдельные сети, генераторы, аккумуляторы, потребители).
- **`backend/analysis/` — Детерминированный математический движок:**
  - Расчёт реального производства/потребления с учётом **Factorio 2.0 / Space Age** (маяки + diminishing returns `profile`, `base_effects`, `allow_productivity`, лимит скорости 20%).
  - Детектор ошибок и узких мест (неправильно повёрнутый манипулятор, затор на ленте, нехватка руды, дефицит электричества, обесточенные участки).
  - Важно: математику считает **точный код**, а не LLM «на глаз»! LLM получает уже готовые факты и цифры.
- **`backend/ai/` — Гибридный роутер ИИ:**
  - Единый интерфейс `AIProvider` с поддержкой Tool Calling:
    - **Local GPU:** Ollama (`http://127.0.0.1:11434`) с контролем VRAM (строго 1 модель в памяти).
    - **Cloud APIs:** Anthropic (Claude), Google (Gemini), OpenAI (ChatGPT).
  - Пользователь может выбирать профиль: *Только локально*, *Только облако*, *Гибрид* (быстрые проактивные проверки на локальной 3B–7B модели, сложное проектирование завода — через Claude/Gemini/GPT).
- **`backend/agent/` — Проактивный агент и планировщик построек:**
  - **Reactive:** отвечает на вопросы игрока из чата игры.
  - **Proactive:** с заданным кулдауном анализирует новые ошибки/предупреждения на карте и пишет короткие, полезные подсказки в игровой чат (без спама).
  - **Builder:** формирует валидный JSON-план построек или Blueprint-строку и отправляет в мод на выполнение.

---

## 3. Протокол моста (Фаза 1)

Направления: мод пишет в `script-output/factorio_ai/`, приложение читает (`backend/bridge/`). Обратный канал — RCON → `remote.call("factorio_ai", ...)`.

### 3.1. Файлы игры → приложение
Каждая строка — один JSON-объект, завершённый `\n` (JSON Lines, только дозапись).

| Файл | `kind` | Поля |
|---|---|---|
| `requests.jsonl` | `request` | `id` (int, растёт), `tick`, `player` (имя или `""` для консоли), `text` (≤ 2000 символов) |
| `snapshots.jsonl` | `snapshot_delta` | `tick`, `player`, `surface`, `center {x,y}`, `radius`, `upserts[]`, `removed[]` |

`upserts[]` — сущности: `key` (`u<unit_number>` или `имя@поверхность:x,y`), `unit`, `name`, `type`, `surface`, `x`, `y`, `direction`, `recipe`, `network` (id электросети), `status` (имя: `no_power`, `low_power`, `full_output`, … — число переводится в имя через `defines.entity_status`).
Манипуляторы: `pickup`/`drop` (`{x,y}`) и `pickup_target`/`drop_target` (unit_number того, что берут/куда кладут).
Конвейеры, подземные, разделители, загрузчики: `direction`, `belt_type` (`input`/`output` у подземных), `input_priority`/`output_priority` у разделителей.
`removed[]` — ключи **реально уничтоженных** сущностей. Сущность, просто вышедшая из радиуса скана, не попадает в `removed` (мод проверяет `game.get_entity_by_unit_number`), иначе приложение теряло бы знание о заводе при уходе игрока. Движущиеся сущности (персонажи, транспорт, роботы) не экспортируются.
`networks[]` — статистика электросетей за 5 с: `id`, `generation`, `consumption`, `satisfaction` (= min(1, generation/consumption), 1 без нагрузки). Единицы — как отдаёт `LuaFlowStatistics.get_flow_count`.
`alerts[]` — **полный** текущий список алертов игрока (до 100): `type`, `surface`, `x`, `y`, `entity`, `unit`, `tick`.
Строка снапшота пишется, если изменились сущности, или изменились сети/алерты; поля `networks`/`alerts` присутствуют всегда (пустой `[]` = «пусто сейчас»), у строк старого мода их нет (`None`) — тогда состояние в мире не трогается.

Для каждого игрока в снапшоте хранится своё состояние: дельта считается относительно его прошлого скана.

`prototypes.json` — один JSON-объект, перезаписывается целиком (`on_init`, `on_configuration_changed`, `/ai-export`, только хост):
`kind="prototypes"`, `version` (=1), `mod_version`, `game_version`, `mods{имя: версия}`, и словари по имени:
`recipes` (`category`, `energy`, `allow_productivity`, `maximum_productivity`, `ingredients[]`, `products[]`),
`entities` (`type`, `crafting_speed`, `collision_box{left_top,right_bottom}`, `module_slots`, `allowed_effects[]`, `crafting_categories[]`, `effect_receiver{base_effect, uses_*}`),
`modules` (`category`, `tier`, `effects{speed,consumption,productivity,pollution,quality}`),
`beacons` (`supply_area_distance`, `distribution_effectivity`, `module_slots`, `profile[]`, `allowed_effects[]`).
Пустые Lua-таблицы сериализуются как `[]`; загрузчик `backend/factorio_data/` читает их как `{}`/пустой список.

### 3.2. Приложение → игра (RCON)
Клиент: `backend/bridge/rcon.py` (Source RCON: `size|id|type|body|\0\0`, тип 3 — авторизация, 2 — команда, 0 — ответ; неверный пароль → ответ с `id = -1`). Игра запускается с `--rcon-port` и `--rcon-password`.
Вызовы идут как `/silent-command rcon.print(remote.call("factorio_ai", ...))`, чтобы результат вернулся клиенту:
- `remote.call("factorio_ai", "reply", "текст")` — текст в чат с префиксом `[AI]` (`RconClient.reply`).
- `remote.call("factorio_ai", "execute", '{"action":"say","text":"..."}')` → `"ok"`; `{"action":"ping"}` → `"pong"`; иначе `"error: ..."` (`RconClient.execute` / `ping`).
- `remote.call("factorio_ai", "version")` → версия мода.
- `/ai-export` — повторный экспорт прототипов (`RconClient.export_prototypes`).
Ограничения: тело запроса ≤ 4086 байт (длинные ответы ИИ режет вызывающий код); многопакетные ответы не склеиваются.

Данные прототипов в Python: `backend/factorio_data/` (`load_prototypes()` → `PrototypeData`).

### 3.3. Правила чтения (`backend/bridge/reader.py`)
- Смещение запоминается по каждому файлу; неполная последняя строка не читается до `\n`.
- Битый JSON и неизвестный/неполный `kind` пропускаются, счётчик `skipped`.
- Файл короче смещения → чтение с начала.

### 3.4. Цифровой двойник и анализ (Фаза 2, Python)
- `backend/world/` — `WorldModel`: накат `SnapshotDelta` (`apply`, `apply_all`), сущности по ключу и `unit_number`, сеточный индекс (ячейка 8×8 по поверхностям): `near(x, y, r)`, `in_box`, `at`; `network_summary()` (сущности/обесточенные/с низкой мощностью по сетям + статистика), `alert_summary()`, `summary()`. Алерты хранятся по игрокам и заменяются целиком.
- `backend/analysis/production.py` — `ProductionCalculator(PrototypeData)`: `machine(MachineSetup)` и `balance([...])`. Правила: эффекты = `effect_receiver.base_effect` + модули + маяки; маяк: `count × distribution_effectivity × profile[N] ×` эффекты модулей (N — общее число маяков в зоне, для N > длины `profile` берётся последний элемент); эффекты вне `allowed_effects` машины от маяков отбрасываются; множитель скорости ≥ 0.2; продуктивность ≥ 0, бонус модулей/маяков действует только при `allow_productivity`, потолок `maximum_productivity` (по умолчанию 3.0); продукты × (1 + продуктивность) × probability, ингредиенты — без бонуса. Допущение: `base_effect.productivity` применяется всегда. Не учитываются: качество, потребление энергии машин (его нет в экспорте).
- `backend/analysis/detector.py` — `ErrorDetector(world, data=None)`: `NO_POWER`, `LOW_POWER`, `POWER_DEFICIT`, `NO_RECIPE`, `RECIPE_MISMATCH`/`UNKNOWN_RECIPE` (только с `PrototypeData`), `OUTPUT_BLOCKED`, `ALERT`. Статистика сетей старше `stale_ticks` (3600) игнорируется.

### 3.5. Контроль VRAM и ИИ-роутер (Фаза 3, Python)
- `backend/hardware/vram.py` — `VramMonitor.query()` (nvidia-smi: `total_mb`, `used_mb`, `free_mb`; при отсутствии GPU/таймауте/мусоре возвращает `available=False`, не бросает) и `can_load_local_model(required_vram_mb, reserve_mb=1500, unknown_ok=False)`: `free ≥ required + reserve`; без данных о GPU — False (безопаснее облако, чем OOM).
- `backend/ai/` — нейтральные `Message`, `ToolDefinition`, `ToolCall`, `AIResponse`, `RoutingMode` (`local_only`/`cloud_only`/`hybrid`); `AIProvider` (синхронный `complete`, `is_loaded`, `unload`); провайдеры на httpx: `OllamaProvider` (`/api/chat`, tool calling, `keep_alive`, выгрузка `keep_alive=0`, `/api/ps`), `AnthropicProvider` (Messages API), `GeminiProvider` (`generateContent`, ключ в заголовке `x-goog-api-key`), `OpenAIProvider` (Chat Completions). Ошибки: `ProviderUnavailable` (сеть/таймаут/429/5xx — можно переключиться), `ProviderAuthError`, `ProviderResponseError`, `NoProviderAvailable`, `AllProvidersFailed`.
- `AIRouter`: `hybrid` — локальная модель, если она уже в памяти или свободно `required + reserve`; при нехватке VRAM или ошибке локальной модели — облако по порядку (при ошибке одного облака — следующее). Если модель загружена, а свободно < `critical_free_mb` (600), она выгружается и запрос идёт в облако. `local_only` при нехватке VRAM отвечает `NoProviderAvailable`, `cloud_only` не трогает локальную. `last_trace` — кто ответил, что пропущено и почему. `chat_with_tools()` — цикл модель → инструменты → модель (лимит шагов).
- `backend/ai/tools.py` — `ToolRegistry` (проверка аргументов по JSON Schema, ошибки инструмента возвращаются модели как `{"error": ...}`, обрезка больших результатов) и `build_world_tools(world, data)`: `get_world_summary`, `detect_errors`, `find_entities_near`, `calculate_production` (последний — только при наличии `PrototypeData`). Ключи API не хранятся в репозитории: `providers_from_env()` читает `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`/`GOOGLE_API_KEY`, `OPENAI_API_KEY`, `OLLAMA_MODEL`.

### 3.5a. Построечные действия и агент (Фаза 4)
Действия `execute` (JSON; только хост; ответ — JSON `{"ok":bool,...}`): `place_ghost {name,x,y,direction?,recipe?}` (призрак, при отказе рецепта — повтор без него, `recipe_applied=false`); `set_recipe {unit,recipe}` (по `unit_number`, только сущности силы `player`); `deconstruct {unit | area{left_top,right_bottom}}` (пометка, ≤100 тайлов по стороне); `place_blueprint {blueprint,x,y,direction?}` — строка `'0'+base64(zlib(json))` ≤ 300000 символов; не влезающая в RCON-пакет (4086 байт) уходит кусками `{session,part,parts,chunk}` (сессии в `storage`, живут 36000 тиков), сборка → временный инвентарь → `build_blueprint` → `inventory.destroy()`. Направления — только имена.
Python: `backend/agent/builder.py` (`BuildPlan`, `Builder`, кодек blueprint, инструменты ИИ `place_ghost`/`set_recipe` с `BuildGuard` — 20 действий на запрос; при недоступном RCON возвращается blueprint-строка недоставленных призраков), `proactive.py` (`ProactiveMonitor`: кулдаун по `(code, объект)` в тиках, сброс после `clear_ticks` отсутствия, группировка > 3 одинаковых, не более 3 сообщений за опрос, пауза между опросами), `service.py` (`AssistantService.step()/serve()`: `JournalReader` → `WorldModel` → `/ai` через `AIRouter.chat_with_tools` → `split_reply` (≤220 символов, до 6 частей с нумерацией) → `RconClient.reply`; сбой RCON — ответы ждут в очереди; запросы из журнала до старта не отвечаются, если не `answer_backlog`). Lua-мок для тестов — `tests/lua/mock_factorio.lua` (`lupa`, `requirements-dev.txt`). Поведение API Factorio в этих действиях в живой игре не проверялось.
### 3.6. Мультиплеер
Запись в файлы и сканирование выполняются только на хосте (`is_host()` в `control.lua`: игрок с индексом 1). Проверка в живой MP — в `docs/PROGRESS.md`.
