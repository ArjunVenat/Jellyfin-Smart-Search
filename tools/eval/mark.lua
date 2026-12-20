-- mpv script: mark Labelled spans (and optional Scene bounds) while watching.
--
--   F2        mark span start          Shift+F2  mark scene start
--   F3        mark span end -> write   Shift+F3  mark scene end -> write
--   F4        forget the pending start
--
-- Each finished mark is appended to `mark-file` as one YAML list item, so the
-- file stays parseable by `evaltool.py marks`. Launch through `evaltool.py play`
-- so the corpus item id and output file are passed in; otherwise:
--   mpv --script=mark.lua --script-opts=mark-file=marks.yaml,mark-item=<id> <file>
-- `mark-query=<qid>` (set by `evaltool.py relabel`) tags each mark with a query id.
--
-- Precise starts: pause, then step with `.` / `,` (one frame) before pressing F2.

local mp = require "mp"
local options = require "mp.options"

local opts = { file = "eval-marks.yaml", item = "", query = "" }
options.read_options(opts, "mark")

local pending = { span = nil, scene = nil }

local function fmt(t)
    local h = math.floor(t / 3600)
    local m = math.floor((t % 3600) / 60)
    local s = t - h * 3600 - m * 60
    return string.format("%d:%02d:%05.2f", h, m, s)
end

local function quote(s)
    return '"' .. s:gsub("\\", "\\\\"):gsub('"', '\\"') .. '"'
end

local function start(kind)
    local t = mp.get_property_number("time-pos")
    if not t then return end
    pending[kind] = t
    mp.osd_message(kind .. " start " .. fmt(t), 2)
end

local function finish(kind)
    local t = mp.get_property_number("time-pos")
    local s = pending[kind]
    if not t then return end
    if not s then
        mp.osd_message("no " .. kind .. " start marked", 2)
        return
    end
    if t <= s then
        mp.osd_message(kind .. " end must be after start", 2)
        return
    end
    local item = opts.item ~= "" and opts.item or mp.get_property("filename")
    local query = opts.query ~= "" and ("query: " .. quote(opts.query) .. ", ") or ""
    local line = string.format(
        "- {%sitem: %s, kind: %s, start: %s, end: %s, wall: %s}\n",
        query, quote(item), kind, quote(fmt(s)), quote(fmt(t)), quote(os.date("%Y-%m-%dT%H:%M:%S")))
    local f, err = io.open(opts.file, "a")
    if not f then
        mp.osd_message("cannot write " .. opts.file .. ": " .. tostring(err), 5)
        return
    end
    f:write(line)
    f:close()
    pending[kind] = nil
    mp.osd_message(string.format("%s %s - %s saved", kind, fmt(s), fmt(t)), 3)
end

mp.add_key_binding("F2", "span-start", function() start("span") end)
mp.add_key_binding("F3", "span-end", function() finish("span") end)
mp.add_key_binding("Shift+F2", "scene-start", function() start("scene") end)
mp.add_key_binding("Shift+F3", "scene-end", function() finish("scene") end)
mp.add_key_binding("F4", "forget", function()
    pending.span, pending.scene = nil, nil
    mp.osd_message("pending marks cleared", 2)
end)
