# addon module

Tooling for writing the user's own WoW Forever addons in Claude Code: a
project scaffold, per-addon rules, agents, hooks and settings, lint, and
junctions into the client's AddOns folder. Requires the api module (scan,
API index for the luacheck globals).

## Config

| scryer.toml key | Used for |
|---|---|
| `projects_root` | where `scryer addon new` creates projects (`<projects_root>/<Name>`) |
| `client` | the AddOns folder junctions go into (auto-detected when unset) |
| `interface` | the `## Interface` number; derived from the client version when unset |
| `luacheck` | lint; without it lint runs scan_addon only and says so |
| `python` | the interpreter the hooks run on |

The registry of the user's addons is `data_root/addons.json`, written by
Scryer: each addon's project path, its junction, and what the last install
wrote into its settings (so the next install replaces it). `scryer.toml`
stays hand-edited.

## Tools

| Tool | Does |
|---|---|
| `addon_lint` | luacheck + scan_addon on a project folder or registered name; blocking: any luacheck warning and MISSING/MOVED/EVENT/STYLE; LIB findings (in embedded library folders) are reported, never blocking; also validates literal spell/item IDs through the data module (leads). Read-only: luacheck runs with a `.luacheckrc` generated for the run in a temp file, never with one found in the folder |
| `addon_new` | `scryer addon new` as a tool (writes files, the client AddOns folder) |
| `addon_install` | `scryer addon install` as a tool, limited to a registered addon or a folder directly under `projects_root`; any other folder is installed from the CLI |

## CLI

```
scryer addon new <Name> [--notes TEXT] [--author NAME] [--no-link]
scryer addon install <path>        # (re)install into an existing project; registers it
scryer addon remove <Name> [--delete]
scryer addon update [--dry-run]    # ## Interface of every addon, then re-install each
scryer addon relink                # after changing client: junctions into the new AddOns folder
scryer addon lint <path|Name> [--json] [--no-house]
scryer addon list
scryer addon luacheckrc <path>
```

`new` creates `<Name>.toc`, `Core.lua` and `.gitignore` from
`templates/addon/`, runs `git init -b main`, installs, commits (the
pre-commit hook runs on that commit) and junctions the project into the
AddOns folder. It refuses when the project folder or the AddOns name exists.
`remove` removes only a junction that points at the project; a real folder of
that name (a third-party addon) is never touched. `--delete` deletes the
project only when the name is registered (`scryer addon list`), its folder is
a direct child of `projects_root`, and that folder still holds a `.toc`. Any
other folder, including a sibling project under `projects_root`, is refused;
a refused delete changes nothing, junction and registry entry included.

## What install writes into an addon

Each addon gets its own copy of the rules, agents, settings and
`.luacheckrc`, rendered with that addon's paths, instead of importing shared
files from the Scryer clone. Rules files inside the project load every
session, headless included, with no import approval prompt, and the per-addon
Edit deny rules can name that addon's protected folders. Every copy comes from
one template, and `scryer addon update` re-renders all of them, so the copies
do not drift.

Everything except `AGENTS.md` holds machine paths and is git-ignored by the
template's `.gitignore`:

- `.luacheckrc`: Lua 5.1 + the index's globals (Blizzard functions, `Enum`,
  `Constants`, FrameXML globals except LEGACY records, `known_globals.txt`;
  39,466 names at 1.60.1.71139); writable globals are the `.toc`
  SavedVariables, `## Intentional globals` in `.claude/CLAUDE.md`, and
  `SlashCmdList`. The globals of the catalog libraries the addon embeds in a
  library folder (`LibStub`, `ChatThrottleLib`; the api module's library
  catalog) are read_globals. Library folders (`Libs`, `libs`, `Lib`, at any
  depth; the list scan_addon uses) and `spec/` are excluded. Only Lua identifiers are
  written: luacheck runs the file as
  Lua, so a SavedVariables entry that is not an identifier is left out (install
  says so). The file is for editors; Scryer's own lint generates a fresh copy
  for each run and never runs this one. It is regenerated on every install, so
  hand edits are lost: add globals under `## Intentional globals` instead.
