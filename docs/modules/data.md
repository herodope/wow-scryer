# data module

The user's own extracted game data in `<data_root>/out/<build>/`:
`wow.db`, the CSVs and `manifest.json`, written by the extraction pipeline
(`scryer/datamine/`, the extract module). Scryer ships no game data.

## Tools

| Tool | Does |
|---|---|
| `data_resolve` | kind (spell, item, npc, quest, map, area, faction) + ID or name -> ID, name, shipped / hotfix_only status, key fields |
| `data_query` | one read-only SELECT against a build's `wow.db`, with the query rules the statement touches |
| `data_history` | one record across the retained Forever builds: rows added, removed and changed, old -> new |
| `data_schema` | table list; one table's columns, foreign keys, unverified columns, enum columns, array columns and inbound references; one column's enum entries; the query rules |

Every tool takes `build` (default: the newest Forever build with a `wow.db`)
except `data_history`, which reads every retained build. Row values are
`measured`; decoded enum names and relations are `source-read` (they come from
column definitions). `full=true` lifts the caps: 100 rows (`data_query`
returns up to 5000 with `full`), 10 name matches, 60 history changes,
40 inbound references.

## Reading wow.db

- Unprefixed tables are the live view (shipped plus hotfixes), `plain_` is as
  shipped, `gt_` are GameTables. A DB2 the build ships empty has no table.
- `wow.db` is opened per call with a `file:...?mode=ro` URI, and ATTACH and
  DETACH are denied by the authorizer. No handle is held between calls, so
  `build_db.py` can replace the file during `scryer sync`.
- `data_query` accepts one SELECT or WITH statement and refuses a query with
  neither LIMIT nor WHERE over a table above 10,000 rows (aggregates without
  GROUP BY pass). A statement is interrupted after 30 s, and no single string
  or blob value may exceed 16 MB (`db.limit_query`), so a runaway recursive
  CTE ends with an error instead of holding a worker thread and the file.
- `data_history table=` and `column=` take names of letters, digits and `_`
  only; anything else is refused before it reaches SQL or a CSV path.

## Query rules

The rules live in `scryer/modules/data/references/query-rules.md` (one
source per topic). `data_query` returns the sections a statement touches,
with the reason each applies:

| Section | Returned when |
|---|---|
| `rule2` | a WHERE names some suffixes of an array column, or the error is `no such column` for an array base |
| `rule3` | a result column is marked unverified in the column definitions |
| `rule4` | a result column has an enum gated on another column (Item.SubclassID on ClassID) |
| `rule6` | an absence pattern (LEFT JOIN ... IS NULL, NOT IN, NOT EXISTS) |
| `rule7` | `no such table`, or 0 rows |
| `rule8` | the query reads Item, ItemSparse or ItemSearchName |
| `rule9` | the query reads spell tables without joining `sod_tags` or `spell_reach` |
| `rule1` | the query scans `sqlite_master` or `pragma_table_info` |
| `prefixes`, `join:*` | `plain_`/`gt_` tables; SpellEffect without EffectIndex; quest, creature, zone and lighting tables |

The first three come with their text; the rest name the section, which
`data_schema conventions='<id>'` returns. `conventions='all'` returns the
whole `## Rules` section.

## Column metadata: WTL, else WoWDBDefs

Relations, unverified columns, comments and enum/flag/colour mappings come
from WTL when it is reachable (`/dbc/header/<t>?build=`,
`/dbc/relations/<T::C>`, `/dbc/meta/getMappings?tableName=&build=`). When WTL
is down they come from the `<data_root>/vendor/WoWDBDefs` clone, read by
`dbdefs.py` the way WTL reads it, and the answer says `WoWDBDefs`.

- `/dbc/relations` and `/dbc/meta/getMappings` do not depend on the build WTL
  has loaded (source-read: `RelationController.cs`, `MetaController.cs`).
  `/dbc/header` loads the table for the requested build. WTL answers it for a
  build it has not loaded (measured: `build=1.60.1.70959` with 1.60.1.71139
  loaded), but whether that answer reflects the other build's own layout is
  NOT MEASURED: those two builds share every layout hash. For any build other
  than the loaded one the column list comes from WoWDBDefs.
- The version block of a `.dbd` is picked by the table's layout hash from
  `manifest.json`, then by build.
- Enum entries tagged with a build are kept only when the tag matches the
  build, as `getMappings?build=` does. `BuildRange.Contains` compares
  expansion, major and build number, not the minor version.
- Decoding: a gated enum without its gate value comes back as
  `gated on <Table::Column>`, colour byte order is
  not asserted, unnamed flag bits are reported.
- The WTL probe result is kept for 60 seconds; a stopped WTL costs one short
  timeout per minute, not one per call.

Check the fallback against WTL with:

```
scryer data check-meta [--build B] [--tables A,B] [--all]
scryer data check-meta --build B --wtl-cache <out/<build>/.enrich-cache>
```

Live mode compares headers (columns, foreign keys, comments, unverified
columns, inbound relations), every mapping with its entries, and the full
`/dbc/relations` map. Cache mode compares headers only, against the
`/dbc/header` answers saved in an `.enrich-cache` folder; those may predate
the clone's current commit.

## Builds and retention

```
scryer data builds              # every out/ folder and the NOT RETAINED builds
scryer data prune [--keep 3]    # the retention plan; removes nothing
```

A Forever build captured in `builds.json` (live product only)
with no `out/` folder is NOT RETAINED: `data_history` lists it and cannot
split changes across it. The retention plan: the `keep` newest Forever
builds stay in full; older ones drop `wow.db` and keep their CSVs,
`manifest.json` and hotfix snapshots; beta folders are dropped; the newest
SoD reference build stays (`sod_tags` reads it); everything else is outside
the plan and stays. `prune` prints the plan with sizes and removes nothing.

## Resolve

| Kind | Table | Key fields |
|---|---|---|
| spell | SpellName | rank and description (Spell), levels (SpellLevels), school (SpellMisc), SoD tag (`sod_tags`), reachability (`spell_reach`; the root is named for `skill_line` and `item` roots, other root kinds stay raw IDs) |
| item | Item + ItemSparse, else ItemSearchName | class, subclass (gated on class), inventory type, quality, item level, required level |
| npc | Creature | title, classification, type, family |
| quest | QuestV2 | ID only: the client data has no quest names; quest line when there is one |
| map | Map | directory, instance type, map type, expansion, max players |
| area | AreaTable | continent, parent area, exploration level |
| faction | Faction | description, parent faction, reputation index, expansion |

A name matches exactly (case-insensitive) first, then as a substring,
shortest names first. `shipped` means a row in the `plain_` table (for items:
`plain_ItemSparse` or `plain_ItemSearchName`); `hotfix_only` means live but
not shipped.

## Literal IDs in addons

`scan_addon` (api module) calls `ids.validate` in-process: the first numeric
argument of a spell or item API call is looked up in the default build's
SpellName, or Item / ItemSparse / ItemSearchName. A missing row, or a spell
tagged `sod_rune` / `sod_book_candidate` and not live, is an `ID` finding
(a lead, not blocking).

## Known limits

- `data_history` keys rows on the table's `ID` column and compares builds
  pairwise; a row whose ID changed shows as removed plus added. Hotfix
  snapshots inside a build are not part of it.
- No rendered tooltips: resolve reads `wow.db` only.
- `rule5` (pass `build=` to the meta routes) is applied by Scryer itself and
  never returned.
