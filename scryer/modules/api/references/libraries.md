# Libraries (code rules)

The common embedded libraries, what each one is for, and how to use them in
the user's own addons. `code_rules libraries` returns this whole file;
`code_rules <library or topic>` returns the matching sections.

## Why use the common libraries

Prefer these libraries over hand-written code for anything an addon shares
with other addons: media, addon communication, broker displays, the minimap
button and addon compartment, and settings profiles. Users expect a font
picked in one addon to be offered in the next, and a group's addons to share
one chat bandwidth budget. A hand-written equivalent works alone but breaks
that.

LibStub keeps one copy of each library for the whole UI: `NewLibrary` returns
nil when the same or a newer minor version is already loaded
(LibStub.lua:11-19). Every addon that embeds a library therefore talks to the
same instance and sees the same registered media, callbacks and queues. The
copy that runs can be newer than the one an addon ships, so code against the
documented API, never a library's internals.

Library functions are not in Scryer's API index. Verify a library call
against the library's own source in the addon (Grep its folder) and cite
file:line; `api_lookup` stays the authority for the client API the library
calls.

Evidence: source-read from the releases named in each section, downloaded
2026-11-30. Usage counts are from CurseForge dependents pages and GitHub
code search on 2026-11-30 (approximate). "Forever scan" is measured: Scryer's
scan of the library's shipped Lua against the API index for client
1.60.1.71139.

## Contents

1. Why use the common libraries
2. Core libraries at a glance
3. Embedding a library
4. LibStub and CallbackHandler-1.0
5. Shared media: LibSharedMedia-3.0
6. Addon communication: AceComm-3.0 and ChatThrottleLib
7. Serialization and compression: AceSerializer-3.0, LibSerialize, LibDeflate
8. Broker data and minimap button: LibDataBroker-1.1 and LibDBIcon-1.0
9. Addon object, events and timers: AceAddon-3.0, AceEvent-3.0, AceTimer-3.0, AceBucket-3.0, AceHook-3.0
10. Settings: AceDB-3.0, AceDBOptions-3.0, AceConfig-3.0, AceGUI-3.0
11. Slash commands and locales: AceConsole-3.0, AceLocale-3.0
12. Library checklist

## Core libraries at a glance

| Library | Use it for | Used by (CurseForge dependents, approx.) | Forever |
|---|---|---|---|
| LibStub | loading one shared copy of each library | 3,240 | scan clean |
| CallbackHandler-1.0 | the callback registry most libraries expose | 2,460 | scan clean |
| Ace3 (modules below) | addon object, events, timers, hooks, comms, settings, GUI, locales | 3,050 | .toc lists 16001; see sections |
| LibSharedMedia-3.0 | shared fonts, textures, borders, backgrounds, sounds | 2,070 | .toc lists 16001; scan clean |
| LibDBIcon-1.0 | minimap button and addon compartment entry | 3,340 | .toc lists 16001; 12 SECRET leads |
| LibDataBroker-1.1 | data objects that broker displays show | 740 | scan clean |
| LibSerialize, LibDeflate | compact serialization, compression, chat-safe encoding | 3 and 100 (GitHub .pkgmeta: 81 and 122) | scan clean |

Ace3 modules by use (GitHub .pkgmeta files naming them): AceGUI 556,
AceConfig 536, AceDB 534, AceAddon 525, AceEvent 459, AceConsole 454,
AceLocale 345, AceDBOptions 339, AceTimer 240, AceHook 199, AceComm 163,
AceSerializer 157, AceBucket 70.

References:

- Ace3: https://www.wowace.com/projects/ace3 (getting started:
  https://www.wowace.com/projects/ace3/pages/getting-started; source:
  https://github.com/WoWUIDev/Ace3). API pages per module are linked in
  their sections.
- LibStub: https://warcraft.wiki.gg/wiki/LibStub
- CallbackHandler-1.0: https://www.wowace.com/projects/callbackhandler
- LibSharedMedia-3.0: https://www.wowace.com/projects/libsharedmedia-3-0 (API:
  https://www.wowace.com/projects/libsharedmedia-3-0/pages/api-documentation)
