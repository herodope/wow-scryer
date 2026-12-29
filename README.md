<p align="center">
  <img src="docs/assets/icon.png" alt="Scryer" width="128">
</p>

# Scryer

Scryer is a locally installed toolkit that makes Claude a grounded assistant
for World of Warcraft: Forever. Claude looks answers up in Blizzard's API docs,
your own client's data, your addons' saved data, your combat logs and a local
gear sim, instead of answering from memory of other WoW versions.

One MCP server (`scryer`) with 48 tools in nine modules, seven skills, and the
`scryer` command line. Windows only. It runs in Claude Code and Claude Desktop,
and any other MCP client can launch the server.

**Contents:** [What it can do](#what-it-can-do) ·
[Skills](#skills) ·
[Gear sim specs](#gear-sim-specs) ·
[How it fits together](#how-it-fits-together) ·
[Requirements](#requirements) ·
[Install](#install) ·
[Data and privacy](#data-and-privacy) ·
[Tools](#tools) ·
[Command line](#command-line) ·
[Claude Code vs Claude Desktop](#claude-code-vs-claude-desktop) ·
[Other agents](#other-agents) ·
[Documentation](#documentation)

## What it can do

**Write addons**

- exact API answers from Blizzard's docs and FrameXML, with the secret-value
  rules for each function, event and widget method
- a static scan that finds API calls and events the build does not have
- new addon projects with git, rules, agents, an edit hook and a pre-commit
  check already set up, linked into your AddOns folder
- a knowledge base of facts you verified, shared by all your addons

**Read game data**

- spells, items, NPCs, quests, maps, areas and factions by ID or name, from
  your **own** extraction of your client
- read-only SQL over the client tables, with foreign keys, decoded enums and
  the query rules each statement touches (array columns, unverified fields,
  hotfixed versus shipped rows)
- what changed between two builds, in a hotfix wave, or for one record across
  every build you kept
- one command (`scryer sync`) to update the extraction after a patch, and
  copies of the client's hotfix cache, compared copy to copy

**Play**

- your characters' gear, bags, bank, gold, talents and professions, from the
  ScryerSnapshot addon that ships with Scryer or the WowSimsExporter addon
- gear sims on [wowsims/forever](https://www.wowsims.com/forever/), built from
  source on your machine: stat weights, item comparisons, your next upgrades,
  full gear optimization
- your own combat log files: damage, healing, damage taken, casts and deaths
  per fight, without an API client
- [Warcraft Logs](https://www.warcraftlogs.com) reports through its API with
  your own API client: fights, tables, events, percentiles, rankings,
  characters and guilds
- your logged DPS in a fight next to a sim of the gear and talents you had in
  it, your casts against the sim's rotation, and, from a local combat log, how
  much of the gap missing buffs explain
- auction prices from the auction addons you run (Naowh Forever's Market,
  Auctionator, aux, TSM's desktop app data), kept as one price history

Every answer names its source and the build or sim version it describes, and
says whether it was measured, read from source or simulated. Something nobody
checked is reported as NOT MEASURED, never as zero.

## Skills

A skill tells Claude when to use which tools and how to read their results.
Claude picks one from your question; in Claude Code you can also call it by
name, such as `/scryer:sim`.

| Skill | Covers | Ask, for example |
|---|---|---|
| `scryer:api` | API, event, FrameXML, taint, secret-value and SavedVariables questions; embedded libraries (Ace3, LibSharedMedia, LibDBIcon and others); scanning or porting an addon | "Which API gives a spell's cooldown, and can it be secret in combat?" |
| `scryer:addon` | creating and maintaining your addon projects: rules, agents and hooks, libraries, lint, intentional globals, moving to a new client folder | "Make a new addon called MyBars" |
| `scryer:data` | spells, items, NPCs, quests, maps, areas and factions; IDs; a record's history; SQL over the client tables | "Which trinkets have an on-use haste effect?" |
| `scryer:patches` | builds, hotfixes and downtimes: what changed, whether a build is extracted, how to update the extraction | "What did last night's hotfix change?" |
| `scryer:market` | auction prices, price history, what moved, vendor or auction | "What does Runecloth sell for, and is it rising?" |
| `scryer:sim` | best in slot, stat weights, item comparisons, next upgrades, AoE weights, your own character | "What should I farm in Scholomance?" |
| `scryer:logs` | Warcraft Logs links, your own combat logs, wipes, deaths, uptimes, parses, rankings, guilds, logged DPS against the sim | "Why did we wipe on the last pull?" |

The characters and kb modules have no skill of their own. The server's
instructions tell Claude when to use them, and the sim skill starts from your
character when you ask about your own gear.

## Gear sim specs

Each spec is one build with upstream's rotation. Other builds of a listed class
are not configured.

| Spec | Build simmed |
|---|---|
| `prot_paladin` (default) | Protection Paladin, one-hander and shield; ranks by threat, and can optimize damage taken |
| `ret_paladin` | Retribution Paladin, Unsealed Wrath |
| `fury_warrior` | Fury Warrior, dual wield |
| `fury_2h_warrior` | Fury Warrior, two-hander |
| `arms_warrior` | Arms Warrior, two-hander with Mortal Strike and Slam |
| `prot_warrior` | Protection Warrior, one-hander and shield with Shield Slam; ranks by threat, and can optimize damage taken |
| `sv_hunter` | Survival Hunter, melee weave, no pet |
| `mm_hunter` | Marksmanship Hunter, turret, raptor out |
| `sub_rogue` | Subtlety Rogue, Death Mark with Hemorrhage |
| `combat_rogue` | Combat Rogue, Venom with Sinister Strike and Slice and Dice |
| `mutilate_rogue` | Assassination Rogue, Mutilate with Slice and Dice |
| `enh_shaman` | Enhancement Shaman, two-hander with Windfury Weapon |
| `ele_shaman` | Elemental Shaman |
| `feral_cat` | Feral Druid in Cat Form |
| `balance_druid` | Balance Druid, Moonkin Form |
| `arcane_mage` | Arcane Mage, Arcane Wrath |
| `arcane_fire_mage` | Arcane Mage, Arcane Fire: Arcane Wrath with Pyroblast and Scorch |
| `aff_warlock` | Affliction Warlock, Wrack |
| `shadow_priest` | Shadow Priest |

Healing specs are not configured. Before the first gear sim you make a rules
profile, which says which items you accept
([INSTALL.md](INSTALL.md#7-gear-sims-optional)). Each result carries its
iterations and its noise; a difference inside the noise is called a tie.

## How it fits together

`scryer sync` extracts your own client into per-build CSVs and a `wow.db`.
The API index ships with Scryer. The MCP server's modules read those local
stores and answer the agent.

```mermaid
flowchart LR
  subgraph SRC["① Sources"]
    direction TB
    apisrc["Blizzard API docs<br/>FrameXML · wiki"]
    client["Your WoW Forever<br/>client files"]
    addons["Your auction and<br/>character addons'<br/>saved data"]
    refs["WoWDBDefs<br/>TACTKeys · listfile"]
    wcl["Warcraft Logs API"]
    clog["Your combat logs"]
  end

  subgraph SYNC["② scryer sync, on your machine"]
    direction TB
    wtl["wow.tools.local"]
    ext["extract tables,<br/>files, game tables,<br/>build diff"]
    build["build_db"]
    wtl --> ext --> build
  end

  subgraph STORE["③ Local stores"]
    direction TB
    apidb[("api.db<br/>API index<br/>(ships with Scryer)")]
    csv[("CSVs per build<br/>shipped + hotfixed")]
    wowdb[("wow.db per build<br/>one SQL file")]
    kbdb[("kb.sqlite<br/>verified facts")]
    mktdb[("market.sqlite<br/>auction prices")]
    chars[("characters/<br/>profiles")]
    logdb[("cache.sqlite<br/>Warcraft Logs answers")]
    simbin[("wowsims/forever<br/>+ bisrun, built<br/>by scryer sim build")]
  end

  subgraph MCP["④ scryer MCP server · 48 tools"]
    direction TB
    api["<b>api</b><br/>lookup, secrets, rules, scan"]
    extract["<b>extract</b><br/>patch and hotfix diffs"]
    data["<b>data</b><br/>resolve, schema, SQL, history"]
    kb["<b>kb</b><br/>search, record"]
    addon["<b>addon</b><br/>new, install, lint"]
    market["<b>market</b><br/>prices, history, movers"]
    characters["<b>characters</b><br/>gear, bags, bank, talents"]
    sim["<b>sim</b><br/>sims, weights, optimize"]
    logs["<b>logs</b><br/>reports, fight tables, rankings,<br/>local combat logs"]
  end

  agent(["⑤ Claude Code<br/>Claude Desktop<br/>any MCP client"])

  apisrc -. "build-index" .-> apidb
  client --> wtl
  refs --> wtl
  ext --> csv
  build --> wowdb

  apidb --> api
  csv --> extract
  wowdb --> data
  kbdb <--> kb
  addons -. "read on each call" .-> mktdb
  mktdb --> market
  addons -. "read on each call" .-> chars
  chars --> characters
  chars --> sim
  simbin --> sim
  sim -. "logged DPS vs sim" .-> logs
  wcl -. "read on request" .-> logdb
  logdb --> logs
  clog -. "read on each call" .-> logs

  MCP --> agent
```

## Requirements

- Windows 10 or 11
- Python 3.12 or newer with the `mcp` package (`pip install -e .` in the
  clone installs it)
- git
- Claude Code, or Claude Desktop

API answers work right after the install. The rest needs its own setup, once:

| For | You also need |
|---|---|
| game data, patch and hotfix diffs, `scryer sync` | the WoW Forever client, the .NET 10 SDK (it builds wow.tools.local, WTL) and an extracted build |
| addon lint | luacheck; without it, lint runs Scryer's own scan only |
| your characters | the ScryerSnapshot addon (`scryer characters addon install`, then `/snapshot` in game), or WowSimsExporter |
| gear sims | about 800 MB in the data folder for the sim, Go and protoc, which `scryer sim build --setup-toolchains` downloads and builds (79 s on one machine), and a rules profile |
| your own combat logs | `/combatlog` with Advanced Combat Logging on |
| Warcraft Logs reports | your own Warcraft Logs API client; a sign-in as well for your own private reports |
| auction prices | one of the supported auction addons |

## Install

1. Clone the repository and run `python -m pip install -e .` in it.
2. Copy `scryer.example.toml` to `scryer.toml` in your data folder.
3. Claude Code: add the plugin from the clone. Claude Desktop: build the
   extension with `python packaging\build.py`, then install the `.mcpb` and
   upload the skill zips from `dist\`.
4. Run `scryer doctor`. It checks the client, the builds, the index, the sim
   and the install, and says what is missing.

Exact steps, and the optional parts (game data, sims, Warcraft Logs):
[INSTALL.md](INSTALL.md). To update, run `git pull` in the clone.

### Extracting game data

Scryer ships no game data. Spell, item, quest and every other game-data answer
comes from a build you extract from your own client:

1. Clone wow.tools.local into your data folder (`vendor\wow.tools.local`) and
   write its `config.json`.
2. `scryer extract run sync_refs` fetches WoWDBDefs, TACTKeys and the listfile.
3. Start WTL with `scryer\datamine\run-wtl.ps1` (WoW closed, Battle.net idle).
4. `scryer sync --dry-run`, then `scryer sync`: captures the build's
   hashes, extracts the tables, files and game tables, builds `wow.db` and
   checks the result.

Repeat step 4 on each new build (`--hotfixes` after a hotfix downtime).
Until then the data and diff tools say no build is extracted. Details in
[INSTALL.md](INSTALL.md#6-extract-your-build-game-data).

## Data and privacy

- **What ships:** the API index (`api.db`), built from Blizzard's generated
  API docs, FrameXML and public API references, and the sim's configuration.
  No extracted game data.
- **What stays on your machine:** extracted builds, character profiles,
  auction prices, sim results, the knowledge base and Warcraft Logs answers
  are kept in your data folder, outside the clone. What a tool returns goes to
  the app that called it, player names from logs included.
- **Network:** the tools connect only to WTL (by default on your own machine)
  and, for Warcraft Logs, to `www.warcraftlogs.com`. The setup and update commands you
  run yourself download what they need.
- **Warcraft Logs secrets:** your API client and sign-in are kept in the
  Windows Credential Manager, never in a file. The API is for personal,
  non-commercial use ([terms](docs/modules/logs.md#api-terms)).
- **No background monitoring:** no watcher, no scheduled task. Scryer reads
  your addon data, logs and hotfix cache when you or Claude call it.
  Capturing the hotfix cache on every call is off by default
  (`hotfix_auto_capture`).
- **Administrator rights:** run Scryer without them; `scryer doctor` warns
  when it has them.

## Tools

Tools return the relevant slice, not whole documents; `full=true` lifts the
cap where there is one. Tools marked **writes** create, store or delete
something or start a job; the others answer, and at most refresh Scryer's own
stores in your data folder.

**Server**

| Tool | Does |
|---|---|
| `doctor` | health report: client, builds, index, WTL, sim build, and versions that do not match |
| `modules` | the modules, their state and what each needs |

**api**: the WoW UI API ([docs](docs/modules/api.md))

| Tool | Does |
|---|---|
| `api_lookup` | the exact record of a function, event, struct, enum, mixin, template or global |
| `api_search` | finds APIs by words, namespace, event fragment or system |
| `secret_check` | when an API's values become secret, and its preconditions and payload flags |
| `code_rules` | the rules for a topic: lifecycle, taint, secret values, libraries, your house rules |
| `scan_addon` | scans an addon for missing or moved APIs, unknown events, style, secrets and wrong IDs |

**addon**: your addon projects ([docs](docs/modules/addon.md))

| Tool | Does |
|---|---|
| `addon_new` | a new project: `.toc`, `Core.lua`, git, rules, agents, hooks and the AddOns link (**writes**) |
| `addon_install` | the same rules, agents and hooks in an existing project (**writes**) |
| `addon_lint` | luacheck and `scan_addon` on a project |

**data**: your extracted game data ([docs](docs/modules/data.md))

| Tool | Does |
|---|---|
| `data_resolve` | an ID or a name to its record |
| `data_query` | one read-only SELECT, with the query rules it touches |
| `data_history` | how a record changed across your builds |
| `data_schema` | tables, columns, foreign keys, enums and the query rules |

**extract**: builds and patches ([docs](docs/modules/extract.md))

| Tool | Does |
|---|---|
| `extract_status` | which builds are extracted and what each holds |
| `patch_diff` | what changed between two builds: tables, rows, spells, files |
| `hotfix_diff` | what Blizzard changed live, for a build or one hotfix wave |

**kb**: verified facts ([docs](docs/modules/kb.md))

| Tool | Does |
|---|---|
| `kb_search` | searches the facts you and Claude recorded |
| `kb_record` | records a fact with its source and build (**writes**) |

**characters**: your characters ([docs](docs/modules/characters.md))

| Tool | Does |
|---|---|
| `character_list` | your characters and when each part was saved |
| `character_get` | one character's gear, bags, bank, gold, talents and professions |
| `character_import` | stores a pasted WowSimsExporter export (**writes**) |

**market**: auction prices ([docs](docs/modules/market.md))

| Tool | Does |
|---|---|
| `market_houses` | the auction houses and addons there is data from |
| `market_price` | an item's latest prices per house and source, and its vendor price |
| `market_history` | an item's price per day |
| `market_movers` | what rose or dropped most |

**sim**: gear sims ([docs](docs/modules/sim.md))

| Tool | Does |
|---|---|
| `sim_status` | what is built, specs, rules profiles and recent jobs |
| `sim_gear` | sims one gear set: DPS, threat, damage taken, what each ability did, the order of casts |
| `sim_weights` | stat weights at a gear set, for one or more targets |
| `sim_compare` | items in one slot against the worn one, also from your own bags and bank |
| `sim_upgrades` | your next upgrades, from every source or one dungeon, boss or vendor (**writes**: a large search runs as a job) |
| `sim_optimize` | a full gear set, as a background job (**writes**) |
| `sim_job_status`, `sim_job_result` | a job's progress and its result |
| `sim_export` | a gear set as text the sim's site imports |
| `sim_results_list`, `sim_results_get` | saved results, marked stale when the sim or your rules changed |
| `sim_results_save` | saves an optimization (**writes**) |

**logs**: Warcraft Logs and combat logs ([docs](docs/modules/logs.md))

| Tool | Does |
|---|---|
| `logs_local_parse` | damage, healing, damage taken, casts and deaths from your own combat log |
| `logs_vs_sim` | a player's logged DPS and casts next to a sim of that fight's gear |
| `logs_report` | a report's fights, players and NPCs |
| `logs_table` | the site's tables for chosen fights: damage, healing, deaths, buffs, dispels and others |
| `logs_events` | a fight's events in order, and gear at the pull |
| `logs_rankings` | percentiles of a report or a character, and the top of a boss |
| `logs_character` | a character's guilds and newest reports |
| `logs_guild` | a guild's reports, ranks, attendance and members |
| `logs_status` | the API client, the sign-in and the points left this hour |
| `logs_cache_purge` | deletes stored Warcraft Logs answers (**writes**) |

Turn modules on and off in `scryer.toml` (`[modules]`), or with the
extension's switches in Claude Desktop.

## Command line

Run `scryer <command> -h` for the options.

| Command | Does |
|---|---|
| `scryer doctor` | the health report |
| `scryer sync` | updates the extraction after a patch; `--hotfixes` after a hotfix downtime, `--dry-run` first |
| `scryer hotfix` | copies the client's hotfix cache and says what moved |
| `scryer extract` | extraction status, single pipeline steps, patch and hotfix diffs |
| `scryer data` | resolve, query, history, schema, extracted builds |
| `scryer api` | lookups, addon scan, library catalog, index rebuild |
| `scryer addon` | new, install, update, relink, remove, lint, list |
| `scryer characters` | your characters, their history, the ScryerSnapshot addon |
| `scryer sim` | build the sim, rules profiles, sims, upgrades, optimization, results |
| `scryer market` | read the auction data, prices, name an auction house |
| `scryer kb` | search, record, retire and export facts |
| `scryer modules`, `scryer serve`, `scryer version` | module states, the MCP server, the version |

The logs tools have a command of their own, run from the clone:
`python -m scryer.modules.logs.probe` ([docs](docs/modules/logs.md)).

## Claude Code vs Claude Desktop

| | Claude Code (CLI, IDE, or Desktop's Code tab) | Claude Desktop Chat tab |
|---|---|---|
| Install | plugin `scryer@wow-scryer`, from the clone | extension `scryer-<version>.mcpb` |
| MCP tools | all 48 | all 48; addon project tools off by default |
| Skills | all seven, as `scryer:<name>` | all seven, uploaded as `scryer-<name>.zip` |
| Per-addon rules, agents, hooks | yes | no |
| `scryer` command, `scryer sync` | yes, from the clone | no; use a clone |

Develop addons in Claude Code; use Chat for questions.

## Other agents

Any MCP client can launch the server: `python <clone>\scryer\__main__.py
serve`, with `SCRYER_DATA_ROOT` naming the data folder. The server's
instructions carry the workflow (look every API up, secret-check, lint), and
tool results name the required next step. Hooks and subagents are Claude Code
only. Other agents get the MCP tools, the root `AGENTS.md` that Scryer writes
into each addon project, the server instructions and the per-addon git
pre-commit hook (luacheck and scan before each commit).

## Documentation

- [INSTALL.md](INSTALL.md): installation, step by step
- [docs/modules/](docs/modules/): one page per module, with its limits
- [docs/datamine/](docs/datamine/): the extraction pipeline and WTL
- [docs/packaging.md](docs/packaging.md): the plugin, the extension and releases
- [AGENTS.md](AGENTS.md): working on Scryer itself

## Planned

- patch-note output redesign
- sims for more classes and specs
- Level route simulations and map pathfinding support
- Mac and Linux

## License

MIT. See [LICENSE](LICENSE) and [NOTICES.md](NOTICES.md). The gear sims run
[wowsims/forever](https://github.com/wowsims/forever) (MIT), built from source
on your machine.
