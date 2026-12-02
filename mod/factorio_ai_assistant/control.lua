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

local VERSION = "0.4.0"
local OUT_DIR = "factorio_ai/"
local PROTOTYPES_FILE = OUT_DIR .. "prototypes.json"
local REQUESTS_FILE = OUT_DIR .. "requests.jsonl"
local SNAPSHOTS_FILE = OUT_DIR .. "snapshots.jsonl"
local CHAT_PREFIX = "@ai "
local SCAN_INTERVAL_TICKS = 300 -- 5 секунд
local SCAN_RADIUS = 64
local MAX_TEXT_LENGTH = 2000
local MAX_ALERTS = 100
local STATUS_NAMES = {}
for status_name, status_value in pairs(defines.entity_status) do
  STATUS_NAMES[status_value] = status_name
end
local BELT_TYPES = {
  ["transport-belt"] = true,
  ["underground-belt"] = true,
  ["splitter"] = true,
  ["lane-splitter"] = true,
  ["loader"] = true,
  ["loader-1x1"] = true,
  ["linked-belt"] = true,
}
-- Движущиеся сущности каждый скан меняли бы позицию и засоряли дельты.
local MOVING_TYPES = {
  ["character"] = true,
  ["car"] = true,
  ["spider-vehicle"] = true,
  ["locomotive"] = true,
  ["cargo-wagon"] = true,
  ["fluid-wagon"] = true,
  ["artillery-wagon"] = true,
  ["construction-robot"] = true,
  ["logistic-robot"] = true,
}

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
    -- Имя статуса ("no_power", "full_output", ...) независимо от того, строка это или число в 2.0.
    status = safe(function()
      local status = entity.status
      return STATUS_NAMES[status] or status
    end),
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
    -- Что именно берёт/куда кладёт (unit_number цели) — основа графа логистики.
    record.pickup_target = safe(function()
      local target = entity.pickup_target
      return target and target.unit_number or nil
    end)
    record.drop_target = safe(function()
      local target = entity.drop_target
      return target and target.unit_number or nil
    end)
  elseif BELT_TYPES[entity.type] then
    -- Конвейеры, подземные, разделители, загрузчики: направление уже в record.direction.
    record.belt_type = safe(function() return entity.belt_to_ground_type end) -- "input" / "output"
    record.input_priority = safe(function() return entity.splitter_input_priority end)
    record.output_priority = safe(function() return entity.splitter_output_priority end)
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

-- Сущность ещё существует, но не попала в скан (вышла из радиуса)? Тогда это не «удалено».
local function still_exists(key, player)
  local unit = tonumber(key:match("^u(%d+)$"))
  if unit then
    local entity = safe(function() return game.get_entity_by_unit_number(unit) end)
    return entity ~= nil and entity.valid
  end
  local x, y = key:match(":(-?[%d%.]+),(-?[%d%.]+)$")
  if x then
    local dx, dy = tonumber(x) - player.position.x, tonumber(y) - player.position.y
    return dx * dx + dy * dy > SCAN_RADIUS * SCAN_RADIUS
  end
  return false
end

-- Сумма потока по именам из input_counts (выработка) или output_counts (потребление) за 5 секунд.
local function sum_flow(stats, counts_key, category)
  local total = 0
  local names = safe(function() return stats[counts_key] end) or {}
  for name in pairs(names) do
    total = total + (safe(function()
      return stats.get_flow_count({
        name = name,
        category = category,
        precision_index = defines.flow_precision_index.five_seconds,
        count = false,
      })
    end) or 0)
  end
  return total
end