- LibDataBroker-1.1: https://github.com/tekkub/libdatabroker-1-1 (field spec:
  https://github.com/tekkub/libdatabroker-1-1/wiki/Data-Specifications)
- LibDBIcon-1.0: https://www.wowace.com/projects/libdbicon-1-0
- LibSerialize: https://github.com/rossnichols/LibSerialize
- LibDeflate: https://github.com/SafeteeWoW/LibDeflate (docs:
  https://safeteewow.github.io/LibDeflate/)

## Embedding a library

- Put each library in its own folder under `Libs/` (for example
  `Libs/LibSharedMedia-3.0/`). Scryer treats `Libs`, `libs` and `Lib` folders
  as library code: luacheck skips them and scan_addon reports their problems
  as LIB, never blocking.
- Load order: LibStub first, then CallbackHandler-1.0, then the libraries,
  then the addon's own files, either listed in the `.toc` or through an
  `embeds.xml` the `.toc` lists. LibSharedMedia's own `.toc` shows the order
  (LibSharedMedia-3.0.toc:14-17).
- The standalone release of a library carries `## LoadOnDemand: 1` in its own
  `.toc` (LibSharedMedia-3.0.toc:2, LibDBIcon-1.0.toc:3). An embedded copy
  loads through the addon's `.toc`, not that one.
- Never edit a library's files. Update a library by replacing its folder
  with a newer release; the user decides when.
- Committing library folders or fetching them at package time through
  `.pkgmeta` externals (BigWigs packager) are both common; ask the user which
  the addon uses.
- Keep each library's license notice: Ace3 `LICENSE.txt`, LibSharedMedia
  LGPL v2.1 (LibSharedMedia-3.0.lua:10), LibSerialize MIT, LibDeflate zlib,
  LibStub public domain (LibStub.lua:2). LibDBIcon's `.toc` says
  "All Rights Reserved" (LibDBIcon-1.0.toc:8).
- Scryer's library catalog (`data/libraries.toml`) holds the core libraries
  (LibStub, CallbackHandler-1.0, the Ace3 modules, LibSharedMedia-3.0,
  LibDataBroker-1.1, LibDBIcon-1.0; not LibSerialize or LibDeflate): their
  folder names, the globals they set (`LibStub`,
  `ChatThrottleLib`), the release that was read and its Forever status. For
  a catalog library in a library folder, the addon's `.luacheckrc` declares
  those globals, scan_addon stops listing them as VERIFY, and LIB findings
  the catalog has reviewed carry the review note. `scryer api libraries
  <addon>` lists the catalog libraries an addon embeds. A global from a
  library outside the catalog goes under `## Intentional globals` with the
  reason `library`.
