# api module

The WoW UI API index (`api.db`) and the tools that read it.

## Tools

| Tool | Does |
|---|---|
| `api_lookup` | exact record by name; `kind` get (default), type, fx |
| `api_search` | full-text search; `mode` text (default), ns, event, systems, stats |
| `secret_check` | secret predicates, preconditions, payload flags, aspects for names, plus matching rule lines; or every API carrying one `flag` (and `value`) |
| `code_rules` | the reference sections matching a topic; no topic lists the headings |
| `scan_addon` | static scan of an addon folder, with a required next step when it finds blocking issues |

Every result is the standard envelope. `build` is the index's client build
from its stamp. Lookups report `status` blizzard, supplemental_only (then
`verified` is `unverified`) or none.

## The index

`api.db` holds:

| Table | From |
|---|---|
| `api`, `api_fts` | Blizzard_APIDocumentationGenerated, run through Lua (lupa) |
| `secret_flags`, `secret_predicates` | the same files: every predicate, precondition, aspect and anchoring flag |
| `supp`, `supp_fts`, `supp_meta` | supplemental records, each with a `source` tag (see NOTICES.md) |
| `scryer_meta` | build stamps: `index_build`, `framexml_build`, `ui_source`, `ui_source_ref`, `ketho_commit`, `wiki_cache`, `scryer_version` |

Tools read `data_root/api.db` (a local rebuild) while its `index_build` stamp
is newer than the shipped index's, else the index shipped in
`scryer/modules/api/data/`. A `git pull` that ships an index as new as the
local one switches back to the shipped index; doctor names a local rebuild it
no longer uses.

During `scryer sync` (step 4) the rebuild runs only when the shipped index is older
than the new build and a local rebuild is set up (the Ketho clone in
`data_root/cache/vscode-wow-api` and `lupa`); otherwise the step says which
is missing and that `git pull` brings the maintainer's index for the build.
`--ship-api` (maintainer) always rebuilds.

## Rebuilding

```
scryer api build-index [--build 1.60.1.71139] [--source auto|wtl|gethe] [--offline] [--ship]
```

One command rebuilds the index and the FrameXML supplemental from the same UI
tree, so the two always describe the same build:

1. `--source wtl` (and `auto`): `scryer api dump` fetches every
   `Interface/AddOns/Blizzard_*` file listed in the build's `files.csv`
   (`<data_root>/out/<build>/files.csv`, written by `inventory.py`) through WTL
   `/casc/fdid`, into `data_root/ui-source/<build>/`. A dump is complete only
   when every listed file arrived; an incomplete one stays in
   `<build>.partial`. WTL must already be running; Scryer never starts it.
2. `--source gethe` (and `auto` when WTL is down or the dump is incomplete):
   the clone in `data_root/cache/wow-ui-source`. Its build comes from the
   commit subject (`1.60.1 (71091)`); a clone at another build prints a
   warning.
3. Supplemental inputs: the Ketho clone in `data_root/cache/vscode-wow-api`
   and the wiki page cache in `data_root/cache/wiki`. Without `--offline`,
   pages missing from the cache are fetched from warcraft.wiki.gg one at a
   time. Cached pages, `.missing` markers and the cached category lists are
   never refetched; to pick up wiki edits, move the cache folder aside and
   rebuild without `--offline`.
4. Work happens in `data_root/api-build/<build>/`. The result goes to
   `data_root/api.db`, or with `--ship` (maintainer) to the shipped index.
   It is copied to a staging file beside the target and swapped in with one
   rename, so a lookup during the install reads the old index or the new one.
   On Windows the swap waits up to 5 seconds for an open lookup to finish; if
   the target stays open, or the copy fails, the build stops and the old index
   is kept. Then `references/systems.md` and the generated tables in
   `references/secret-values.md` are rewritten. A `RE-CHECK` warning means
   Blizzard reworded a unit predicate: update `EXEMPT` and `PLAYER_EXEMPT`
   in `secrets.py`.

FrameXML records from a client dump have no web URL; their `url` reads
`client <build> Interface/AddOns/<path>:<line>`.

Needs `lupa` (`python -m pip install lupa`); the MCP server does not.

## Checking a rebuild

```
scryer api diff OLD.db NEW.db --json -o diff.json
scryer api regress OLD.db [NEW.db] --expect diff.json
scryer api regress OLD.db [NEW.db] --official-only
```

`regress` runs a seeded sample of lookups on both indexes and classifies each
case. `changed` is a regression to investigate; `source_moved` means only the
FrameXML URL or line moved. `--old-script` runs a standalone `wowapi.py` for
the old side instead of Scryer's lookup.

## Libraries reference

`references/libraries.md` (`code_rules libraries`) documents the common
embedded libraries: LibStub, CallbackHandler, the Ace3 modules,
LibSharedMedia-3.0, AceComm-3.0 with ChatThrottleLib, AceSerializer,
LibSerialize, LibDeflate, LibDataBroker-1.1 and LibDBIcon-1.0. Each entry
gives the use case, the API with file:line in the release read, links to the
library's docs, and its Forever status (`.toc` Interface list and a scan
against the index). It is hand-kept: re-read the library source and re-scan
when a library or the client build changes.

`data/libraries.toml` is the library catalog: the same core libraries
(LibStub, CallbackHandler-1.0, the Ace3 modules, LibSharedMedia-3.0,
LibDataBroker-1.1, LibDBIcon-1.0) with their folder names, the globals they
set, the release read, the Forever `.toc` and scan status, and LIB findings
reviewed as harmless (matched by kind, api and file name). scan_addon uses
it: a global of an embedded catalog library is not a VERIFY lead, and a
reviewed LIB finding carries its note. The addon module's `.luacheckrc`
declares those globals. A library counts as embedded when a folder with one
of its names is inside a library folder; one loaded only as a separate
addon (`## Dependencies`) is not detected.

```
scryer api libraries             # the catalog
scryer api libraries <addon>     # the catalog libraries an addon embeds
```

Refresh an entry the way the file header says: read the new release, scan
its Lua with `scryer api scan <folder> --no-house`, review each finding, and
update the entry and `[meta]`.

## House rules

General code rules ship in `references/`. The user's own rules live in their
profile (see `profiles/example/`): `rules.md` sections are returned by
`code_rules` as doc `house`, and `profile.toml` `[[scan.style]]` entries add
STYLE checks to `scan_addon` when `house_rules` is on.

## Known limits

- `scan_addon` is static: aliased locals and dynamic calls are not traced;
  MOVED and VERIFY are leads. Literal spell and item IDs are checked only as
  the first argument of a spell or item API call (`GetSpellInfo(6343)`, not
  IDs kept in tables), through the data module when it is active, against
  the default extracted build; ID findings are leads. Without the data
  module the note says NOT MEASURED.
- Embedded library folders (`Libs`, `libs`, `Lib`, at any depth below the
  scanned folder; `scan.LIB_DIRS`) get only the MISSING, MOVED, EVENT and
  SECRET checks, reported as LIB and never blocking: no STYLE, house rules,
  NIL, VERIFY or ID checks. A library folder with another name
  (`Libraries/`) is scanned as the addon's own code. Library APIs are not in
  the index: a call into an embedded library shows as VERIFY in the addon's
  own code.
- The hand-written tables in `secret-values.md` (setters that take secrets,
  anchoring getters) are not regenerated; check them after a rebuild.
- GlobalString names come from a retail snapshot.
