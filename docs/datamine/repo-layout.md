# Pipeline and data layout

Where the extraction pipeline and its output live, the `wow.db` query surface
and the `manifest.json` resolution values.

## Pipeline (in the Scryer repository)

```
builds.json              # manifest index: buildConfig/cdnConfig per build (committed; the
                         # user's own captures are in <data_root>/builds.json, read with it)
sod_allowlist.json       # SoD tags known live in Forever (live_in_forever=1)
sod_manual.json          # hand-audited SoD tags no signal reaches
scryer/datamine/
├── config.py            # product code, build filter, paths from scryer.toml: SINGLE SOURCE
├── run-wtl.ps1          # launch WTL from the correct working directory
├── sync_refs.py         # pull WoWDBDefs / TACTKeys, download the listfile
├── fetch_builds.py      # poll the version endpoint, update builds.json
├── add_build.py         # load an older build into WTL from the CDN and extract it
├── extract_db2.py       # WTL HTTP -> CSV per table, plain + hotfixed
├── inventory.py         # file listing + magic-byte classification
├── extract_gametables.py# GameTables/*.txt -- NOT DB2s, see key-facts.md
├── sod_tags.py          # SoD annotation -> sod_tags in wow.db
├── spell_reach.py       # player reachability -> spell_reach in wow.db; patch-note partition
├── build_db.py          # CSVs -> out/<build>/wow.db, one queryable file
├── check_findings.py    # re-test the findings record (scryer.toml findings) against a build
├── diff_builds.py       # compare two build dirs (functions for patch_diff; a markdown CLI)
└── diff_hotfixes.py     # overlay vs shipped (functions for hotfix_diff; a markdown CLI)
tests/eval/pipeline_sod_tags.py, pipeline_spell_reach.py   # measured IDs, run by check_pipeline
```

Run a step with `scryer extract run <step>` (it runs the script with
scryer.toml's `python` and the same config), or directly with
`python scryer/datamine/<script>.py` from the repository root. `scryer sync`
runs them in order.

## Data (in data_root, outside the repository)

```
<data_root>/
├── scryer.toml
├── out/                     # extracted data, one folder per build
│   └── <version>.<build>/
│       ├── db2/*.csv           # plain DB2s, as shipped in the build
│       ├── db2_hotfixed/*.csv  # same tables with the hotfix overlay applied
│       ├── db2_hotfixed.snapshot-<YYYYMMDD>/  # an earlier overlay, hotfixes-only syncs
│       ├── hotfixes.csv        # push IDs + changed rows from Cache/ADB/enUS
│       ├── files.csv           # fdid, path, size, encrypted, content_type
│       ├── gametables/*.txt    # tab-separated, NOT DB2s, see key-facts.md
│       ├── content_diff_<from>.json  # content-key diff against an older build
│       ├── wow.db              # SQLite over all of the above, rebuildable
│       └── manifest.json       # row counts, layouthashes, metrics
├── vendor/                  # cloned third-party tools
│   ├── wow.tools.local/        # WTL (built with the .NET SDK); its config.json
│   ├── WoWDBDefs/              # WTL's definitionDir: vendor/WoWDBDefs/definitions
│   ├── TACTKeys/
│   └── community-listfile-withcapitals.csv
├── reports/                 # markdown from the diff scripts' own command lines
└── cache/extract/           # patch_diff / hotfix_diff result cache
```

Builds kept follow the retention rule: the 3 newest Forever
builds in full, older Forever builds without `wow.db`, the newest SoD
reference build (`1.15.*`) in full, no beta builds. `scryer data prune`
prints the plan and removes nothing.

## `wow.db`

`build_db.py` loads every extracted CSV into one SQLite file per build. The
CSVs remain the source of truth; this is a query surface over them, rebuilt
from scratch on each run and never updated in place.

| Prefix | Source | Meaning |
|---|---|---|
| *(none)* | `db2_hotfixed/` | the **live** view — shipped plus hotfixes |
| `plain_` | `db2/` | **as shipped** in the client |
| `gt_` | `gametables/` | tab-separated GameTables, **not DB2s** |

The prefixes exist so the comparison between live and shipped data is one query:

```sql
SELECT h.ID, h.Display_lang
FROM ItemSparse h LEFT JOIN plain_ItemSparse p USING (ID)
WHERE p.ID IS NULL;        -- 4,218 rows that exist only as live hotfix data
```

`gt_` is not decoration. `SpellScaling` exists both as a DB2 (204-empty in
this build) and as `SpellScaling.txt` in the GameTables, and they are
different things — an unprefixed load would collide the moment the DB2 stopped
being empty.

Two details worth knowing before querying:

- **Column names are sanitised.** `Corpse[0]` becomes `Corpse_0`, because
  brackets are alternative identifier quoting in SQLite and a column you have
  to escape carefully is a column nobody will query. Array foreign keys are
  still indexed: the array suffix is stripped before asking whether a column
  ends in `ID`, so `LightParamsID[3]` → `LightParamsID_3` is indexed.
- **Types are sniffed and declared as affinities**, so `WHERE ID = 6343`
  matches rather than silently finding nothing against TEXT `'6343'`. A
  mis-sniff degrades safely — SQLite stores a value that will not convert
  as-is.

Four derived tables follow the load: `sod_tags` and `sod_tags_coverage` (see
[sod-tags.md](sod-tags.md)), then `spell_reach` and `spell_reach_coverage`
(see **Player reachability** there). They are computed from the live tables
and annotate only.

At 1.60.1.69913: 1,263 tables, 3,844,494 rows, 4,210 indexes, ~317 MB, ~20s.
69876 and 69893 load 1,262 — they have no `TimeEventData`, which exists only
as hotfix data. `_build_info` records which build the file is for, so one
cannot be mistaken for another.

Ad-hoc questions go through the data tools (`data_query`, `data_schema`),
which open the file read-only per call, deny `ATTACH`, cap results at 100 rows
and refuse a query with neither `LIMIT` nor `WHERE` against a table over
10,000 rows (aggregates without `GROUP BY` are exempt). The join paths and
query rules are in `scryer/modules/data/references/query-rules.md`
(`data_schema conventions=all`): FK resolution through declared relations
rather than value matching, array-suffixed FK columns, unverified columns,
context-gated enums, base rates before signals, and that a missing table
usually means "not in this build".

## `manifest.json` resolution values

One per table, describing how it resolved against the **shipped** build:

| Value | Meaning |
|---|---|
| `ok` | 200, has rows |
| `empty` | 204 — defined but zero rows, in both variants. A success |
| `hotfix_only` | 204 plain, 200 hotfixed — exists **only** as live hotfix data |
| `not_in_build` | 404 in both variants — not present in this build |
| `error` | any other status pair: a 400, a 5xx or a transport failure in either variant, or one variant 404 and the other not. `error` field carries both statuses; `extract_db2.py` exits 1 |

On a re-extraction, a 204 or 404 deletes the table's CSV left by an earlier
run, so `build_db.py` never loads it. A failed export leaves the earlier file
in place and marks the table `error`.

`hotfix_delta` is set independently, from a content hash of the two CSVs, and
is true for `hotfix_only` tables as well as changed `ok` ones.
