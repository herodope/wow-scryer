-- {{NAME}}: core. Only the event dispatcher exists at load; features create
-- their frames, events and hooks on first enable (code_rules "zero cost unless enabled").
local addonName, addon = ...

-- New settings default OFF (code_rules "zero behavior change without opt-in").
local defaults = {}

local eventFrame = CreateFrame("Frame")
eventFrame:SetScript("OnEvent", function(self, event, ...)
    local handler = addon[event]
    if handler then
        handler(addon, ...)
    end
end)
eventFrame:RegisterEvent("ADDON_LOADED")
eventFrame:RegisterEvent("PLAYER_LOGIN")

function addon:ADDON_LOADED(loadedName)
    if loadedName ~= addonName then
        return
    end
    eventFrame:UnregisterEvent("ADDON_LOADED")
    {{NAME}}DB = {{NAME}}DB or {}
    for key, value in pairs(defaults) do
        if {{NAME}}DB[key] == nil then
            {{NAME}}DB[key] = value
        end
    end
    addon.db = {{NAME}}DB
end

function addon:PLAYER_LOGIN()
    eventFrame:UnregisterEvent("PLAYER_LOGIN")
    print(addonName .. " loaded")
end
