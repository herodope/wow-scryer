# WoW Forever addon rules (shared)

Target: WoW Forever (game type `camelot`, client 1.60.x, Lua 5.1, Midnight-era
API). Tools named here are the `scryer` MCP server's. Paths and commands are
in `.claude/CLAUDE.md`; never guess one.

## Feature workflow

For every new feature or behaviour change (subagents follow their own
instructions). Put the steps in your task list; 2 and 3 can run in parallel.

1. **Scope** in one or two lines: what it does, its setting (default OFF),
   the existing module to copy. Ask first if an ambiguity changes the design.
2. **API sheet:** `wow-api-researcher`. Anything under "Not available": stop,
   tell the user what is missing and the documented alternative.
3. **Game data:** `wow-data` for every ID and value. Never from memory.
4. **Secret plan:** a display path (`code_rules "displaying secret data"`) for
   every value the sheet marks as possibly secret, one line each.
5. **Specs:** `wow-test-writer` with the feature, sheet and secret plan.
6. **Implement.** Nothing is created, registered or hooked until the setting
   is enabled; disabling undoes it all. Fix each hook report before the next edit.
7. **Run specs** if `busted` is installed; else "specs written, not run".
8. **Review:** `wow-reviewer`; fix Critical, High and Medium, run it again.
   After three rounds, give the user what is still above Low.
9. **Record** newly verified facts (section 6).
10. **Hand off:** files changed, reviewer result, spec status, in-game checks
    from wow-test-writer, open items, in the fixed words at the end of
    `code_rules checklist`. Propose a commit message; commit only when asked.

Small change (no new API, event, setting or frame): skip 1-5 and 9, still
`api_lookup` and `secret_check` what you touch. Questions need no workflow,
but APIs are still looked up.

## 1. Look up every API, never from memory

`api_lookup` every API, event, struct, enum, template and global before
writing it (`kind=type` structs, `kind=fx` FrameXML; `api_search` for a
concept). Status `none`: it does not exist in this build; say so, never
substitute. Name the source of supplemental (unofficial) hits. Never write
`LEGACY` records.

Libraries the addon embeds (in `Libs/`, `libs/` or `Lib/`: LibStub, Ace3
and the like) are not in the index, so `none` for one of their names means
only that it is not a client API. Verify a library call against that
library's source in the addon: Grep its folder for the definition and cite
it as library source, file:line. A name in neither the index nor an
embedded library does not exist for this addon. The globals of the core
libraries in Scryer's catalog (`LibStub`, `ChatThrottleLib`) are declared
for luacheck automatically when the library sits in a library folder
(`scryer api libraries <addon>` lists what it found). A global from any
other library goes under `## Intentional globals` with the reason `library`.

## 2. FrameXML

Grep the UI source for the definition and a real call site of every FrameXML
function, mixin or template; copy Blizzard's usage.

## 3. Code rules

`code_rules <topic>` before writing code (no topic: the headings).
`code_rules checklist` is what wow-reviewer walks; `code_rules house` holds
the user's house rules (this addon, never third-party ones).

Anything the addon shares with other addons uses the common library for it,
so it works with the rest of the user's UI: LibSharedMedia-3.0 for fonts,
textures and sounds, AceComm-3.0 (with ChatThrottleLib) for addon messages,
LibDataBroker-1.1 and LibDBIcon-1.0 for broker data and the minimap button,
AceDB-3.0 for shared profiles. `code_rules libraries` has what each is for,
its API with source lines, and its Forever status; `code_rules "shared
media"` or `code_rules "addon communication"` returns one section. Adding a
library to an addon that has none is a scope decision: name it in step 1.

## 4. Secret values

`secret_check` every API, event and widget method touching auras, cooldowns,
charges, health, power, stats, unit identity, `UnitIsUnit`, threat, casts,
loss of control, totems, encounters or event payloads. `code_rules "practical
rules"` and `"displaying secret data"` are the authority.

## 5. Automatic checks

An edit hook runs luacheck and scan_addon after each `.lua`/`.toc`/`.xml`
edit; the git pre-commit hook runs both before each commit (`addon_lint` on
demand). Fix what they report first. Never silence a warning with a global:
list intentional ones under `## Intentional globals` in `.claude/CLAUDE.md`,
with a reason.

luacheck skips library folders; scan_addon reports their problems as LIB,
which never blocks. Tell the user which library and API (a newer release of
the library may fix it); edit a library's files only when the user asks.

## 6. Record what you learn

A verified fact that holds for every addon (an API quirk, FrameXML
behaviour, an in-game result) goes in Scryer's knowledge base: `kb_search`
first (supersede a fact it contradicts), then `kb_record` with its source
(tool and arguments, file:line, in-game test), build and measured or
source-read. `kb_search` before re-deriving such a fact.

Facts about this addon only (its working FrameXML usage, its own in-game
findings) go in `.claude/rules/patterns-<topic>.md`, one topic per file, each
with its source. Update the file that fits; keep outcomes, not failed
attempts. A coding rule for every addon belongs in Scryer: tell the user.
Start each patterns file with:

```markdown
---
paths: ["**/*.lua", "**/*.xml", "**/*.toc"]
---
```

## 7. Boundaries

Never modify, scan or install into third-party addons. Never edit Scryer,
its data folder or this file (rendered on every install); report problems
instead. Edit this addon through its project folder, not the AddOns junction.
No scratch files or one-off scripts in the addon; tests live under `spec/`.

## 8. Localization

With locale files, add each new display string to every locale in the same
change. Never machine-translate a string matched against game text (chat,
yells, tooltips); without verified text for that locale, say so.