- A library's load-time cost is paid once for the whole UI, but an addon that
  is the only one embedding it pays it alone. Name what a library creates at
  load when proposing it (for example AceComm's frame and CHAT_MSG_ADDON
  registration, AceAddon's ADDON_LOADED/PLAYER_LOGIN frame).

## LibStub and CallbackHandler-1.0

LibStub (minor 2, Ace3 copy):

- `LibStub("Name-1.0")` or `LibStub:GetLibrary("Name-1.0", silent)` returns
  the library and its minor; it raises an error when the library is not
  loaded unless `silent` is true (LibStub.lua:21-29).
- `LibStub:NewLibrary(major, minor)` is for library authors: it returns nil
  when an equal or newer minor is loaded (LibStub.lua:11-19).

CallbackHandler-1.0 (minor 8): `CallbackHandler.New(target, RegisterName,
UnregisterName, UnregisterAllName)` adds a callback registry; the names
default to `RegisterCallback`, `UnregisterCallback` and
`UnregisterAllCallbacks` (CallbackHandler-1.0.lua:32-35), and the library
fires with `registry:Fire(event, ...)` (line 49). LibSharedMedia, LibDataBroker
and AceComm expose their events this way, so an addon listens with
`lib.RegisterCallback(self, "Event", handler)` and stops with
`lib.UnregisterCallback(self, "Event")`.

## Shared media: LibSharedMedia-3.0

Use it for every user-selectable font, statusbar texture, background, border
and sound, and to offer the addon's own media to other addons. Release
3.0-184 (X-Date 2026-10-21, MINOR 12000005). Forever: the `.toc` lists
Interface 16001; scan clean. API:
https://www.wowace.com/projects/libsharedmedia-3-0/pages/api-documentation

- Media types: `background`, `border`, `font`, `statusbar`, `sound`, also as
  `LSM.MediaType.FONT` and so on (LibSharedMedia-3.0.lua:54-58).
- `LSM:Register(mediatype, key, data, langmask)` returns true, or false when
  the key is already registered (first registration wins) or the file is
  rejected. It rejects files `C_UIFileAsset.IsKnownFile` does not know, paths
  that do not start with `Interface`, and sounds that are not `.ogg` or
  `.mp3`; a rejected file is reported through the error handler, not raised
  (LibSharedMedia-3.0.lua:242-292). On a non-western client a font registers
  only with a `langmask` that covers that locale (lines 256-259).
  `C_UIFileAsset.IsKnownFile` exists in Forever 1.60.1.71139.
- `LSM:Fetch(mediatype, key, noDefault)` returns the file for a key, the
  global override when one is set, or the type's default unless `noDefault`
  (lines 295-300). `LSM:List(mediatype)` returns the sorted keys for a
  dropdown (lines 310-318); `LSM:HashTable(mediatype)` the key-to-file table;
  `LSM:IsValid(mediatype, key)` checks a key.
- Save the key (the media name) in SavedVariables, never the file path, and
  `Fetch` it when applying. The user's choice then follows media that other
  addons register, and falls back to the default if that addon is removed.
- Other addons can register media after this addon applied its settings.
  Listen for `LibSharedMedia_Registered` (fired with mediatype and key, line
  290) and re-apply when the saved key appears. `LibSharedMedia_SetGlobal`
  fires when a global override changes (line 329).
- Register the addon's own media at load, before other addons build their
  dropdowns, under keys that name the addon.
- For an AceConfig options panel, AceGUI-3.0-SharedMediaWidgets adds media
  dropdowns (480 CurseForge dependents; not source-read here).

## Addon communication: AceComm-3.0 and ChatThrottleLib

Use AceComm for every addon-to-addon message (group sync, version checks,
sharing settings or strings), never raw `C_ChatInfo.SendAddonMessage`
bursts. Use Ace3 r1403 or later: r1377 updated ChatThrottleLib for 12.0 and
r1403 fixed its errors from secret values during chat lockdown (Ace3
changelog). Read here: AceComm MINOR 14, ChatThrottleLib v32 (repository
2026-11-26).
API: https://www.wowace.com/projects/ace3/pages/api/ace-comm-3-0

Client API (index 1.60.1.71139, source-read):

- `C_ChatInfo.SendAddonMessage(prefix, message, chatType?, target?)` returns
  a `SendAddonMessageResult`: Success 0, InvalidPrefix 1, InvalidMessage 2,
  AddonMessageThrottle 3, InvalidChatType 4, NotInGroup 5, TargetRequired 6,
  InvalidChannel 7, ChannelThrottle 8, GeneralError 9, NotInGuild 10,
  AddOnMessageLockdown 11, TargetOffline 12. Its `SecretArguments` is
  `NotAllowed`: scrub secret values before building a message.
- `C_ChatInfo.RegisterAddonMessagePrefix(prefix)` returns Success,
  DuplicatePrefix, InvalidPrefix or MaxPrefixes.
- `C_ChatInfo.InChatMessagingLockdown()` is true while chat messaging
  security restrictions are in effect. `C_ChatInfo.AreOutgoingAddonChatMessagesRestricted()`
  is a per-realm setting; receiving is controlled separately.
- When lockdown applies on Forever (instances, combat) is NOT MEASURED.

AceComm (source-read):

- `RegisterComm(prefix, method)` registers the client prefix for you;
  prefixes are limited to 16 characters; the default handler is
  `OnCommReceived(prefix, message, distribution, sender)` (AceComm-3.0.lua:56-71).
  Use one prefix per addon. Register on enable; `UnregisterAllComm` on
  disable (AceComm also does it in `OnEmbedDisable`, line 294).
- `SendCommMessage(prefix, text, distribution, target, prio, callbackFn,
  callbackArg)`: text of any length; AceComm splits it into 255-byte parts
  and rebuilds it on the receiving side (lines 83-137, 164-220). `prio` is
  `"BULK"`, `"NORMAL"` (default) or `"ALERT"`; every part of one message
  uses the same priority so parts arrive in order (line 84). Text must not
  contain `"\000"` (line 77).
- The sender name arrives through `Ambiguate(sender, "none")` (line 244).
  Everything received comes from other players: validate it before use.
- At load AceComm creates the frame `AceComm30Frame` and registers
  `CHAT_MSG_ADDON` (lines 267-270), once for all addons.

ChatThrottleLib (bundled in AceComm-3.0, source-read):

- One queue for every addon in the UI; the newest loaded version wins
  (ChatThrottleLib.lua:26-31). It budgets 800 characters per second with a
  4000-character burst (lines 60-63) and gives the three priorities equal
  shares when busy (lines 7-9).
- It hooks `C_ChatInfo.SendAddonMessage`, `SendAddonMessageLogged`,
  `SendChatMessage` and `C_BattleNet.SendGameData` to count traffic sent
  around it (lines 236-267), skipping secret values (lines 282, 292).
- A send that returns AddonMessageThrottle is retried. Any other failed
  result, including AddOnMessageLockdown and NotInGroup, drops that message;
  the only report is the callback, called with the send result
  (ChatThrottleLib.lua:401-430, AceComm-3.0.lua:99-103).

Forever rules for comms:

- Before sending, return early when `C_ChatInfo.InChatMessagingLockdown()`
  is true, and pass a `callbackFn` when delivery matters, so a dropped
  message is noticed instead of lost silently.
- Forever scan of AceComm-3.0 + ChatThrottleLib: no real findings. It reports
  one MOVED, `RegisterAddonMessagePrefix` in the fallback branch behind
  `if C_ChatInfo` (AceComm-3.0.lua:63), which never runs on Forever. In an
  addon that embeds AceComm it shows as one LIB finding.

## Serialization and compression: AceSerializer-3.0, LibSerialize, LibDeflate

Use these to send tables over AceComm and for import/export strings that
users paste. Forever scan: all three clean.

- The usual pipeline (LibSerialize.lua:56-83): `LibSerialize:Serialize(data)`,
  then `LibDeflate:CompressDeflate(serialized)`, then
  `LibDeflate:EncodeForWoWAddonChannel(compressed)`, then
  `SendCommMessage`. On receipt reverse it and stop at the first step that
  fails: `DecodeForWoWAddonChannel` and `DecompressDeflate` return nil, and
  `LibSerialize:Deserialize` returns `success, data`.
- `EncodeForWoWAddonChannel` guarantees no `"\000"` in the result
  (LibDeflate.lua:3064-3079). For text users copy, use
  `LibDeflate:EncodeForPrint` / `DecodeForPrint` (lines 3311, 3365);
  `EncodeForWoWChatChannel` is for chat channels (line 3134).
- LibSerialize (MINOR 7) handles nil, numbers, booleans, strings and tables
  of these (LibSerialize.lua:39-40); `SerializeEx(opts, ...)` takes options.
  Its async mode needs a per-frame driver; the README example uses
  `OnUpdate` (lines 101-121), which code rule 3 forbids: that is an
  exception the user decides (code rule 10). Source:
  https://github.com/rossnichols/LibSerialize
- AceSerializer-3.0 (MINOR 5): `Serialize(...)` and `Deserialize(str)`
  returning `success, ...` (AceSerializer-3.0.lua:122, 246). It ships with
  Ace3. API: https://www.wowace.com/projects/ace3/pages/api/ace-serializer-3-0
- LibSerialize's README says output size depends on the data set; compare
  on real data before choosing (lines 49-51).
- LibDeflate's last release is 1.0.2 (repository last changed 2021-05-05);
  it is plain Lua and calls no client API.

## Broker data and minimap button: LibDataBroker-1.1 and LibDBIcon-1.0

Use LibDataBroker for a launcher or data feed that any broker display can
show, and LibDBIcon for a minimap button and an addon compartment entry built
from the same object. LibDBIcon v12.1.2; LibDataBroker minor 4. Forever:
LibDBIcon's `.toc` lists 16001; LibDataBroker scan clean; LibDBIcon has 12
SECRET leads on its own button geometry and vertex colours (scanner
heuristics, not confirmed).

- `LDB:NewDataObject(name, fields)` returns the object, or nil when the name
  is taken (LibDataBroker-1.1.lua:36-51). Setting a field on the object fires
  `LibDataBroker_AttributeChanged` callbacks so displays update (lines
  22-32). Field spec (type, text, icon, OnClick, OnTooltipShow and others):
  https://github.com/tekkub/libdatabroker-1-1/wiki/Data-Specifications
- LibDBIcon reads the object's `icon`, `iconCoords`, `iconR/G/B`, `OnClick`,
  `OnTooltipShow`, `OnEnter` and `OnLeave` (LibDBIcon-1.0.lua:79-128, 178,
  242, 275-277).
- `LibDBIcon:Register(name, dataObject, db, customCompartmentIcon)` (line
  363). `db` is a table in the addon's SavedVariables; LibDBIcon writes
  `minimapPos` and reads `hide` and `showInCompartment` there (lines 203,
  305, 312). Then `Show`, `Hide`, `Lock`, `Unlock`, `Refresh`, and
  `AddButtonToCompartment` / `RemoveButtonFromCompartment` (lines 369-676).
- The compartment is `AddonCompartmentFrame`, which Forever's FrameXML has
  (Blizzard_Minimap/Camelot/AddonCompartment.xml:3, supplemental record).
- Default the icon per code rule 2: a new minimap button is a visible change,
  so `hide` starts true unless the user asks otherwise.

## Addon object, events and timers: AceAddon-3.0, AceEvent-3.0, AceTimer-3.0, AceBucket-3.0, AceHook-3.0

- AceAddon-3.0 (MINOR 13): `LibStub("AceAddon-3.0"):NewAddon(name, "AceEvent-3.0", ...)`
  creates the addon object and embeds the named libraries
  (AceAddon-3.0.lua:101). It calls `OnInitialize` after ADDON_LOADED and
  `OnEnable` at PLAYER_LOGIN (lines 5-6, 487-523), for every addon, so a
  feature behind a setting still starts only from its own Enable (code
  rule 1). Modules: `addon:NewModule(name, ...)` and `addon:GetModule(name)`
  (lines 197-219). API: https://www.wowace.com/projects/ace3/pages/api/ace-addon-3-0
- AceEvent-3.0 (MINOR 4): `RegisterEvent`, `UnregisterEvent`,
  `UnregisterAllEvents`, and addon-to-addon messages inside one UI with
  `RegisterMessage`, `SendMessage`, `UnregisterMessage` (AceEvent-3.0.lua:28-54).
  Events still need `api_lookup`. API:
  https://www.wowace.com/projects/ace3/pages/api/ace-event-3-0
- AceTimer-3.0 (MINOR 17): `ScheduleTimer`, `ScheduleRepeatingTimer`,
  `CancelTimer`, `CancelAllTimers`, `TimeLeft` (AceTimer-3.0.lua:94-172),
  built on `C_Timer.After` (line 30). Code rule 3 still applies: a repeating
  timer is polling. API: https://www.wowace.com/projects/ace3/pages/api/ace-timer-3-0
- AceBucket-3.0 (MINOR 4): `RegisterBucketEvent(event, interval, callback)`
  collects a burst of events into one call (AceBucket-3.0.lua:180-225); it
  is a time gate, so code rule 3's "mark dirty, do the work once" applies
  first. API: https://www.wowace.com/projects/ace3/pages/api/ace-bucket-3-0
- AceHook-3.0: `SecureHook` and `SecureHookScript` (post-hooks, safe for
  Blizzard code), `Hook`, `RawHook`, `HookScript`, `RawHookScript`,
  `Unhook`, `UnhookAll`, `IsHooked` (AceHook-3.0.lua:273-492). Raw hooks
  replace a function and can spread taint (code rule 4): use them only on
  the addon's own or non-secure code. API:
  https://www.wowace.com/projects/ace3/pages/api/ace-hook-3-0

## Settings: AceDB-3.0, AceDBOptions-3.0, AceConfig-3.0, AceGUI-3.0

Use these when an addon wants profiles users can share between characters,
and an options panel built from one table.

- AceDB-3.0: `LibStub("AceDB-3.0"):New("MyAddonDB", defaults, true)`
  (AceDB-3.0.lua:806); profiles with `SetProfile`, `CopyProfile`,
  `ResetProfile` and `RegisterDefaults` (lines 453-669). Every new setting
  in `defaults` is off (code rule 2). API:
  https://www.wowace.com/projects/ace3/pages/api/ace-db-3-0
- AceDBOptions-3.0: `GetOptionsTable(db)` returns a ready-made profiles
  section for an options table (AceDBOptions-3.0.lua:461).
- AceConfig-3.0: `RegisterOptionsTable(appName, options, slashcmd)`
  (AceConfig-3.0.lua:45); AceConfigDialog-3.0 `Open`, `Close`,
  `AddToBlizOptions` (AceConfigDialog-3.0.lua:1827-2006). Ace3 r1390
  changelog: AddToBlizOptions keeps the category ID in 12.0, and addons must
  store its second return value and pass it to `Settings.OpenToCategory`.
  Options table format:
  https://www.wowace.com/projects/ace3/pages/ace-config-3-0-options-tables;
  dialog API: https://www.wowace.com/projects/ace3/pages/api/ace-config-dialog-3-0
- AceGUI-3.0: `Create(widgetType)` and `Release(widget)` from a widget pool
  (AceGUI-3.0.lua:138-172). Release every widget it creates. API:
  https://www.wowace.com/projects/ace3/pages/api/ace-gui-3-0
- An addon that already has its own options rows keeps them (code rule 8,
  house rules): moving to AceConfig is the user's decision.

## Slash commands and locales: AceConsole-3.0, AceLocale-3.0

- AceConsole-3.0 (MINOR 7): `RegisterChatCommand(command, func, persist)`,
  `UnregisterChatCommand`, `Print`, `Printf`, `GetArgs(str, numargs,
  startpos)` (AceConsole-3.0.lua:50-140). API:
  https://www.wowace.com/projects/ace3/pages/api/ace-console-3-0
- AceLocale-3.0 (MINOR 6): `NewLocale(application, locale, isDefault,
  silent)` in each locale file and `GetLocale(application)` in code
  (AceLocale-3.0.lua:89-128). Every new string goes into every locale file
  in the same change. API:
  https://www.wowace.com/projects/ace3/pages/api/ace-locale-3-0

## Library checklist

- [ ] A feature that shares media, comms, broker data, a minimap button or
      profiles with other addons uses the library above, not new code
- [ ] Libraries under `Libs/`, loaded before the addon's own files, license
      notices kept; globals of libraries outside the catalog listed under
      `## Intentional globals`
- [ ] Every library call checked against the library's source (file:line);
      every client API the addon calls checked with `api_lookup`
- [ ] Media: keys saved, not paths; `Fetch` at use; re-apply on
      `LibSharedMedia_Registered`
- [ ] Comms: one prefix; lockdown checked before sending; a callback where
      delivery matters; received data validated; no secret values sent
- [ ] scan_addon LIB findings reported to the user, library files untouched
