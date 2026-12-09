# scryer sync

What to do when a new Forever build lands, on a downtime with hotfixes only,
and after the diff. `scryer sync` runs steps 3-10 of the checklist in order
(`--dry-run` first walks the plan and changes nothing); `scryer extract run
<step>` runs one step on its own. Paths below are under `data_root`.

Both forms of `scryer sync` start by capturing the client's hotfix cache
(`DBCache.bin`) into `hotfixes\captures\`; see
[docs/modules/extract.md](../modules/extract.md#hotfix-cache-captures).
Whether a new client build resets `DBCache.bin` is NOT MEASURED. To keep the
previous build's final hotfix state either way, run `scryer hotfix capture`
after Battle.net patches and before the first launch of the new build.

## Sync checklist

1. Let Battle.net finish patching, then **launch the game client once** so the
   local CASC index is complete. Skipping this yields partial extractions.
2. Close WoW and idle Battle.net. (A hotfix-only sync may run with WoW open,
   once WTL is running: see
   [docs/modules/extract.md](../modules/extract.md#hotfixes-while-wow-is-running).)
3. `fetch_builds`: capture the new `buildConfig` / `cdnConfig` into the data
   folder's `builds.json` **before anything else**. Unrecoverable if skipped.
4. `sync_refs`: clones/updates WoWDBDefs and TACTKeys and downloads the
   listfile into `vendor/`. This must happen **before** WTL's DBD directory
   is configured or used: `definitionDir` points at a clone that has to exist
   on disk first, and WTL silently falls back to the remote manifest if it
   does not.
5. WTL's `definitionDir` (in `vendor/wow.tools.local/config.json`) points at
   `vendor/WoWDBDefs/definitions`; start WTL with
   `scryer/datamine/run-wtl.ps1` (see [wtl-setup.md](wtl-setup.md)).
6. **Call `GET /dbc/updateDefs`** (the "Update WoWDBDefs & clear cache"
   button). This must follow `sync_refs` -- WTL caches definitions and
   will otherwise keep using the stale set from the previous build even
   though step 4 refreshed them on disk. With a local `definitionDir` this
   only reloads and clears; it downloads nothing.
7. Extract DBCs for the new build via the builds page (manual;
   `scryer sync` prompts for it and checks it with `/dbc/info`).
8. `extract_db2`, then `inventory`, then `extract_gametables`, then
   `build_db` (in that order -- GameTable discovery reads `files.csv`, and
   the database loads all three).
9. The content-key diff against the previous Forever build. **WTL must still
   be running**: `diff_builds.diff_contents` compares CASC content keys
   through `/casc/diff` and diffs changed Lua/XML/TOC files. That is the only
   check that sees a file rewritten under an unchanged FDID. It caches to
   `out/<to>/content_diff_<from>.json`, which `patch_diff` reads. Without
   that file `patch_diff` reports file contents as **NOT MEASURED**.
   `inventory` cannot see content-only changes: `files.csv` has no content
   hash.
10. New captures are in the data folder's `builds.json`; back it up with the
    rest of the data folder. Maintainer: `scryer extract run fetch_builds --
    --ship` copies them into the shipped `builds.json`, then commit that file
    (`scryer sync` prints the commands; it commits nothing itself).

## Hotfixes only (downtime with no new build)

Blizzard takes the realms down "for fixes" and the version endpoint still
serves the **same `buildConfig`**. Nothing was patched; the hotfix overlay
moved. The build-to-build diff has nothing to say, and `hotfix_diff` without
`since=` (overlay vs shipped client) answers the wrong question — it restates
every hotfix ever applied to this build, so today's wave is invisible inside
it.

Diff the overlay against **its own previous state** instead. The baseline is a
copy of `db2_hotfixed/` taken *before* the re-extract, so it must be made
first and cannot be recovered afterwards:

```
scryer sync --hotfixes
```

It copies `out/<build>/db2_hotfixed/` to `db2_hotfixed.snapshot-<YYYYMMDD>`
(file and folder times kept), then calls `/dbc/reloadHotfixes` and runs
`extract_db2 --restart` and `build_db`. The wave is then `hotfix_diff build=<build> since=<YYYYMMDD>`.
Both sides are live data, so in that answer the "before" rows are **the
previous live state, not the shipped build**.

- **Snapshot before extracting, always.** A re-extract overwrites
  `db2_hotfixed/` in place. Skip the copy and the previous live state is gone
  — the same class of unrecoverable miss as not capturing `buildConfig`.
  The copy goes to a `.partial` staging folder and is renamed only when it
  is complete, so an interrupted copy never becomes the baseline.
- **Exit the client before extracting.** WTL's `HotfixManager` globs the
  exact filename `DBCache.bin` and never the session buffer
  `DBCache.bin<pid>.tmp`, which the client holds under an exclusive lock, so a
  wave measured mid-session is a lower bound. A logout to character select
  does not write `DBCache.bin`; a clean exit does (measured 2026-12-02).
- **WTL can stay running across the client session.** WTL reads
  `DBCache.bin` only at startup and on `/dbc/reloadHotfixes` (source-read;
  no file watcher), so `scryer sync` calls that route before it extracts.
  Without the call, a WTL started before the session re-extracts the
  overlay it loaded at startup and misses the new wave (source-read).
- **A re-extract on an unchanged build is cheap enough to do whole.** The
  `/dbc/reloadHotfixes` call before every extract clears WTL's DBC caches, so
  every table is read fresh. A whole `scryer sync --hotfixes` (reload,
  extract, rebuild) took 32 s on 1.60.1.71346 (measured 2026-12-09). Before
  the reload, WTL served the exports from cache, and the extract alone took
  13 s. There is no reason to extract selectively.
- **Do not drive the wave diff off `/dbc/hotfixes/list`.** Scan every CSV.
  Measured on 69913: the list reported new records in **19** tables while
  only **8** tables' exported rows actually moved, and it named **5**
  `BroadcastText` records against **11** rows that appeared.
- **`firstDetected` is when WTL first saw a record, not when Blizzard pushed
  it.** It is an upper bound on push time. The wave page uses the baseline
  directory's mtime as the cutoff and says so; do not present the window as
  push times.
- After a manual re-extract, re-run `build_db`: the database describes the old
  overlay until you do. `write_manifest()` carries forward the keys it does
  not own, and `inventory` recomputes a missing baseline from `files.csv`.
  `inventory` on a hotfixes-only sync prints its "file set did not change"
  banner; that is the correct result, not a failure.
- **`build_db.py` refuses while the extraction has failed tables.** When
  `manifest.json` lists a table with resolution `error`, it exits 2 and names
  them: their CSVs, if any, are from an earlier run. Re-run `extract_db2.py`
  (without `--restart` it retries only the failed tables), or pass
  `--allow-errors` to build anyway.
- **`build_db.py` cannot replace `wow.db` while another program holds it
  open.** Windows holds the file open even for a read-only connection,
  `os.replace` fails with `WinError 5`, and the rebuilt database is left as
  `wow.db.tmp`. Scryer's data tools open `wow.db` per call and hold no handle
  between calls; close any SQLite browser on the file, then re-run.

## Two products on one build ID

A build ID can ship on more than one product. 1.60.1.70245 and 1.60.1.70532
each shipped on both `wowf` (flavor folder `_forever_`) and the beta
(`wow_classic_beta`, flavor folder `_classic_beta_`), with the same version
string and a different `buildConfig`.

`config.PRODUCT_CODE` is `wowf`, the live game. The beta is the other product.

- **`builds.json`**: run `scryer extract run fetch_builds -- --product
  wow_classic_beta` for a beta build. Its entry is keyed `wow_classic_beta:<buildId>` and carries a
  `product` field, so it cannot shadow or block the `wowf` entry for the same
  ID. `scryer sync` ignores those entries when picking the previous build.
- **`out/`**: extract the other product under the bare version, because every
  WTL route takes the bare version. Once its diffs are written, rename the
  folder to `out/<product>-<version>/`. That name fails the Forever version
  pattern, so no default or previous-build lookup picks it up, and Scryer's
  data tools never read it (they answer for Forever builds only). Beta builds
  are not retained (see the retention rule in [repo-layout.md](repo-layout.md)).
- **WTL's `config.json`** names one product (`wowProduct`). Extracting a beta
  build means switching it to `wow_classic_beta`, and back to `wowf` after.
- **WTL's own caches** are keyed by bare version: `dbcs/<version>/` and
  `manifests/<version>.wtlm`. Rename them to the same `<product>-<version>`
  label. Otherwise a second product on that version is served the first
  product's DB2s and manifest. WTL writes a manifest for the loaded build when
  none exists for its version.
- To re-run a WTL-backed step for a labelled build, rename all three back to
  the bare version first.

### Hotfix caches with the same header build are merged

WTL loads every file named exactly `DBCache.bin` under the install, plus
`caches/*.bin` in its own folder. It merges all caches whose header carries
the same build ID into one overlay. This is source-read, not measured:
`HotfixManager.LoadCaches` and `ParseCache` key readers on the header build,
and `CombineCache` folds each further file into the existing reader.

When two products' clients are on the same build ID, a hotfixed extraction of
either one therefore returns both products' hotfixes combined, with no error.

- **Before starting WTL for one product, move the other product's
  `DBCache.bin` out of the install.** Check that the header build of every
  `DBCache.bin` left under the install is the one you mean to extract. The
  header build is the little-endian uint32 at byte offset 8, after `XFTH`
  and the format version.
- **Restore the moved file afterwards** and compare hashes. The client reads
  it on its next login.
- **`hotfixes.csv` cannot tell the two products apart.** WTL files each push
  once, under the first cache that showed it, and both products report the
  same version string. Attribute a push by its `firstDetected` time, which
  says which cache delivered it first. A push filed under one product can
  still be live on the other.

## After the diff

`scryer extract run check_findings --build <version>` re-tests the dated
predictions in the findings record that scryer.toml's `findings` names (a
local markdown file with a `## Findings to verify` section, not part of the
repository). Without it the script exits with a message. RESOLVED or
FALSIFIED findings are updated there by hand.
