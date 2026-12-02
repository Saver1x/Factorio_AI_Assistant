-- Мок Factorio 2.0 API для проверки control.lua без игры (запускается из tests/test_mod_lua.py через lupa).
-- Это не симулятор: он фиксирует вызовы и возвращает значения, которые задают тесты (mock.config).
-- Реальное поведение игры он не доказывает — только логику самого мода.

mock = {
  calls = { create_entity = {}, can_place = {}, deconstruct_area = {}, set_recipe = {}, order = {}, import = {}, build = {}, prints = {} },
  config = {
    can_place = true,
    create_entity_rejects_recipe = false,
    create_entity_fails = false,
    multiplayer = false,
    import_status = 0,
    is_blueprint = true,
    build_result = 3,
    build_raises = false,
    set_recipe_raises = false,
    order_result = true,
  },
  entities = {},
  inventories_created = 0,
  inventories_destroyed = 0,
  next_unit = 1000,
}

-- --- JSON: как у Factorio, пустая таблица кодируется как [] ---------------------------------------

local function encode(value)
  local kind = type(value)
  if kind == "table" then
    local parts = {}
    if next(value) == nil or #value > 0 then
      for _, item in ipairs(value) do
        parts[#parts + 1] = encode(item)
      end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    local keys = {}
    for key in pairs(value) do
      keys[#keys + 1] = tostring(key)
    end
    table.sort(keys)
    for _, key in ipairs(keys) do
      local item = value[key]
      if item == nil then
        item = value[tonumber(key)]
      end
      parts[#parts + 1] = string.format("%q", key):gsub("\\\n", "\\n") .. ":" .. encode(item)
    end
    return "{" .. table.concat(parts, ",") .. "}"
  elseif kind == "string" then
    local escaped = value:gsub('[%c"\\]', function(c)
      local map = { ['"'] = '\\"', ["\\"] = "\\\\", ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t" }
      return map[c] or string.format("\\u%04x", c:byte())
    end)
    return '"' .. escaped .. '"'
  elseif kind == "number" then
    if math.type(value) == "integer" then
      return tostring(value)
    end
    return string.format("%.14g", value)
  end
  return tostring(value)
end

local function decode(text)
  local position = 1
  local function skip()
    position = text:find("%S", position) or #text + 1
  end
  local value
  local function string_value()
    local out = {}
    position = position + 1
    while true do
      local char = text:sub(position, position)
      if char == "" then error("unterminated string") end
      if char == '"' then position = position + 1 break end
      if char == "\\" then
        local nxt = text:sub(position + 1, position + 1)
        local map = { n = "\n", r = "\r", t = "\t", ['"'] = '"', ["\\"] = "\\", ["/"] = "/" }
        if nxt == "u" then
          out[#out + 1] = utf8.char(tonumber(text:sub(position + 2, position + 5), 16))
          position = position + 6
        else
          out[#out + 1] = map[nxt] or error("bad escape")
          position = position + 2
        end
      else
        out[#out + 1] = char
        position = position + 1
      end
    end
    return table.concat(out)
  end
  function value()
    skip()
    local char = text:sub(position, position)
    if char == "{" then
      local object = {}
      position = position + 1
      skip()
      if text:sub(position, position) == "}" then position = position + 1 return object end
      while true do
        skip()
        local key = string_value()
        skip()
        if text:sub(position, position) ~= ":" then error("expected :") end
        position = position + 1
        object[key] = value()
        skip()
        local sep = text:sub(position, position)
        position = position + 1
        if sep == "}" then return object end
        if sep ~= "," then error("expected ,") end
      end
    elseif char == "[" then
      local array = {}
      position = position + 1
      skip()
      if text:sub(position, position) == "]" then position = position + 1 return array end
      while true do
        array[#array + 1] = value()
        skip()
        local sep = text:sub(position, position)
        position = position + 1
        if sep == "]" then return array end
        if sep ~= "," then error("expected ,") end
      end
    elseif char == '"' then
      return string_value()
    elseif text:sub(position, position + 3) == "true" then
      position = position + 4
      return true
    elseif text:sub(position, position + 4) == "false" then
      position = position + 5
      return false
    elseif text:sub(position, position + 3) == "null" then
      position = position + 4
      return nil
    end
    local number = text:match("^-?%d+%.?%d*[eE]?[+-]?%d*", position)
    if not number or number == "" then error("bad json") end
    position = position + #number
    return tonumber(number)
  end
  local result = value()
  skip()
  if position <= #text then error("trailing data") end
  return result
end

-- --- Factorio API ---------------------------------------------------------------------------------

storage = {}
log = function() end

defines = {
  events = { on_console_chat = 1, on_player_left_game = 2 },
  direction = { north = 0, east = 4, south = 8, west = 12 },
  entity_status = { working = "working", no_power = "no_power" },
  flow_precision_index = { five_seconds = 1 },
  build_check_type = { ghost_place = "ghost_place" },
}

local handlers, commands_table, interfaces = {}, {}, {}
mock.handlers, mock.commands, mock.interfaces = handlers, commands_table, interfaces

script = {
  on_event = function(id, fn) handlers[id] = fn end,
  on_nth_tick = function(_, fn) mock.nth = fn end,
  on_init = function(fn) fn() end,
  on_configuration_changed = function() end,
  active_mods = { base = "2.0.0" },
}
commands = { add_command = function(name, _, fn) commands_table[name] = fn end }
remote = {
  add_interface = function(name, table_) interfaces[name] = table_ end,
  call = function(name, fn, ...) return interfaces[name][fn](...) end,
}

helpers = {
  table_to_json = encode,
  json_to_table = decode,
  write_file = function(path, data, append)
    mock.files = mock.files or {}
    mock.files[#mock.files + 1] = { path = path, data = data, append = append }
  end,
  game_version = "2.0.0",
}

prototypes = {
  entity = {
    ["assembling-machine-2"] = { type = "assembling-machine", crafting_speed = 0.75 },
    ["transport-belt"] = { type = "transport-belt" },
  },
  recipe = { ["iron-gear-wheel"] = { category = "crafting" }, ["electronic-circuit"] = { category = "electronics" } },
  item = {},
}

local player = {
  index = 1, name = "Host", valid = true, character = {}, position = { x = 0, y = 0 },
  print = function(message) mock.calls.prints[#mock.calls.prints + 1] = message end,
}
mock.player = player

local surface = {
  index = 1,
  can_place_entity = function(args)
    mock.calls.can_place[#mock.calls.can_place + 1] = args
    return mock.config.can_place
  end,
  create_entity = function(args)
    -- как в игре, аргументы копируются: последующие правки таблицы мода не меняют запись вызова
    local copy = {}
    for key, value in pairs(args) do copy[key] = value end
    mock.calls.create_entity[#mock.calls.create_entity + 1] = copy
    args = copy
    if mock.config.create_entity_fails then
      error("create_entity failed")
    end
    if args.recipe and mock.config.create_entity_rejects_recipe then
      error("recipe not supported for ghosts")
    end
    mock.next_unit = mock.next_unit + 1
    return { valid = true, unit_number = mock.next_unit, name = "entity-ghost" }
  end,
  deconstruct_area = function(args)
    mock.calls.deconstruct_area[#mock.calls.deconstruct_area + 1] = args
  end,
}

game = {
  tick = 100,
  surfaces = { [1] = surface },
  forces = { player = { name = "player" }, enemy = { name = "enemy" } },
  connected_players = { player },
  is_multiplayer = function() return mock.config.multiplayer end,
  get_player = function(index)
    if index == 1 and not mock.config.no_host_player then return player end
    return nil
  end,
  print = function(message) mock.calls.prints[#mock.calls.prints + 1] = "GAME:" .. message end,
  get_entity_by_unit_number = function(unit) return mock.entities[unit] end,
  create_inventory = function(size)
    mock.inventories_created = mock.inventories_created + 1
    local stack = {
      valid_for_read = true,
      import_stack = function(text)
        mock.calls.import[#mock.calls.import + 1] = text
        return mock.config.import_status
      end,
      build_blueprint = function(args)
        mock.calls.build[#mock.calls.build + 1] = {
          position = args.position,
          direction = args.direction,
          force = { name = args.force and args.force.name },
          surface = { index = args.surface and args.surface.index },
        }
        if mock.config.build_raises then error("build exploded") end
        local ghosts = {}
        for index = 1, mock.config.build_result do ghosts[index] = { valid = true } end
        return ghosts
      end,
    }
    stack.is_blueprint = mock.config.is_blueprint
    return {
      [1] = stack,
      destroy = function() mock.inventories_destroyed = mock.inventories_destroyed + 1 end,
    }
  end,
}

-- Реальная сущность игрока/врага с заданным unit_number.
function mock.add_entity(unit, force_name)
  mock.entities[unit] = {
    valid = true,
    unit_number = unit,
    type = "assembling-machine",
    force = { name = force_name },
    set_recipe = function(recipe)
      if mock.config.set_recipe_raises then error("no recipes here") end
      mock.calls.set_recipe[#mock.calls.set_recipe + 1] = { unit = unit, recipe = recipe }
    end,
    order_deconstruction = function(force)
      mock.calls.order[#mock.calls.order + 1] = { unit = unit, force = force.name }
      return mock.config.order_result
    end,
  }
end

function mock.dump()
  return encode({
    create_entity = mock.calls.create_entity,
    can_place = mock.calls.can_place,
    deconstruct_area = mock.calls.deconstruct_area,
    set_recipe = mock.calls.set_recipe,
    order = mock.calls.order,
    import = mock.calls.import,
    build = mock.calls.build,
    inventories_created = mock.inventories_created,
    inventories_destroyed = mock.inventories_destroyed,
  })
end

-- Вызов remote-интерфейса из тестов: JSON-строка → строка-ответ.
function mock.execute(json)
  return remote.call("factorio_ai", "execute", json)
end
