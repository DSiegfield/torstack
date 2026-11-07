-- Diz à torstack onde se parou: uma linha JSON no watch.jsonl sempre que um vídeo fecha.
-- Carregado pela app (--script=… --script-opts=torstack-log=<ficheiro>); sem a opção não faz nada.
local utils = require("mp.utils")

local log = mp.get_opt("torstack-log")
local path, position, duration = nil, 0, 0

mp.register_event("file-loaded", function()
    path = mp.get_property("path")
    if path and not path:match("^%a+://") then
        path = utils.join_path(mp.get_property("working-directory") or "", path)
    end
    position, duration = 0, mp.get_property_number("duration", 0)
end)

mp.observe_property("time-pos", "number", function(_, value)
    if value then position = value end
end)

mp.observe_property("duration", "number", function(_, value)
    if value then duration = value end
end)

mp.register_event("end-file", function(event)
    local reason = event.reason
    if not log or not path or (reason ~= "eof" and reason ~= "stop" and reason ~= "quit") then
        return
    end
    local line = utils.format_json({
        source = "mpv",
        path = path,
        at = os.time(),
        position = position,
        duration = duration,
        eof = reason == "eof",
    })
    local file = io.open(log, "a")
    if file then
        file:write(line, "\n")
        file:close()
    end
    path = nil
end)
