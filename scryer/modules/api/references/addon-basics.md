# Addon structure and conventions

Scaffolding reference. Where this conflicts with `code-style.md`, code-style.md
wins (e.g. the event example below registers at load; the code rules require
lazy registration on enable). Anything that names a specific API must still be verified
with `api_lookup` — this file is about shape, not about API truth.

## Contents
- [Folder layout](#folder-layout)
- [The .toc file](#the-toc-file)
- [Event handling](#event-handling)
- [SavedVariables](#savedvariables)
- [Taint and secure code](#taint-and-secure-code)
- [Slash commands](#slash-commands)
- [Common mistakes](#common-mistakes)

## Folder layout

The folder name, the `.toc` name and the addon name must match.

```
Interface/AddOns/MyAddon/
├── MyAddon.toc
├── Core.lua
├── Config.lua
└── Media/
```

Multi-flavour builds use suffixed TOCs so one folder serves several clients:
`MyAddon_Mainline.toc`, `MyAddon_Classic.toc`, etc. Retail (Midnight, and the
Forever client that shares this API) reads `_Mainline`.

## The .toc file

```
## Interface: 120000
## Title: My Addon
## Notes: Does a thing
## Author: You
## Version: 1.0.0
## SavedVariables: MyAddonDB
## SavedVariablesPerCharacter: MyAddonCharDB
## OptionalDeps: Ace3
## IconTexture: Interface\Icons\INV_Misc_QuestionMark

Libs\LibStub\LibStub.lua
Core.lua
Config.lua
```

Files load in listed order — dependencies first. Which libraries to embed and
how to use them: the libraries doc (`code_rules libraries`). `## Interface:` must match the
live client build or the addon shows as out of date. Confirm the current value
against the client rather than guessing; `C_AddOns` and the `ExpansionConstants`
system in the index carry version constants.

## Event handling

The modern pattern — one frame, a dispatch table, no giant `if` chain:

```lua
local addonName, ns = ...

local f = CreateFrame("Frame")
local handlers = {}

function handlers.ADDON_LOADED(loadedName)
    if loadedName ~= addonName then return end
    ns:Init()
end

function handlers.PLAYER_ENTERING_WORLD(isLogin, isReload)
    ns:Refresh()
end

f:SetScript("OnEvent", function(_, event, ...)
    local h = handlers[event]
    if h then h(...) end
end)

for event in pairs(handlers) do
    f:RegisterEvent(event)
end
```

Unit events should use `RegisterUnitEvent` where available — it filters in C
instead of firing for every unit.

Look up any event's payload before writing the handler: `api_lookup UNIT_AURA`,
or `api_search` with mode `event` for a name fragment (`COMBAT_LOG`).

## SavedVariables

Declared in the `.toc`, they are `nil` until `ADDON_LOADED` fires for your addon.
Initialise defensively and version your schema:

```lua
function ns:Init()
    MyAddonDB = MyAddonDB or {}
    local db = MyAddonDB
    db.version = db.version or 1
    db.profile = db.profile or { enabled = true, scale = 1.0 }
end
```

Only plain data survives the write — no functions, no frames, no userdata, and
no secret values (scrub first, see `secret-values.md`).

## Taint and secure code

Addon code is *tainted*. Tainted code cannot call protected functions or modify
protected frames while in combat. In this API generation taint is compounded by
secret values — read `secret-values.md`.

- Never overwrite a global Blizzard table or function outright; use
  `hooksecurefunc` to append behaviour.
- Combat-gated work: queue it on `PLAYER_REGEN_DISABLED` /
  `PLAYER_REGEN_ENABLED` rather than failing silently.
- Action bars, targeting and spell casting go through secure templates
  (`SecureActionButtonTemplate`) and attribute-driven state drivers — you cannot
  call them directly from Lua in combat.

## Slash commands

```lua
SLASH_MYADDON1 = "/myaddon"
SLASH_MYADDON2 = "/ma"
SlashCmdList.MYADDON = function(msg)
    ns:HandleCommand(strtrim(msg or ""))
end
```

## Common mistakes

- Writing an API name from memory instead of looking it up. Blizzard moved most
  globals into `C_*` namespaces and the return shapes changed with them — many
  old flat APIs now return a single struct.
- Treating a `MayReturnNothing` function as always returning a value.
- Doing arithmetic on a value that may be secret.
- Registering for a broad event when a unit-filtered registration exists.
- Assuming a structure field is present; check `Nilable` in the index.
