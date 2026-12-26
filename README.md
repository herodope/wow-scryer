<p align="center">
  <img src="docs/assets/icon.png" alt="Scryer" width="128">
</p>

# Scryer

A locally installed toolkit that makes Claude a grounded assistant for
World of Warcraft: Forever addon development and game data:

- a query system built to read game data correctly: name and ID resolution,
  table schemas with foreign keys and decoded enums, and SQL that returns the
  query rules each statement touches (array columns, unverified fields,
  hotfixed versus shipped rows, joins that need a key)
- game data from your **own** local extraction of your client
- exact API answers from Blizzard's docs, FrameXML and the secret-value rules
- addon development with enforced rules, lint and review
- one command (`scryer sync`) to update your extraction after a patch
- copies of your client's hotfix cache, compared copy to copy; opt in and
  every Scryer call captures it and tells you when new hotfix data arrived
- auction house prices from the auction addons you run (Naowh Forever's
  Market, Auctionator, aux, TSM's desktop app data), kept as one price
  history: an item's price per house and source, its daily history, and what
  moved most
- your own characters (gear, bags, bank, talents, professions) from the
  ScryerSnapshot addon that ships with Scryer, or the WowSimsExporter addon
- gear sims on [wowsims/forever](https://www.wowsims.com/forever/), built
  from source on your machine: sim a set or your character, stat weights,
  item comparisons, your next upgrades, full gear optimization
- [Warcraft Logs](https://www.warcraftlogs.com) reports through its API, with
  your own API client: a report's fights and players, and the site's damage,
  healing, deaths, buffs and other tables for the fights you pick, a fight's
  events in order, percentiles and rankings, characters and guilds
- your own combat log files, read on your computer: damage, healing, damage
  taken, casts and deaths per fight, without an API client
- a player's logged DPS in a fight next to a local sim of the gear and talents
  they had in it, and how much of the gap missing buffs explain
- tools return the relevant slice, not whole reference documents

Windows only. One MCP server (`scryer`) with 48 tools in nine modules (api,
data, extract, addon, kb, market, characters, sim, logs), seven skills, and the
`scryer` command line.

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
- for game data and `scryer sync`: the WoW Forever client and the .NET 10 SDK,
  which builds wow.tools.local (WTL)
- optional: luacheck, for addon lint
- for gear sims: about 800 MB in the data folder for the sim, Go and protoc,
  which `scryer sim build --setup-toolchains` downloads and builds once
  (79 s on one machine; INSTALL.md step 7)
- for Warcraft Logs reports: your own Warcraft Logs API client (INSTALL.md
  step 8)

## Install

Clone the repository, `pip install -e .`, create `scryer.toml`, then add the
Claude Code plugin from the clone or the Claude Desktop extension (`.mcpb`).
Exact steps: [INSTALL.md](INSTALL.md).

## Scryer ships no game data

The only data file in the repository is the API index (`api.db`), built from
Blizzard's generated API docs, FrameXML and public API references. Spell,
item, quest and every other game-data answer comes from a build you extract
from your own client:

1. Clone wow.tools.local into your data folder (`vendor\wow.tools.local`) and
   write its `config.json`.
2. `scryer extract run sync_refs` fetches WoWDBDefs, TACTKeys and the listfile.
3. Start WTL with `scryer\datamine\run-wtl.ps1` (WoW closed, Battle.net idle).
4. `scryer sync --dry-run`, then `scryer sync`: captures the build's
   hashes, extracts the tables, files and game tables, builds `wow.db` and
   checks the result.

Repeat step 4 on each new build (`--hotfixes` after a hotfix downtime).
Until then the data and diff tools say no build is extracted; the API tools
work without it. Details in [INSTALL.md](INSTALL.md#6-extract-your-build-game-data).

## Claude Code vs Claude Desktop

| | Claude Code (CLI, IDE, or Desktop's Code tab) | Claude Desktop Chat tab |
|---|---|---|
| Install | plugin `scryer@wow-scryer`, from the clone | extension `scryer-<version>.mcpb` |
| MCP tools | all 48 | all 48; addon project tools off by default |
| Skills | `scryer:api`, `scryer:data`, `scryer:addon`, `scryer:patches`, `scryer:market`, `scryer:sim`, `scryer:logs` | uploaded `scryer-*.zip` |
| Per-addon rules, agents, hooks | yes | no |
| `scryer` command, `scryer sync` | yes, from the clone | no; use a clone |

Develop addons in Claude Code; use Chat for questions.

Modules are turned on and off in `scryer.toml` (`[modules]`), or with the
extension's switches in Claude Desktop.

## Other agents

Any MCP client can launch the server: `python <clone>\scryer\__main__.py
serve`, with `SCRYER_DATA_ROOT` naming the data folder. The server's
instructions carry the workflow (look every API up, secret-check, lint), and
tool results name the required next step. Hooks and subagents are Claude Code
only. Other agents get the MCP tools, the root `AGENTS.md` that Scryer writes
into each addon project, the server instructions and the per-addon git
pre-commit hook (luacheck and scan before each commit).

## Documentation

- [docs/modules/](docs/modules/): one page per module
- [docs/datamine/](docs/datamine/): the extraction pipeline and WTL
- [docs/packaging.md](docs/packaging.md): the plugin, the extension and releases

## Planned

- patch-note output redesign
- sims for more classes and specs
- Level route simulations and map pathfinding support
- Mac and Linux

## License

MIT. See [LICENSE](LICENSE) and [NOTICES.md](NOTICES.md). The gear sims run
[wowsims/forever](https://github.com/wowsims/forever) (MIT), built from source
on your machine.
