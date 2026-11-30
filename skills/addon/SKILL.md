---
name: addon
description: Creating and maintaining the user's own WoW Forever addon projects with Scryer. Use for "make a new addon", setting up rules/agents/hooks in an addon, adding or embedding libraries (Ace3, LibSharedMedia, AceComm, LibDBIcon) in an addon, linting an addon before a commit, the addon's .luacheckrc or intentional globals, and moving addons to a new client folder.
---

# Addon projects (Scryer)

| You want | Call |
|---|---|
| A new addon project (folder, git, rules, junction) | `addon_new` (only when the user asks) |
| Scryer's rules, agents and hooks in an existing project | `addon_install` |
| luacheck + scan before committing | `addon_lint` |
| API facts, secret checks, code rules | `api_lookup`, `secret_check`, `code_rules` |

- Work in the project folder, never through the AddOns junction.
- `addon_lint` blocking findings (luacheck warnings, MISSING/MOVED/EVENT/STYLE)
  are fixed before a commit; SECRET, ID and NIL are leads to confirm. LIB
  findings are in an embedded library (`Libs/`): tell the user which library;
  edit its files only when the user asks.
- A new global goes under `## Intentional globals` in `.claude/CLAUDE.md`
  with a reason, then `addon_install` regenerates `.luacheckrc`.
- Shared features use the common libraries (LibSharedMedia-3.0 for media,
  AceComm-3.0 for addon messages, LibDataBroker-1.1/LibDBIcon-1.0 for the
  minimap button, AceDB-3.0 for profiles); embed them under `Libs/`. Their
  globals (`LibStub`, `ChatThrottleLib`) are declared for luacheck from
  Scryer's library catalog; a global from another library goes under
  `## Intentional globals` (reason `library`). How to embed and use each:
  `code_rules libraries`.
- Never install into, lint with house rules or edit a third-party addon
  (`house_rules=false` to lint one). `addon_install` accepts only a registered
  addon or a folder directly under `projects_root`; for another folder of the
  user's own, the user runs `scryer addon install <path>`.
- The user runs the rest from the CLI: `scryer addon remove|update|relink|list`.
  After the client folder moves: set `client` in scryer.toml, then
  `scryer addon relink`.
