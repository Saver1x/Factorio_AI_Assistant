-- Factorio AI Assistant (Фаза 1): мост игра → приложение и приложение → игра.
--
-- Исходящий канал (игра → приложение): helpers.write_file в script-output/factorio_ai/.
--   requests.jsonl  — запросы из чата: команда /ai <текст> и сообщения, начинающиеся с "@ai ".
--                     Без фейкового игрока: запрос просто пишется в файл, ответ приходит через remote.
--   snapshots.jsonl — дельта-снапшоты вокруг каждого подключённого игрока: добавленные/изменённые
--                     сущности (upserts) и исчезнувшие (removed). Рецепты, статус, сеть, манипуляторы.
-- Входящий канал (приложение → игра): remote.add_interface("factorio_ai", ...), вызов через RCON:
--   /c remote.call("factorio_ai", "reply", "текст")          — ответ в чат с префиксом [AI]
--   /c remote.call("factorio_ai", "execute", '{"action":"say","text":"..."}')
--
-- Мультиплеер: все записи в файлы и сканирование выполняются только на хосте (см. is_host).

local VERSION = "0.2.0"
local OUT_DIR = "factorio_ai/"
local PROTOTYPES_FILE = OUT_DIR .. "prototypes.json"
local REQUESTS_FILE = OUT_DIR .. "requests.jsonl"
local SNAPSHOTS_FILE = OUT_DIR .. "snapshots.jsonl"
local CHAT_PREFIX = "@ai "
local SCAN_INTERVAL_TICKS = 300 -- 5 секунд
local SCAN_RADIUS = 64
local MAX_TEXT_LENGTH = 2000

-- Хост в мультиплеере — игрок с индексом 1 (тот, кто поднял сервер). В одиночной игре всегда true.
-- Экспорт и запись в файлы выполняются только на хосте: GPU и API-ключи расходуются только там.
local function is_host()
  if not game.is_multiplayer() then
    return true
  end
  local host = game.get_player(1)
  return host ~= nil and host.index == 1
end

local function safe(fn)
  local ok, value = pcall(fn)
  if ok then
    return value
  end
  return nil
end

local function trim(s)
  s = s:gsub("^%s+", "")
  s = s:gsub("%s+$", "")
  return s
end

local function append_line(path, record)
  if not is_host() then
    return
  end
  helpers.write_file(path, helpers.table_to_json(record) .. "\n", true)
end

local function next_request_id()
  storage.seq = (storage.seq or 0) + 1
  return storage.seq
end

-- Ответ игроку, который написал запрос (или в консоль сервера, если игрока нет).
local function notify(player_index, text)
  local player = player_index and game.get_player(player_index)
  if player then
    player.print("[AI] " .. text)
  else
    game.print("[AI] " .. text)
  end
end

local function submit_request(player_index, raw_text, tick)
  local text = trim(raw_text or "")
  if text == "" then
    notify(player_index, "Напишіть питання після /ai, наприклад: /ai що зупиняє лінію червоних наукових?")
    return
  end
  if #text > MAX_TEXT_LENGTH then
    text = text:sub(1, MAX_TEXT_LENGTH)
  end
  local player = player_index and game.get_player(player_index)
  append_line(REQUESTS_FILE, {
    kind = "request",
    id = next_request_id(),
    tick = tick or game.tick,
    player = player and player.name or "",
    text = text,
  })
  notify(player_index, "Запит прийнято, відповідь з'явиться в чаті.")
end