- `.claude/CLAUDE.md`: a managed block between `<!-- scryer:begin/end -->`
  (rules pointer, addon facts, resolved paths, commands), regenerated each
  install; everything outside it, including `## Intentional globals`, is the
  user's. Values from the `.toc` (`## Notes`, `## Interface`, file names) are
  quoted as one capped line in a code span, without backticks or angle
  brackets, because the file loads as instructions every session. Install
  refuses a folder name outside letters, digits, `_ ! . + -` and spaces.
- `.claude/settings.json`: the PostToolUse hook, `additionalDirectories` (UI
  source, client AddOns), allow rules (Scryer's read-only MCP tools of active
  modules, `scryer addon lint`, luacheck, read-only git) and Edit deny rules
  (client AddOns, the Scryer checkout, `data_root`).
  The user's own keys stay; the previous install's entries are replaced.
- `.claude/rules/wow-rules.md`: `templates/wow-rules.md` (rules and the
  feature workflow), rewritten each install. The rules and agents verify a
  call into an embedded library (`Libs/`, `libs/`, `Lib/`) against that
  library's source, since libraries are not in the API index, and leave a
  library's files alone unless the user asks. Rules files load every session,
  headless included, without the approval an `@`-import from outside the
  project needs.
- `.claude/agents/`: `wow-api-researcher` (sonnet), `wow-reviewer`,
  `wow-test-writer` (sonnet, writes under `spec/` only, guarded by
  `hooks/guard_spec_only.py`), `wow-data` (haiku). Each lists the Scryer MCP
  tools it may call. Allow rules and agent tool lists name each tool twice,
  `mcp__scryer__<tool>` and `mcp__plugin_scryer_scryer__<tool>`, so they
  match a registered server and the plugin alike.
- `AGENTS.md` (root, committed): a managed block for non-Claude agents with
  no machine paths.
- `.git/hooks/pre-commit`: luacheck + scan_addon before each commit, unless
  another tool's pre-commit hook is there. With a global `core.hooksPath`,
  git runs it only if the global hooks chain to the repository's own hook.

It never writes a root `CLAUDE.md` and never registers an MCP server: the
`scryer` server must be available to Claude Code in the addon project (the
`scryer` plugin, enabled at user scope, or a registered server). Without it
the agents and rules have no tools to call; the hooks still run.

Claude Code applies the project's `permissions.allow` rules only once the
folder's workspace trust prompt has been accepted. Open a new addon project
interactively with `claude` once and accept it; before that, `claude -p` in
the folder denies every Scryer tool call, the agents' included (measured).

## Hooks

| Hook | Runs | Blocks on |
|---|---|---|
| `hooks/post_edit.py` (PostToolUse, Edit/Write/MultiEdit) | luacheck on the edited `.lua`, scan_addon on the addon (no NIL); regenerates `.luacheckrc` after a `.toc` edit | any luacheck warning, MISSING/MOVED/EVENT/STYLE: exit 2 with a 30-line report |
| `hooks/pre_commit.py` (git) | luacheck and scan_addon on the whole working tree | the same: exit 1 |
| `hooks/guard_spec_only.py` (wow-test-writer PreToolUse) | writes only under `spec/`; Bash/PowerShell only `lua <spec file>`, `busted` with an option allowlist and spec paths, which/where, read-only git, one command per call | anything else, including `lua -e` and busted options that load code (`--helper`, `--lpath`, `-e`, `--lua`): exit 2 |

Each check times out after 20 s and is then reported as NOT checked, never
passed. A scan that finds no `.lua` file outside library folders reports
`not run`, never passed. An internal error in a hook prints one line and lets the edit or
commit through. The pre-commit hook lints the working tree, not the staged
snapshot. scan_addon in the hooks applies the profile's house rules.

## scryer sync

`scryer sync` step 5 calls this module's `sync(ctx, version)`: it
warns when the configured `interface` differs from the number the new client
version derives (check in game, then set it in `scryer.toml`), sets every
addon's `## Interface` to the configured number, re-installs each addon (the
UI source path moves with the index build) and lints each one.
