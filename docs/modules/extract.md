# extract module

The extraction pipeline (`scryer/datamine/`, see
[docs/datamine/](../datamine/repo-layout.md)) and its diffs returned as data.
Requires the data module. Extraction and `scryer sync` are CLI commands; the MCP
tools only read.

## Tools

| Tool | Does |
|---|---|
| `extract_status` | every retained Forever build and its parts (wow.db, db2/, db2_hotfixed/, files.csv, gametables, hotfixes.csv, manifest totals, hotfix snapshots, cached content diffs), NOT RETAINED builds, consecutive pairs, client build, WTL state |
| `patch_diff` | two builds, shipped data (`db2/` vs `db2/`): changed tables, schema changes, spells by reachability, files and encryption, file contents, GameTables; `table=` or `kind=` for rows |
| `hotfix_diff` | one build: live overlay vs shipped (`db2/` vs `db2_hotfixed/`), or with `since=` one hotfix wave (an earlier overlay vs the current one), with push IDs |

`extract_status` and `hotfix_diff` also carry `hotfix_cache`: whether the
client's current hotfix cache is captured (see
[Hotfix cache captures](#hotfix-cache-captures)), with a note telling the user
to run `scryer hotfix capture` when it is not.

`patch_diff` defaults to the newest Forever build with `db2/` and the retained
build just before it; a NOT RETAINED build in between is never picked, and the
answer names the ones the diff spans. `section=` picks `summary` (default),
`tables`, `schema`, `spells`, `files` or `contents`. The summary's `totals`
answer counts for the whole pair; `tables` lists every changed table as rows
under `changed_tables_columns` (table, key, added, removed, changed, rows_old,
rows_new, flags, schema), where `schema` is `""` unless the table's schema
changed. `kind=` takes the
`data_history` kinds (spell, item, npc, quest, map, area, faction) and
returns the rows of that kind's tables. `hotfix_diff since=` takes a snapshot
name, its date suffix (`20261021`), or a retained build's version (that
build's live overlay as the baseline); never a path, so it reads only
`out/`. `table=` in both tools takes letters, digits and `_` only. Caps: 60 tables in a summary, 25 rows
per table (`kind=`: 10), 100 list entries, 80 lines per text diff; `full=true`
lifts them. In row output, `fields` omits empty and `0` values.

## Where each answer comes from

Every comparison is a pipeline function, loaded in-process (source-read,
`scryer/datamine/`):

| Answer | Function |
|---|---|
| tables, rows, schema changes | `diff_builds.diff_table`, `load_layouthashes` (layout hash from `manifest.json`, CSV header, key on `ID`, content hash first) |
| spells by reachability | `spell_reach.classify_changes` (reads `spell_reach` and `sod_tags` from both builds' `wow.db`) |
| files, encryption | `diff_builds.diff_files` (`files.csv`) |
| GameTables | `diff_builds.diff_gametables` |
| overlay vs shipped | `diff_hotfixes.diff_table`, tables from the manifest's `hotfix_delta` flags |
| hotfix wave | `extract/diff.py`: `snapshot_dir`, `scan_wave_tables` (every CSV of both overlays), `wave_attribution`, `client_tables_moved` |
| push IDs | `diff_hotfixes.split_pushes`, `summarize_pushes`, `attribution_for` |

Read by Scryer itself:

- **File contents**: `out/<to>/content_diff_<from>.json`, the content-key diff
  measured through WTL's `/casc/diff`. A pair without that file is NOT
  MEASURED. `diff_builds.diff_contents` is not called by the tools: on a
  missing or unreadable cache it queries WTL and writes the file into `out/`.
  Measure a pair with `scryer extract run content-diff --from A --to B`.
- **Push-ID attribution**: `out/<build>/hotfixes.csv`, WTL's
  `/dbc/hotfixes/list` as `extract_db2.py` saved it at extraction (the same
  rows `diff_hotfixes.fetch_hotfixes` reads live). WTL's live list is used
  only when the file is missing, and then only records first seen up to the
  overlay's extraction (the `db2_hotfixed/` folder time): the live list is
  cumulative.
- **firstDetected time zone**: WTL writes `firstDetected` in local time
  (`DateTime.Now`, source-read in `HotfixManager.cs`). Scryer converts each
  value to UTC (this machine's time zone rules for that date) when it reads
  the list; `detected` values in the output are UTC.
- **Wave window**: `wave_attribution` counts records first seen after the
  baseline folder's time and no later than the overlay's extraction
  (`db2_hotfixed/` folder time), both UTC; the answer gives both as `cutoff`
  and `until`.

The pipeline scripts are loaded with `scryer/datamine/` first on `sys.path`
and stay loaded under their bare names (`config`, `diff_builds`, ...); their
`config` is pointed at the server's scryer.toml. A different module already
holding one of those names is an error. They reload when a script file
changes. Nothing is written into `out/`.

## Cache

A pair summary reads every CSV of both builds and both `files.csv` (measured
70959 -> 71139: 15 s, with the files already in the OS cache); a wave scan
reads every CSV of both overlays. Both are cached as JSON in
`data_root/cache/extract/`, keyed on the size and modification time of the
inputs (each build's `manifest.json`, `files.csv`, `wow.db`, `gametables/`,
the content-diff file, `hotfixes.csv`, the snapshot folder), of the pipeline
scripts and of `extract/diff.py`. Row-level output (`table=`, `kind=`) is
computed per call. `scryer sync` warms the cache for the new build.

## CLI

```
scryer extract status
scryer extract run <step> [--build B] [--dry-run] [-- script args]
scryer extract run content-diff --from A --to B [--refresh]
scryer extract patch-diff [--from A] [--to B] [--table T | --kind K] [--section S] [--full] [--refresh]
scryer extract hotfix-diff [--build B] [--since S] [--table T] [--full] [--refresh]
scryer sync --dry-run | [--hotfixes] [--build B] [--ship-api]
scryer hotfix capture [--json]
scryer hotfix status [--json]
scryer hotfix session-copy install [--sid S] | uninstall | status [--json]
```

`extract run` steps: `fetch_builds`, `sync_refs`, `extract_db2`, `inventory`,
`extract_gametables`, `build_db`, `check_findings`, `add_build`,
`content-diff`. Each runs the pipeline script with `scryer.toml`'s `python`,
the repository root as working directory, `SCRYER_CONFIG` set to the same
scryer.toml, and the output streamed. `extract_db2`, `inventory` and
`extract_gametables` first check that WTL is reachable and serving the build
(default: the build WTL serves); `add_build` and `content-diff` check that
WTL is reachable. A failed check stops with what to do. Scryer never starts
WTL: it needs WoW closed and Battle.net idle, and is started with
`scryer/datamine/run-wtl.ps1`.

## Hotfix cache captures

The client keeps the hotfix records it received in
`<client>\Cache\ADB\<locale>\DBCache.bin`. Scryer stores copies of that file
in `data_root\hotfixes\` (`scryer/modules/extract/capture.py`). A capture runs
only when a Scryer command runs; nothing runs in the background or looks at
processes.

One opt-in exception: the session copy of `scryer sync --hotfixes` with WoW
running ("Hotfixes while WoW is running" below). It needs a scheduled task,
set up only by `scryer hotfix session-copy install`. The task has no trigger
and runs only when `scryer sync` starts it. Its script checks that the
session file's process is the client's `Wow*.exe`. Scryer's own Python still
never lists processes: it tells a running session by the file's lock.

It is a task, not an elevated `scryer sync`, because an elevated sync writes
and deletes in `data_root` as administrator. On a drive where other accounts
can change `data_root`, that is a known route to administrator rights (see
"Security of the session copy"). This exception is a change of the design
above, which the maintainer has to agree to; without the task, a sync with
WoW running goes on with `DBCache.bin` as before.

When a capture runs:

| Trigger | When |
|---|---|
| `scryer hotfix capture` | on request |
| `scryer sync` (both modes) | its first step |
| `hotfix_auto_capture = true` in scryer.toml (Desktop extension option "Capture hotfixes on every call", variable `SCRYER_HOTFIX_AUTO_CAPTURE`) | every MCP tool call and every other `scryer` command. Off by default |

Each capture checks the size and modification time of `DBCache.bin` and of
every `DBCache.bin<pid>.tmp` next to it. An unchanged file is not read again.
A changed file is read and hashed. If its content is new, it is stored xz-compressed as:

```
hotfixes\captures\<flavor>\<version>\<written UTC>-<sha256[:8]>[-<locale>][-pid<pid>].bin.xz
```

`<written UTC>` is the file's modification time: the hotfixes in it reached
the client before then. `<version>` comes from the header build (the client's
version, an extracted build's folder, or `builds.json`). A file the running
client holds locked is skipped and captured once it is released.
`hotfixes\capture_state.json` records what was seen and stored. Copies placed
in `hotfixes\captures\` by hand are recognised by content. A
file that is not DBCache data is ignored.

After storing a new `DBCache.bin`, Scryer compares it with the previous
capture of the same cache and keeps one notice:

- `changed`: entries added, removed and changed, keyed on (push ID, table
  hash, record ID), with the status moves (for example `Invalid -> Valid`),
  push IDs not in the previous capture, and the tables touched. Table names
  come from the newest extraction's `manifest.json` (`tablehash`, written by
  `extract_db2.py` from WTL's `/dbc/info`), then WTL's `hotfixes.db`; an
  unknown hash shows as hex. A new file whose entries match the previous
  capture gives no notice.
- `first_capture`, `new_build` (the header build changed), `leftover` (only
  session files were stored).

The notice is shown once: with auto capture, appended to the next tool
result as a note plus a `next_step` that asks the agent to tell the user and
offer the full report (`scryer sync --hotfixes`, which the user runs), or
printed to stderr by the next `scryer` command; `scryer hotfix capture` and
`scryer sync` print it themselves.

Status names follow DBCD's `RecordState` (source-read, wowdev/DBCD
`DBCD.IO/Common/HTFXStructs.cs`): 0 NotSet, 1 Valid, 2 Delete, 3 Invalid,
4 NotPublic.

Reminders: `doctor` (check `hotfix cache`), `extract_status` and
`hotfix_diff` report whether the current cache is captured. They read the
cache files and write nothing.

Measured 2026-12-02 on a 10.2 MB cache: an unchanged check 0.08 ms; read and
SHA-256 8 ms; compression 0.19 s (758 KB); parsing two captures 0.44 s and
their diff 0.29 s.

Cache file behaviour, measured on build 71139 (2026-12-02):

- During a session the client writes `DBCache.bin<pid>.tmp` and holds it
  locked. `DBCache.bin` stays unchanged and readable, also across a logout to
  character select.
- A clean exit rewrites `DBCache.bin` and deletes the session's `.tmp`
  files.
- `DBCache.bin<pid>.tmp` files from earlier sessions can stay behind,
  unlocked, with their own header build.
- The cache is not append-only: between two exits, entries appeared,
  disappeared and changed status under the same push ID (55 entries kept
  their push, table and record and went Invalid -> Valid).
- Whether a new client build resets `DBCache.bin` is NOT MEASURED.

## scryer sync

`scryer sync` brings the extracted game data up to date with the client.
It runs from an interactive PowerShell window after Battle.net
has finished patching, the client has been launched once and closed, and
Battle.net is idle. `--hotfixes` may also run with the client open; see
[Hotfixes while WoW is running](#hotfixes-while-wow-is-running). `--dry-run` runs only `fetch_builds.py --dry-run` (reads
the version service, writes nothing) and prints every other step.

Both modes first capture the client's hotfix cache (see above).

New build:

1. `fetch_builds.py`: buildConfig/cdnConfig into the data folder's
   `builds.json` first (read together with the shipped one). The
   new build is the live-product Forever version that appeared; with none, a
   client build that is not extracted yet; otherwise the sync stops.
2. `sync_refs.py`; wait for WTL to serve the build (stops if it serves
   another); `/dbc/updateDefs`; `/dbc/reloadHotfixes`; the manual Extract DBCs step in WTL's builds
   page, verified with `/dbc/info`.
3. `extract_db2`, `inventory`, `extract_gametables`, `build_db`, and the
   content-key diff against the newest retained build before it.
4. `ui_dump` and the API index rebuild (index and FrameXML supplemental
   together, `data_root/api.db`; `--ship-api` writes the repo's shipped index),
   then the lookup regression against the previous index. Without
   `--ship-api` the step is skipped when the shipped index already covers the
   build, or when a local rebuild is not set up (Ketho clone, `lupa`); see
   docs/modules/api.md.
5. Managed addons, through the addon module's sync step when that module
   is active.
6. `check_findings.py --build <version>` (scryer.toml `findings`).
7. The patch_diff and hotfix_diff caches for the new build.
8. Where the new hashes are (the data folder's `builds.json`: back it up, it
   is the way back to a build once Blizzard rotates it off the version list),
   and for the maintainer the commands that copy them into the shipped
   `builds.json` (`fetch_builds -- --ship`) and commit it, plus the shipped
   index for `--ship-api`. Scryer commits nothing.

Hotfixes only (`--hotfixes`, the newest extracted build or `--build`):
`db2_hotfixed/` is copied to `db2_hotfixed.snapshot-<YYYYMMDD>` before
anything is re-extracted (file and folder times kept: the folder time is the
wave's cutoff), then `/dbc/reloadHotfixes` (WTL re-reads `DBCache.bin`;
it has no file watcher), `extract_db2 --restart` and `build_db`, then
`check_findings.py`; ask for `hotfix_diff since=<date>`. An existing snapshot
of the same day stops the sync; `--build` resumes with it. The copy is made in
`.db2_hotfixed.snapshot-<YYYYMMDD>.partial` and renamed only when every CSV
arrived at its full size, so a snapshot folder is always complete; a failed or
interrupted copy leaves no snapshot and `db2_hotfixed/` unchanged, and the next
run discards the staging folder and copies again.

`--build B` resumes a run for B and skips detection.

### Hotfixes while WoW is running

`scryer sync --hotfixes` also runs with the client open
(`scryer/modules/extract/session.py`). The client keeps the hotfixes of the
running session in `Cache\ADB\<locale>\DBCache.bin<pid>.tmp`, which it holds
open without read sharing (a plain read fails with WinError 32), and writes
`DBCache.bin` only on exit (measured 2026-12-09, build 71346). Before the
snapshot, the sync:

1. Copies the locked file through a Volume Shadow Copy snapshot
   (`esentutl /y <file> /vss /d <dest>`, 2 to 3 s measured), up to its last
   whole entry. VSS needs administrator rights, so the sync starts the
   on-demand task `\Scryer hotfix session copy`, which runs as SYSTEM. It is
   set up once from an elevated terminal with
   `scryer hotfix session-copy install`. After that, the installing user
   (or `--sid`, a user account, never a group) can start it without
   elevation. The sync itself runs from a normal terminal: an elevated sync
   does not copy the session (see "Security of the session copy" below).
   `uninstall` removes the task and its folder.
2. Checks the copy against `out/<build>/hotfixes.csv`, the hotfix list the
   last extraction saved: an entry counts when its push ID, table and record
   ID are not listed there. Only real pushes count (0 < push ID < 2^24); the
   client's own lookups (push ID -1, and 2^24 + record ID) are cached in the
   same file and are not hotfixes. Status is not compared: a record the
   client requests fills in an old push's entry (measured: BroadcastText
   324693 under push 112709 went Invalid -> Valid mid-session) while WTL's
   list keeps the first status it saw, so that entry would count on every
   run.

   A status or data change under a key `DBCache.bin` already holds is
   neither detected nor applied by a sync with WoW running. WTL loads
   `caches\*.bin` before the client's `DBCache.bin`. DBCD's
   `HTFXReader.Combine` keeps both rows, and WTL applies rows by push ID with
   a stable sort, so within one push the `DBCache.bin` row, loaded last,
   wins (source-read). The client overwrites entries in place, so the
   session file never holds one real-push key in two states (measured). The
   change reaches the extraction only after WoW exits and the next sync
   reads the new `DBCache.bin`. Example: BroadcastText 324693, push 112709,
   Invalid -> Valid. New pushes are applied.
3. Nothing new: the sync ends there and changes nothing. Something new: the
   copy goes into WTL's `caches\` folder as `DBCache-scryer-session.bin`
   (WTL loads every `caches\*.bin` with the client's `DBCache.bin` on
   `/dbc/reloadHotfixes`, source-read and measured), the sync goes on with
   the snapshot, reload, extract and rebuild, and the copy is removed when the
   sync ends, so a later reload never reads a stale session.

WTL has to be running already (it is started with WoW closed). When the copy
cannot be taken (no task, an elevated sync, the task fails) or the client runs
another build, the sync says so and goes on with `DBCache.bin` as the client
last wrote it.

#### Security of the session copy

The task runs as SYSTEM. Every account on the machine can usually write to
the client folder: Battle.net grants `Users` full control there (measured
2026-12-09). Other accounts may also be able to write the data root and
Scryer's own folder; a non-system drive often grants `Authenticated Users`
Modify (measured). The design treats all of those as possibly hostile. Each
rule below is source-read unless marked measured.

- **Install.** `install` and `uninstall` run PowerShell with an environment
  of system folders only, with no user `PATH` or `PSModulePath` (measured).
  They load `ScheduledTasks` by absolute path. They take the Windows,
  System32 and Program Files folders from the kernel (`GetSystemDirectory`)
  and HKLM, never from `%SystemRoot%` or `%ProgramData%`: an elevated process
  inherits the user's environment, which a process without admin rights can
  change.
- **Before an install: Scryer and Python must be in folders that only
  Administrators, SYSTEM and you can change, all the way up to the drive
  root.** `install` runs Scryer's Python as administrator. Anyone who can
  change that code, or rename a folder above it and plant a replacement, gets
  administrator rights the moment you elevate. No check made by Scryer itself
  can prevent that: changed code has already run before any check.
- **The install refuses**, as a tripwire for a setup others could exploit, in
  these cases:
  - Accounts other than Administrators, SYSTEM, TrustedInstaller and the
    installing administrator can change any of these: Scryer's package
    folder, the install scripts, or the interpreter's folders and every
    `sys.path` entry (the current folder too, for `python -m`). It also
    refuses when such an account can delete, rename or take over any folder
    above them, up to the drive root. App-container package and capability
    entries (`S-1-15-2-*`, `S-1-15-3-*`) are skipped: they give no other
    account access. Measured: Python under the user profile passes. A
    checkout in a folder on a non-system drive is refused when
    `Authenticated Users` has Modify on that folder, because they can rename
    it.
  - The `--sid` user is trusted only when it is the installing administrator
    itself. A different user given the task must not be able to change what
    runs as SYSTEM.
  - `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP`, `PYTHONUSERBASE` or
    `PYTHONPYCACHEPREFIX` is set.
    This only catches a mistake: code planted that way has already run. Run
    the install from Scryer's own (protected) checkout folder, not from a
    folder others can write: `python -m scryer` puts the current folder first
    on Python's search path.
  - The SID isn't a user account's (`LookupAccountSid` says `SidTypeUser`).
  - The client's `Cache\ADB` goes through a link or junction, or the path
    is a short (8.3) one. The client folder itself is resolved to its real
    path first, so a junction to it records the target
    path.
- **The installed script is the bytes that were checked.** The install reads
  the template once, after the checks, and writes those bytes, so swapping
  the file between the check and the copy changes nothing.
- **The client folder is data, never code.** The install copies
  `session_copy.ps1` unchanged and writes the client folder to `client.txt`
  beside it, which the script reads. Pasting the path into the script would
  run code: PowerShell treats `’` and the other Unicode single quotes as
  quotes. Measured: a folder named `x’; ni pwned; ’b` ran `ni pwned` under
  the old pasting, and runs nothing now.
- **The task folder.** It is `<Program Files>\ScryerHotfixSessionCopy\`.
  Only administrators can create folders in Program Files, so no other
  account can plant it before the install (measured: `Users` have read and
  execute only). The install removes an earlier copy, but refuses one that
  holds a link or isn't owned by Administrators, SYSTEM or TrustedInstaller.
  It then creates the folder anew with a fixed, non-inherited access list,
  and checks the list after creating it:
  - the folder, its script, `client.txt` and `work\`: Administrators and
    SYSTEM only;
  - `out\`: the installing user can also read it, and delete (not create)
    its files. The sync removes the copy (about 9 MB) as soon as it has read
    it. Measured with a test folder: a file could be read and deleted, and
    creating a file or folder, or overwriting one, was refused.
- **The task.** It is registered with `-Force`, which replaces any task of
  that name that another account created in the root folder. Then its whole
  access list is set: Administrators and SYSTEM full, the user read and run.
  The task's owner is not reset. An account that recreates the task in the
  moment between unregister and register would stay its owner, and could
  start or delete it, but not change what it runs as SYSTEM (source-read;
  rated low).
- **The script that runs as SYSTEM.** It takes no arguments.
  - It refuses a link or junction anywhere from the drive root to the
    session file, checked before and after the copy (measured with junctions
    on a test folder).
  - The file's process ID must be a running `Wow*.exe` in the client folder
    (measured: PID 4 and unrelated processes are refused). Any account can put
    an exe there, so this is only a sanity check.
  - The shadow copy goes to `work\`. It must parse as a DBCache file, entry
    by entry, and only its whole entries are written to `out\`; anything
    else is deleted.
  - That parse is what protects against a swapped path. If the path is
    switched to another file between the link checks and the copy, the
    snapshot of that file is taken as SYSTEM, but it reaches no reader
    unless it is itself a DBCache file. Copies over 256 MB are refused.
- **No elevated route.** An elevated Scryer doesn't copy the session. It
  also doesn't write or remove `DBCache-scryer-session.bin` in WTL's caches
  folder: that folder is under the data root, and an administrator writing
  or deleting through a junction there is a known route to administrator
  rights. A stale copy left by an elevated sync is removed by the next
  normal one.
- **Not covered.**
  - The installing user's own unelevated processes can still change Scryer's
    files before an elevated `install`, as with any program a user runs as
    administrator. UAC between one account's normal and elevated sides is
    not a security boundary.
  - `scryer.toml` decides the client folder written to `client.txt`. If
    other accounts can change the data root, they choose which folder the
    task copies from. The script still publishes only DBCache-format data,
    so the most they can do is feed the sync fake hotfix data. Any account
    can also do that from the client folder itself: it can run its own
    `Wow*.exe` there, holding a newer session file.
  - An elevated Scryer refuses every command except `version` and
    `hotfix session-copy install|uninstall|status`, unless `--allow-elevated`
    is given. Other commands start programs that `scryer.toml` names
    (`python`, `luacheck`) or that Windows searches for (`git`), and another
    account that can change `scryer.toml` would choose what runs as
    administrator. It is a flag, not an environment variable: the user's
    unelevated processes can set the environment an elevated terminal
    inherits, but not the command the administrator
    types.
  - An elevated Scryer doesn't load the `[modules] extra_paths` modules that
    `scryer.toml` names; it loads built-in modules only, and doctor shows a
    warning. Without this, another account could add a module to a
    `scryer.toml` it can write, and its code would run as administrator
    during `install` (measured unelevated: a planted module's code ran).
  - On a machine where every session is elevated (UAC off, or the built-in
    Administrator), the session copy never runs: an elevated sync does not
    copy the session.
  - The rest of an elevated `scryer sync` writes the data root as
    administrator, as it did before this feature. Run sync from a normal
    terminal.

No patch-note or hotfix report files are written. What changed is a query:
`patch_diff` and `hotfix_diff` return the changes as data, and the agent
reports from them.

## Checks

```
python -m tests.eval.check_extract --reference <wow-datamine checkout> [--pairs A:B,...] [--builds B,...]
python -m tests.eval.check_isolation --forbid <folder>
python -m tests.eval.check_pipeline
```

`check_extract` runs a reference wow-datamine checkout's own
`diff_builds.py --no-contamination`, `diff_hotfixes.py --no-attribution
--no-contamination` and `render_patchnotes.py --since --no-icons` in a child
process over that checkout's `out/`, with their output in a temporary folder,
parses what they write and compares it with `patch_diff` and `hotfix_diff`
over `data_root/out/`: changed tables and each table's added / removed /
changed / row counts, the totals, schema-changed tables and their reasons,
spells by reachability (skipped for a pair whose build has no `wow.db` in
`data_root`, see the retention plan in data.md), files, encryption, file contents and GameTables. With WTL
running, a wave's push IDs are compared with a window computed from WTL's
live list (local time converted to UTC, after the snapshot folder's time, up
to the overlay's extraction). The reference `render_patchnotes.py`'s own push
count is printed, not compared: it reads the times as UTC and counts every
record WTL saw after the snapshot, including later hotfixes. The check fails
if any file under either `out/` or the reference's `reports/` changed.

`check_isolation` runs every tool, doctor and `scryer sync --dry-run`
under an audit hook that records any file open, directory listing, SQLite
connection or subprocess touching a forbidden folder. `check_pipeline` runs
the pipeline's sod_tags and spell_reach checks against the newest extracted
`wow.db`.

Measured 2026-11-27, WTL up, wave 1.60.1.70532 since 20261021: 33 real push
IDs (544 records) from `hotfixes.csv`, the same 33 from the live list;
`render_patchnotes.py --since` run the same day attributes 1,283.

## Known limits

- `check_extract` needs a wow-datamine checkout whose `out/` holds the
  builds being compared: the scripts come from that repository, the extracted
  builds have to be extracted or copied in. Without such a checkout it cannot
  run; the unit tests in `tests/test_extract.py` do not depend on it.
- Push IDs in a wave can be checked only with WTL running.
- The local-to-UTC conversion uses this machine's time zone; a WTL run on a
  machine in another time zone is not covered.
- `hotfixes.csv` is WTL's list as of the extraction; records WTL saw later are
  not in it.
- A content-key diff exists only for pairs measured with WTL running (patch
  day measures the new build against the retained build before it).
- Spells by reachability need both builds' `wow.db`: for a pair with an older
  build that keeps only CSVs (retention plan) the spell partition is NOT MEASURED, or
  covers only the added and changed spells (`removed_spells_unmeasured`).
- A hotfix cache capture sees only what the client wrote to disk: a session
  that is not followed by a capture before the next exit rewrites the file
  leaves no copy of its intermediate state. Push order is still exact; the
  time a push arrived is bounded by the captures around it.
- Only DBCache format version 9 is parsed. A capture of another version is
  stored, and its notice says the entry diff is NOT MEASURED.
- The per-table session files next to the cache (`<Table><pid>.tmp`, magic
  `FCHT`) are not captured.
- Row keys follow `diff_hotfixes.key_index`: the `ID` column, else the
  column the `.dbd` marks `$id$`, else column 0; the `.dbd` is read from
  `vendor/WoWDBDefs`, so a missing clone changes the key of tables whose ID
  column is not named `ID`.
