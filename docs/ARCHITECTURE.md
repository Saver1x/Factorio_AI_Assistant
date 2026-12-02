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

`upserts[]` — сущности: `key` (`u<unit_number>` или `имя@поверхность:x,y`), `unit`, `name`, `type`, `surface`, `x`, `y`, `direction`, `recipe`, `network` (id электросети), `status`, и для манипуляторов `pickup`/`drop` (`{x,y}`).
`removed[]` — ключи сущностей, которые были в прошлом скане этого игрока и пропали.

Для каждого игрока в снапшоте хранится своё состояние: дельта считается относительно его прошлого скана.

### 3.2. Приложение → игра (RCON)
- `remote.call("factorio_ai", "reply", "текст")` — текст в чат с префиксом `[AI]`.
- `remote.call("factorio_ai", "execute", '{"action":"say","text":"..."}')` → `"ok"`; `{"action":"ping"}` → `"pong"`; иначе `"error: ..."`.
- `remote.call("factorio_ai", "version")` → версия мода.

### 3.3. Правила чтения (`backend/bridge/reader.py`)
- Смещение запоминается по каждому файлу; неполная последняя строка не читается до `\n`.
- Битый JSON и неизвестный/неполный `kind` пропускаются, счётчик `skipped`.
- Файл короче смещения → чтение с начала.

### 3.4. Мультиплеер
Запись в файлы и сканирование выполняются только на хосте (`is_host()` в `control.lua`: игрок с индексом 1). Проверка в живой MP — в `docs/PROGRESS.md`.
