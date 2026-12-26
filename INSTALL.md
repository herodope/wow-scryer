# Installing Scryer

Windows only. Commands are for PowerShell. Every user installs from a git
clone: the clone is where the `scryer` command, the extraction pipeline and
the hooks of your addon projects run from, and Claude Code runs the MCP server
from the same folder.

Run Scryer, and the editor or terminal that starts it, without administrator
rights. As administrator, Scryer writes and deletes files with those rights,
also in folders other accounts may change: Battle.net gives every user full
control of the WoW folder, where Scryer installs addons. On a PC shared with
other accounts, a link planted in such a folder redirects those writes into
folders only administrators may change. `scryer doctor` warns when it runs as administrator.

## 1. Requirements

| Need | For | Get it |
|---|---|---|
| Windows 10 or 11 | everything | |
| Python 3.12 or newer | everything | python.org installer; tick "Add python.exe to PATH" |
| git, with `user.name` and `user.email` set | everything; addon projects commit on creation | git-scm.com, then `git config --global user.name "Your Name"` and `git config --global user.email "you@example.com"` |
| Claude Code, or Claude Desktop | everything | claude.com/download |
| The WoW Forever client | game data, `scryer sync`, addons | Battle.net |
| .NET 10 SDK | game data, `scryer sync` (it builds WTL) | dotnet.microsoft.com |
| luacheck | addon lint (optional) | github.com/lunarmodules/luacheck releases, `luacheck.exe` |
| about 800 MB of disk in the data folder | gear sims (optional) | step 7 downloads and builds the sim there |

API answers work right after step 4. Game data and patch diffs work after
step 6, once you have extracted a build. Gear sims work after step 7, Warcraft
Logs reports after step 8.

## 2. Get Scryer

```powershell
git clone https://github.com/<owner>/wow-scryer $env:USERPROFILE\wow-scryer
cd $env:USERPROFILE\wow-scryer
python -m pip install -e .
scryer version
```

`pip install -e .` installs the `mcp` package and the `scryer` command,
running from this clone. To update later: `git pull` in the clone.

Note the full path of the Python you used; the next steps ask for it:

```powershell
python -c "import sys; print(sys.executable)"
```

## 3. Data folder and scryer.toml

Scryer keeps its data (extracted builds, WTL, caches, kb) outside the clone,
by default in `%LOCALAPPDATA%\scryer`:

```powershell
New-Item -ItemType Directory -Force $env:LOCALAPPDATA\scryer
Copy-Item scryer.example.toml $env:LOCALAPPDATA\scryer\scryer.toml
notepad $env:LOCALAPPDATA\scryer\scryer.toml
```

The client folder is auto-detected; set `client` only if `scryer doctor`
reports the wrong folder. Set `luacheck` if you have it. Every key is
explained in the file. To keep the
data elsewhere, put `scryer.toml` in that folder and set the user environment
variable `SCRYER_DATA_ROOT` to it.

```powershell
scryer doctor
```

`client`, `config` and `api index` should be `ok`. `WTL` and the game-data
checks warn until step 6.

## 4. Claude Code

```powershell
claude plugin marketplace add $env:USERPROFILE\wow-scryer
claude plugin install scryer@wow-scryer --config python=<python.exe path> --config data_root=$env:LOCALAPPDATA\scryer
```

Or, inside a Claude Code session: `/plugin marketplace add <clone path>`, then
`/plugin install scryer@wow-scryer`, which asks for the two values.

Restart Claude Code. `/mcp` lists `plugin:scryer:scryer` as connected, and
the skills show as `scryer:api`, `scryer:data`, `scryer:addon`,
`scryer:patches`, `scryer:market`, `scryer:sim` and `scryer:logs`. The plugin is read in place from the clone, so `git pull`
updates it at the next session start.

- Add the marketplace from your clone, not from GitHub. A GitHub marketplace
  runs a cached copy that moves on every update, which breaks the hooks your
  addon projects point at; `scryer doctor` warns about it.
- Do not also register the server with `claude mcp add`: you would get every
  tool twice.

## 5. Claude Desktop (Chat tab)