-- Статистика электросетей: generation (input), consumption (output), satisfaction = min(1, gen/cons).
local function collect_networks(network_entities)
  local out = {}
  for id, entity in pairs(network_entities) do
    local stats = safe(function() return entity.electric_network_statistics end)
    if stats then
      local generation = sum_flow(stats, "input_counts", "input")
      local consumption = sum_flow(stats, "output_counts", "output")
      local satisfaction = 1
      if consumption > 0 then
        satisfaction = math.min(1, generation / consumption)
      end
      out[#out + 1] = { id = id, generation = generation, consumption = consumption, satisfaction = satisfaction }
    end
  end
  table.sort(out, function(a, b) return a.id < b.id end)
  return out
end

-- Текущие алерты игрока (полный список, не дельта), не более MAX_ALERTS.
local function collect_alerts(player)
  local out = {}
  local by_surface = safe(function() return player.get_alerts({}) end) or {}
  for surface_index, by_type in pairs(by_surface) do
    for alert_type, list in pairs(by_type) do
      for _, alert in pairs(list) do
        if #out >= MAX_ALERTS then
          return out
        end
        local target = safe(function() return alert.target end)
        local position = alert.position or (target and safe(function() return target.position end))
        out[#out + 1] = {
          type = tostring(alert_type),
          surface = surface_index,
          x = position and position.x or nil,
          y = position and position.y or nil,
          entity = target and safe(function() return target.name end) or nil,
          unit = target and safe(function() return target.unit_number end) or nil,
          tick = alert.tick,
        }
      end
    end
  end
  return out
end

-- Дельта относительно прошлого скана этого игрока: что добавилось/изменилось и что пропало.
local function scan_player(player)
  local surface = player.surface
  local found = surface.find_entities_filtered({
    position = player.position,
    radius = SCAN_RADIUS,
    force = player.force,
  })

  storage.meta = storage.meta or {}
  local previous = storage.seen[player.index] or {}
  local current = {}
  local upserts = {}
  local network_entities = {} -- id электросети → любая сущность этой сети (для статистики)
  for _, entity in pairs(found) do
    if entity.valid and not MOVING_TYPES[entity.type] then
      local key = entity_key(entity)
      local record = describe_entity(entity)
      local signature = helpers.table_to_json(record)
      current[key] = signature
      if previous[key] ~= signature then
        record.key = key
        upserts[#upserts + 1] = record
      end
      if record.network and not network_entities[record.network] then
        network_entities[record.network] = entity
      end
    end
  end

  -- removed — только реально уничтоженные; вышедшие из радиуса просто забываем (при возвращении
  -- они снова попадут в upserts), иначе приложение теряло бы знание о заводе, когда игрок отходит.
  local removed = {}
  for key in pairs(previous) do
    if current[key] == nil and not still_exists(key, player) then
      removed[#removed + 1] = key
    end
  end

  local networks = collect_networks(network_entities)
  local alerts = collect_alerts(player)
  local meta_signature = helpers.table_to_json({ networks, alerts })
  local meta = storage.meta[player.index]

  storage.seen[player.index] = current
  storage.meta[player.index] = meta_signature
  if #upserts > 0 or #removed > 0 or meta ~= meta_signature then
    append_line(SNAPSHOTS_FILE, {
      kind = "snapshot_delta",
      tick = game.tick,
      player = player.name,
      surface = surface.index,
      center = { x = player.position.x, y = player.position.y },
      radius = SCAN_RADIUS,
      upserts = upserts,
      removed = removed,
      networks = networks,
      alerts = alerts,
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
  if storage.meta then
    storage.meta[event.player_index] = nil
  end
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
  storage.meta = storage.meta or {}
  export_prototypes()
  log("factorio_ai_assistant " .. VERSION .. " запущено")
end

script.on_init(setup)
script.on_configuration_changed(setup)

-- ---------------------------------------------------------------------------
-- Действия построщика (Фаза 4). Вызываются через execute; всё без фейкового игрока и только
-- для силы "player": призраки и пометки на снос (игрок может отменить), а не мгновенные постройки.
-- Результат — JSON {"ok":true,...} или {"ok":false,"error":"..."}.
-- ---------------------------------------------------------------------------

local MAX_AREA = 100 -- максимальная сторона области сноса, тайлов
local MAX_BLUEPRINT_CHARS = 300000
local MAX_BLUEPRINT_PARTS = 200
local BLUEPRINT_SESSION_TICKS = 36000 -- незавершённая загрузка по частям живёт 10 минут
local BUILD_FORCE = "player"

local DIRECTIONS = {
  north = defines.direction.north,
  east = defines.direction.east,
  south = defines.direction.south,
  west = defines.direction.west,
}

local function fail(message)
  return helpers.table_to_json({ ok = false, error = message })
end

local function succeed(fields)
  fields = fields or {}
  fields.ok = true
  return helpers.table_to_json(fields)
end

local function is_number(value)
  return type(value) == "number"
end

local function is_integer(value)
  return is_number(value) and value == math.floor(value)
end

-- Направление — только имя ("north"/"east"/"south"/"west"); без значения — north.
local function parse_direction(value)
  if value == nil then
    return defines.direction.north
  end
  return DIRECTIONS[value]
end

local function get_surface(command)
  local index = command.surface
  if index == nil then
    index = 1
  end
  if not is_number(index) then
    return nil
  end
  return game.surfaces[index]
end

local function find_own_entity(unit)
  if not is_number(unit) then
    return nil, "unit must be a number"
  end
  local entity = safe(function() return game.get_entity_by_unit_number(unit) end)
  if not entity or not entity.valid then
    return nil, "entity not found"
  end
  if safe(function() return entity.force.name end) ~= BUILD_FORCE then
    return nil, "entity belongs to another force"
  end
  return entity
end

local function action_place_ghost(command)
  local name = command.name
  if type(name) ~= "string" or not prototypes.entity[name] then
    return fail("unknown entity prototype")
  end
  if not is_number(command.x) or not is_number(command.y) then
    return fail("x and y must be numbers")
  end
  local direction = parse_direction(command.direction)
  if direction == nil then
    return fail("invalid direction")
  end
  local recipe = command.recipe
  if recipe ~= nil and (type(recipe) ~= "string" or not prototypes.recipe[recipe]) then
    return fail("unknown recipe")
  end
  local surface = get_surface(command)
  if not surface then
    return fail("unknown surface")
  end

  local force = game.forces[BUILD_FORCE]
  local position = { x = command.x, y = command.y }
  local can_place = safe(function()
    return surface.can_place_entity({
      name = "entity-ghost",
      inner_name = name,
      position = position,
      direction = direction,
      force = force,
      build_check_type = defines.build_check_type.ghost_place,
    })
  end)
  if can_place == false then
    return fail("cannot place ghost here")
  end

  local args = { name = "entity-ghost", inner_name = name, position = position, direction = direction, force = force }
  local recipe_requested = recipe ~= nil
  if recipe_requested then
    args.recipe = recipe
  end
  local ghost = safe(function() return surface.create_entity(args) end)
  local recipe_applied = recipe_requested
  if (not ghost or not ghost.valid) and recipe_requested then
    -- Не все версии принимают recipe для призрака: пробуем без него и честно сообщаем.
    args.recipe = nil
    ghost = safe(function() return surface.create_entity(args) end)
    recipe_applied = false
  end
  if not ghost or not ghost.valid then
    return fail("create_entity failed")
  end
  local result = { unit = ghost.unit_number, name = name, x = command.x, y = command.y, recipe = recipe }
  if recipe_requested then
    result.recipe_applied = recipe_applied -- false, если пришлось создать призрак без рецепта
  end
  return succeed(result)
end

local function action_set_recipe(command)
  local recipe = command.recipe
  if type(recipe) ~= "string" or not prototypes.recipe[recipe] then
    return fail("unknown recipe")
  end
  local entity, problem = find_own_entity(command.unit)
  if not entity then
    return fail(problem)
  end
  local ok = pcall(function() entity.set_recipe(recipe) end)
  if not ok then
    return fail("entity does not accept recipes")
  end
  return succeed({ unit = command.unit, recipe = recipe })
end

local function action_deconstruct(command)
  if command.unit ~= nil and command.area ~= nil then
    return fail("give either unit or area")
  end
  local force = game.forces[BUILD_FORCE]

  if command.unit ~= nil then
    local entity, problem = find_own_entity(command.unit)
    if not entity then
      return fail(problem)
    end
    local ok, result = pcall(function() return entity.order_deconstruction(force) end)
    if not ok or result == false then
      return fail("cannot order deconstruction")
    end
    return succeed({ unit = command.unit })
  end

  local area = command.area
  if type(area) ~= "table" or not (is_number(area.x1) and is_number(area.y1) and is_number(area.x2) and is_number(area.y2)) then
    return fail("area must have numeric x1, y1, x2, y2")
  end
  if math.abs(area.x2 - area.x1) > MAX_AREA or math.abs(area.y2 - area.y1) > MAX_AREA then
    return fail("area too large (max " .. MAX_AREA .. " tiles per side)")
  end
  local surface = get_surface(command)
  if not surface then
    return fail("unknown surface")
  end
  local ok = pcall(function()
    surface.deconstruct_area({
      area = {
        left_top = { x = math.min(area.x1, area.x2), y = math.min(area.y1, area.y2) },
        right_bottom = { x = math.max(area.x1, area.x2), y = math.max(area.y1, area.y2) },
      },
      force = force,
    })
  end)
  if not ok then
    return fail("deconstruct_area failed")
  end
  return succeed({})
end

-- Blueprint-строка может не поместиться в один RCON-пакет, поэтому приходит частями
-- (session, part, parts). Возвращает: полный текст | nil, ошибка | nil, nil, сколько частей получено.
local function collect_blueprint(command)
  local text = command.blueprint
  if type(text) ~= "string" or text == "" then
    return nil, "blueprint must be a non-empty string"
  end
  local parts = command.parts
  if parts == nil or parts == 1 then
    if #text > MAX_BLUEPRINT_CHARS then
      return nil, "blueprint too large"
    end
    return text
  end

  local part = command.part
  if not is_integer(parts) or parts < 2 or parts > MAX_BLUEPRINT_PARTS then
    return nil, "invalid parts"
  end
  if not is_integer(part) or part < 1 or part > parts then
    return nil, "invalid part"
  end
  local session = command.session
  if type(session) ~= "string" or session == "" or #session > 64 then
    return nil, "invalid session"
  end

  storage.blueprint_sessions = storage.blueprint_sessions or {}
  local sessions = storage.blueprint_sessions
  for id, entry in pairs(sessions) do
    if game.tick - entry.tick > BLUEPRINT_SESSION_TICKS then
      sessions[id] = nil
    end
  end

  local entry = sessions[session]
  if part == 1 then
    entry = { total = parts, tick = game.tick, chunks = {}, size = 0 }
    sessions[session] = entry
  elseif not entry or entry.total ~= parts then
    return nil, "blueprint upload not started"
  end

  if entry.chunks[part] == nil then
    entry.size = entry.size + #text
  end
  entry.chunks[part] = text
  if entry.size > MAX_BLUEPRINT_CHARS then
    sessions[session] = nil
    return nil, "blueprint too large"
  end

  local received = 0
  for index = 1, parts do
    if entry.chunks[index] ~= nil then
      received = received + 1
    end
  end
  if received < parts then
    return nil, nil, received
  end
  sessions[session] = nil
  return table.concat(entry.chunks, "", 1, parts)
end

-- Разворачивание blueprint: временный инвентарь + build_blueprint, без игрока. Создаются призраки.
local function action_place_blueprint(command)
  if not is_number(command.x) or not is_number(command.y) then
    return fail("x and y must be numbers")
  end
  local direction = parse_direction(command.direction)
  if direction == nil then
    return fail("invalid direction")
  end
  local surface = get_surface(command)
  if not surface then
    return fail("unknown surface")
  end

  local text, problem, received = collect_blueprint(command)
  if problem then
    return fail(problem)
  end
  if not text then
    return succeed({ pending = true, received = received, parts = command.parts })
  end

  local inventory = game.create_inventory(1)
  local ok, result = pcall(function()
    local stack = inventory[1]
    local status = stack.import_stack(text)
    if status == -1 or not stack.valid_for_read or not stack.is_blueprint then
      return { error = "not a valid blueprint string (books are not supported)" }
    end
    local ghosts = stack.build_blueprint({
      surface = surface,
      force = game.forces[BUILD_FORCE],
      position = { x = command.x, y = command.y },
      direction = direction,
    })
    return { ghosts = ghosts and #ghosts or 0, warnings = status == 1 }
  end)
  inventory.destroy()

  if not ok then
    return fail("blueprint build failed")
  end
  if result.error then
    return fail(result.error)
  end
  return succeed({ ghosts = result.ghosts, import_warnings = result.warnings })
end

local ACTIONS = {
  place_ghost = action_place_ghost,
  set_recipe = action_set_recipe,
  deconstruct = action_deconstruct,
  place_blueprint = action_place_blueprint,
}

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

  -- Команда из приложения в виде JSON: {"action":"say","text":"..."}, {"action":"ping"} или действие
  -- построщика (place_ghost, set_recipe, deconstruct, place_blueprint) — тогда ответ JSON.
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

    local handler = type(command.action) == "string" and ACTIONS[command.action] or nil
    if handler then
      if not is_host() then
        return fail("only the host executes builder actions")
      end
      local done, result = pcall(handler, command)
      if not done then
        log("factorio_ai_assistant: " .. command.action .. " failed: " .. tostring(result))
        return fail("internal error")
      end
      return result
    end
    return "error: unknown action"
  end,
})
