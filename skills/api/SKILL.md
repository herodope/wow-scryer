---
name: api
description: WoW Forever addon and UI API work with Scryer's api tools. Use for any WoW addon, .toc, FrameXML, C_* API, event, taint, secret value or SavedVariables question, for embedded libraries (Ace3, AceComm, LibSharedMedia, LibDataBroker, LibDBIcon, LibStub), and for scanning or porting an addon. Look every API up; never answer from memory.
---

# WoW UI API (Scryer)

Never write a WoW API call you have not looked up. The API moved most globals
into `C_*` namespaces, changed return shapes and added secret values; memory
of older clients is wrong here.

| You have | Call |
|---|---|
| An exact name (function, event, struct, handler, global) | `api_lookup name` |
| A struct or enum from a signature (`SpellInfo`, `AuraData`) | `api_lookup name kind=type` |
| A mixin, template, named frame, FrameXML helper | `api_lookup name kind=fx` |
| A concept, no name | `api_search "two or three words"`, then `api_lookup` |
| A namespace or system to list | `api_search C_Spell mode=ns` |
| An event name fragment | `api_search UNIT_SPELLCAST mode=event` |
| Anything touching auras, cooldowns, health, power, stats, identity, threat, casts, loss of control, event payloads | `secret_check [names]` |
| A rule question (lifecycle, taint, Lua 5.1, timers, display of secrets) | `code_rules "topic"` |
| Shared media, addon messages, broker/minimap button, profiles, or any embedded library | `code_rules libraries` (or `"shared media"`, `"addon communication"`) |
| Addon code on disk | `scan_addon path` (`house_rules=false` for a third-party addon) |

Reading results:

- `status none`: the name does not exist in this build. Say so; do not
  substitute a similar name. Libraries an addon embeds (LibStub, Ace3, in
  `Libs/`) are not indexed: verify their functions in the library's source
  in the addon.
- `status supplemental_only` (`verified: unverified`): found only in FrameXML,
  Ketho or wiki data. Say it is unofficial, name the source, and verify in
  game before relying on it. `LEGACY` records are replaced APIs: never write
  them.
- `build` is the client build the index describes; `doctor` flags an index
  older than the client.

Libraries: for anything an addon shares with other addons, use the common
library so it works with the rest of the UI: LibSharedMedia-3.0 for fonts,
textures and sounds; AceComm-3.0 (it sends through ChatThrottleLib, the
shared bandwidth queue) for addon messages; LibDataBroker-1.1 and
LibDBIcon-1.0 for broker data and the minimap button; AceDB-3.0 for profiles.
`code_rules libraries` gives each library's use, API with source lines and
Forever status.

Workflow for code:

1. `code_rules` for the topic (and `code_rules house` for the user's own addon).
2. `api_lookup` every API; resolve unfamiliar types with `kind=type`.
3. `secret_check` every API, event and widget method on the list above, and
   pick a display path before writing code (`code_rules "displaying secret data"`).
4. Write the code, re-check each call, then `scan_addon` it and fix MISSING,
   MOVED, EVENT and STYLE first, then SECRET, then NIL. LIB findings are in
   an embedded library: report them, never block on them.
5. Report in the fixed words: "API index-verified", "supplemental,
   unverified", "scan_addon clean on <files>", and "in-game verified" only
   when the user confirms it in the client.