1. Get `scryer-<version>.mcpb` from the release page, or build it from the
   clone: `python packaging\build.py` (writes `dist\`).
2. Open the `.mcpb` with Claude Desktop (double-click it, or Settings >
   Extensions > install from file).
3. Fill in the settings: **Python** (the path from step 2) is required. Leave
   the data folder empty for `%LOCALAPPDATA%\scryer`. The client folder is
   optional (scryer.toml or auto-detect). The module switches turn tool groups
   on or off; addon project tools are off, because addon projects are set up
   from Claude Code.
4. Skills: upload each `dist\skills\scryer-*.zip` under Settings >
   Capabilities > Skills.

The Chat tab gets the tools and skills only: no hooks, subagents or project
rules. Develop addons in Claude Code; use Chat for questions.

After a `git pull` or your own edits, run `python packaging\build.py` again.
It ends with a report: Claude Code needs only a new session, and for Claude
Desktop it names the extension and each skill zip that differs from what is
installed (`current` or `STALE`). Claude Desktop has no command line for
installs, so reinstall the `.mcpb` and upload the stale zips as in steps 2
and 4. `--show` opens `dist\` in Explorer when something is stale.

## 6. Extract your build (game data)

Scryer ships no game data. You extract it from your own client with
wow.tools.local (WTL) and Scryer's pipeline. Close WoW and leave Battle.net
idle while WTL runs.

1. Clone WTL into the data folder (`--recursive`: it has submodules):

   ```powershell
   git clone --recursive https://github.com/Marlamin/wow.tools.local $env:LOCALAPPDATA\scryer\vendor\wow.tools.local
   ```

2. Fetch the reference files (WoWDBDefs, TACTKeys, listfile) into
   `vendor\`:

   ```powershell
   scryer extract run sync_refs
   ```

3. Write `vendor\wow.tools.local\config.json` with this content. Replace the
   two `<...>` paths, writing each backslash twice (JSON), and set `region`:
   `definitionDir` is `<data folder>\vendor\WoWDBDefs\definitions`;
   `wowFolder` is your World of Warcraft folder, the one holding
   `.build.info`, not `_forever_`.

   ```json
   {
     "config": {
       "definitionDir": "<data folder>\\vendor\\WoWDBDefs\\definitions",
       "wowFolder": "<World of Warcraft folder>",
       "wowProduct": "wowf",
       "region": "us",
       "locale": "enUS",
       "listfileURL": "https://github.com/wowdev/wow-listfile/releases/latest/download/community-listfile-withcapitals.csv",
       "tactKeyURL": "https://github.com/wowdev/TACTKeys/raw/master/WoW.txt",
       "dbcFolder": "dbcs",
       "manifestFolder": "manifests",
       "extractionDir": "extract",
       "cdnFolder": "",
       "showAllFiles": "false",
       "additionalCDNs": "casc.wago.tools,cdn.arctium.tools,archive.wow.tools",
       "defaultFilesSearch": "",
       "tagRepo": "",
       "readOnly": "false",
       "bnetClientID": "",
       "bnetClientSecret": "",
       "useWago": "true",
       "useTACTChannels": "false"
     }
   }
   ```

   `scryer doctor` warns when `definitionDir` points anywhere else.

4. Start WTL in its own PowerShell window and leave it running. The first
   start builds WTL, downloads definitions and indexes the build: several
   minutes and 3-5 GB of RAM.

   ```powershell
   & $env:USERPROFILE\wow-scryer\scryer\datamine\run-wtl.ps1
   ```

   It is up when http://localhost:5080 opens.

5. Run `scryer sync` in a second window: a dry run first, then the real one. It
   runs Extract DBCs in WTL itself, for the build WTL serves, and checks it.

   ```powershell
   scryer sync --dry-run
   scryer sync
   ```

6. Stop WTL with Ctrl+C when the sync is done, so you can play.

Run `scryer sync` again on every new client build, and `scryer sync
--hotfixes` after a hotfix downtime. Between syncs, `scryer hotfix capture`
keeps a copy of the client's hotfix cache after you play. To have every
Scryer call do that and tell you when new hotfix data arrived, set
`hotfix_auto_capture = true` in scryer.toml. More detail:
[docs/datamine/sync.md](docs/datamine/sync.md) and
[docs/datamine/wtl-setup.md](docs/datamine/wtl-setup.md).

## 7. Gear sims (optional)

The sim tools run [wowsims/forever](https://github.com/wowsims/forever) on
your machine, built from source into the data folder. Nothing is installed
system-wide and Scryer ships no sim binary.

1. Build it once. This downloads Go and protoc into `sim\vendor\toolchains\`
   (each download is checked against the sha256 Scryer pins), clones the sim at
   the commit Scryer pins and builds the `bisrun` harness. It needs git and
   about 800 MB: the sim checkout 126 MB, Go, protoc and their caches 646 MB,
   `bisrun.exe` 31 MB. Measured on one machine: 79 s.

   ```powershell
   scryer sim build --setup-toolchains
   ```

2. Make a rules profile: a JSON file in `sim\rules\` that says which items
   you accept. Start from your faction's template and your character's race
   (a proto race name: `RaceUndead`, `RaceHuman`, `RaceDwarf`, ...):

   ```powershell
   scryer sim rules new my_rules --from horde --race RaceUndead
   ```

   The template allows every item of your faction; add the exclusions you
   want. Every key a profile can hold is in
   [docs/modules/sim.md](docs/modules/sim.md#rules-profiles).

3. Sim the spec's preset gear:

   ```powershell
   scryer sim sim --gear preset --iterations 2000
   ```

After a `git pull` that moves the sim's pin or changes the harness, `scryer
doctor` reports `sim build` as stale; run `scryer sim build` (the toolchains
stay in place). Sim results saved on the old sim then read as stale.

## 8. Warcraft Logs (optional)

The logs tools read reports through the Warcraft Logs API with your own API
client. Personal, non-commercial use; the terms and what Scryer keeps are in
[docs/modules/logs.md](docs/modules/logs.md#api-terms).

1. In your Warcraft Logs account's API settings, create a client. Give it the
   redirect URL `http://localhost:47615/callback`: step 3 needs it. You get a
   client ID and a secret.
2. Store them, from the clone. The secret is not shown while you paste it, and
   both go into the Windows Credential Manager, never into a file:

   ```powershell
   python -m scryer.modules.logs.probe set-client
   python -m scryer.modules.logs.probe status
   ```

   `status` should show `"signed_in": true` and your hourly points. Never paste
   the secret into a chat.
3. Only for your own private reports: sign in. Your browser asks whether to
   allow it. Other people's private reports stay closed.

   ```powershell
   python -m scryer.modules.logs.probe sign-in
   ```

   If the client has another localhost redirect URL, add `--redirect <URL>`,
   exactly as registered. `sign-out` deletes the sign-in.

`python -m scryer.modules.logs.probe forget-client` deletes the client, the
sign-in and everything stored from the API.

## 9. Check the install

```powershell
scryer doctor
```

In Claude Code, ask for a spell ID (`data_resolve`) or an API signature
(`api_lookup`) and check that the answer names a build.