-- Чат: сообщения, начинающиеся с "@ai ". Команды "/..." в on_console_chat не приходят.
script.on_event(defines.events.on_console_chat, function(event)
  local message = event.message or ""
  if message:sub(1, #CHAT_PREFIX):lower() ~= CHAT_PREFIX then
    return
  end
  submit_request(event.player_index, message:sub(#CHAT_PREFIX + 1), event.tick)
end)

-- Команда: /ai <текст>. Работает и из консоли сервера (player_index будет nil).
commands.add_command("ai", "Запитати ШІ-асистента: /ai <питання>", function(command)
  submit_request(command.player_index, command.parameter, command.tick)
end)

-- Описание сущности для снапшота. Все поля, которые могут отсутствовать у части типов, — через safe().
local function describe_entity(entity)
  local record = {
    unit = entity.unit_number,
    name = entity.name,
    type = entity.type,
    surface = entity.surface.index,
    x = entity.position.x,
    y = entity.position.y,
    direction = safe(function() return entity.direction end),
    recipe = safe(function()
      local recipe = entity.get_recipe()
      return recipe and recipe.name or nil
    end),
    network = safe(function() return entity.electric_network_id end),
    status = safe(function() return entity.status end),
  }
  if entity.type == "inserter" then
    local pickup = safe(function() return entity.pickup_position end)
    local drop = safe(function() return entity.drop_position end)
    if pickup then
      record.pickup = { x = pickup.x, y = pickup.y }
    end
    if drop then
      record.drop = { x = drop.x, y = drop.y }
    end
  end
  return record
end

-- Ключ сущности: номер unit_number (уникален в партии), иначе имя+поверхность+позиция.
local function entity_key(entity)
  if entity.unit_number then
    return "u" .. entity.unit_number
  end
  return string.format("%s@%d:%g,%g", entity.name, entity.surface.index, entity.position.x, entity.position.y)
end

-- Дельта относительно прошлого скана этого игрока: что добавилось/изменилось и что пропало.
local function scan_player(player)
  local surface = player.surface
  local found = surface.find_entities_filtered({
    position = player.position,
    radius = SCAN_RADIUS,
    force = player.force,
  })

  local previous = storage.seen[player.index] or {}
  local current = {}
  local upserts = {}
  for _, entity in pairs(found) do
    if entity.valid then
      local key = entity_key(entity)
      local record = describe_entity(entity)
      local signature = helpers.table_to_json(record)
      current[key] = signature
      if previous[key] ~= signature then
        record.key = key
        upserts[#upserts + 1] = record
      end
    end
  end

  local removed = {}
  for key in pairs(previous) do
    if current[key] == nil then
      removed[#removed + 1] = key
    end
  end

  storage.seen[player.index] = current
  if #upserts > 0 or #removed > 0 then
    append_line(SNAPSHOTS_FILE, {
      kind = "snapshot_delta",
      tick = game.tick,
      player = player.name,
      surface = surface.index,
      center = { x = player.position.x, y = player.position.y },
      radius = SCAN_RADIUS,
      upserts = upserts,
      removed = removed,
    })
  end
end

script.on_nth_tick(SCAN_INTERVAL_TICKS, function()
  if not is_host() then
    return
  end
  for _, player in pairs(game.connected_players) do
    if player.valid and player.character then
      scan_player(player)
    end
  end
end)

script.on_event(defines.events.on_player_left_game, function(event)
  storage.seen[event.player_index] = nil
end)

-- ---------------------------------------------------------------------------
-- Экспорт прототипов (реальные данные игры, не эвристики) → factorio_ai/prototypes.json.
-- Поля, которых нет у части прототипов, читаются через safe(): отсутствие поля даёт nil, а не ошибку.
-- Пустые Lua-таблицы table_to_json пишет как [] — загрузчик в Python это учитывает.
-- ---------------------------------------------------------------------------

local function export_box(box)
  if not box then
    return nil
  end
  local left_top = box.left_top or box[1]
  local right_bottom = box.right_bottom or box[2]
  if not left_top or not right_bottom then
    return nil
  end
  return {
    left_top = { x = left_top.x or left_top[1], y = left_top.y or left_top[2] },
    right_bottom = { x = right_bottom.x or right_bottom[1], y = right_bottom.y or right_bottom[2] },
  }
end

local function export_effects(effects)
  if not effects then
    return nil
  end
  return {
    speed = effects.speed or 0,
    consumption = effects.consumption or 0,
    productivity = effects.productivity or 0,
    pollution = effects.pollution or 0,
    quality = effects.quality or 0,
  }
end

local function export_stacks(list)
  local out = {}
  for _, item in pairs(list or {}) do
    out[#out + 1] = {
      type = item.type,
      name = item.name,
      amount = item.amount or item.amount_max,
      probability = item.probability,
    }
  end
  return out
end

local function export_set(set)
  local out = {}
  for name, enabled in pairs(set or {}) do
    if enabled then
      out[#out + 1] = name
    end
  end
  table.sort(out)
  return out
end

local function export_recipes()
  local out = {}
  for name, recipe in pairs(prototypes.recipe) do
    out[name] = {
      name = name,
      category = safe(function() return recipe.category end),
      energy = safe(function() return recipe.energy end),
      allow_productivity = safe(function() return recipe.allow_productivity end) or false,
      maximum_productivity = safe(function() return recipe.maximum_productivity end),
      ingredients = export_stacks(safe(function() return recipe.ingredients end)),
      products = export_stacks(safe(function() return recipe.products end)),
    }
  end
  return out
end

local function export_entities_and_beacons()
  local entities, beacons = {}, {}
  for name, proto in pairs(prototypes.entity) do
    local crafting_speed = safe(function() return proto.get_crafting_speed() end)
      or safe(function() return proto.crafting_speed end)
    local receiver = safe(function() return proto.effect_receiver end)
    if proto.type == "beacon" then
      beacons[name] = {
        name = name,
        supply_area_distance = safe(function() return proto.get_supply_area_distance() end)
          or safe(function() return proto.supply_area_distance end),
        distribution_effectivity = safe(function() return proto.distribution_effectivity end),
        module_slots = safe(function() return proto.module_inventory_size end),
        profile = safe(function() return proto.profile end) or {},
        allowed_effects = export_set(safe(function() return proto.allowed_effects end)),
      }
    elseif crafting_speed or receiver then
      entities[name] = {
        name = name,
        type = proto.type,
        crafting_speed = crafting_speed,
        collision_box = export_box(safe(function() return proto.collision_box end)),
        module_slots = safe(function() return proto.module_inventory_size end),
        allowed_effects = export_set(safe(function() return proto.allowed_effects end)),
        crafting_categories = export_set(safe(function() return proto.crafting_categories end)),
        effect_receiver = receiver and {
          base_effect = export_effects(receiver.base_effect),
          uses_module_effects = receiver.uses_module_effects,
          uses_beacon_effects = receiver.uses_beacon_effects,
          uses_surface_effects = receiver.uses_surface_effects,
        } or nil,
      }
    end
  end
  return entities, beacons
end

local function export_modules()
  local out = {}
  for name, item in pairs(prototypes.item) do
    if item.type == "module" then
      out[name] = {
        name = name,
        category = safe(function() return item.category end),
        tier = safe(function() return item.tier end),
        effects = export_effects(safe(function() return item.module_effects end)),
      }
    end
  end
  return out
end

-- Возвращает true, если файл записан (на клиенте мультиплеера — false: пишет только хост).
local function export_prototypes()
  if not is_host() then
    return false
  end
  local entities, beacons = export_entities_and_beacons()
  helpers.write_file(PROTOTYPES_FILE, helpers.table_to_json({
    kind = "prototypes",
    version = 1,
    mod_version = VERSION,
    game_version = safe(function() return helpers.game_version end),
    mods = script.active_mods,
    recipes = export_recipes(),
    entities = entities,
    modules = export_modules(),
    beacons = beacons,
  }), false)
  return true
end

commands.add_command("ai-export", "Експортувати прототипи Factorio для ШІ-асистента", function(command)
  if export_prototypes() then
    notify(command.player_index, "Прототипи записано в script-output/" .. PROTOTYPES_FILE)
  else
    notify(command.player_index, "Експорт виконує лише хост.")
  end
end)

local function setup()
  storage.seq = storage.seq or 0
  storage.seen = storage.seen or {}
  export_prototypes()
  log("factorio_ai_assistant " .. VERSION .. " запущено")
end

script.on_init(setup)
script.on_configuration_changed(setup)

-- Вход из приложения (через RCON). Возвращает строку-результат для remote.call.
remote.add_interface("factorio_ai", {
  version = function()
    return VERSION
  end,

  -- Ответ ассистента в общий чат.
  reply = function(text)
    game.print("[AI] " .. tostring(text or ""))
    return true
  end,

  -- Команда из приложения в виде JSON: {"action":"say","text":"..."} или {"action":"ping"}.
  execute = function(json)
    local ok, command = pcall(helpers.json_to_table, json or "")
    if not ok or type(command) ~= "table" then
      return "error: invalid json"
    end
    if command.action == "ping" then
      return "pong"
    elseif command.action == "say" then
      game.print("[AI] " .. tostring(command.text or ""))
      return "ok"
    end
    return "error: unknown action"
  end,
})
