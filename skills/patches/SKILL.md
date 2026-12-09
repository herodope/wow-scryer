---
name: patches
description: WoW Forever patches, hotfixes and patch notes from the user's own extraction with Scryer. Use for "what changed in this patch / build / hotfix / downtime", comparing two client builds, hotfix waves and push IDs, whether a build is extracted, and updating the extraction after a patch or hotfix downtime (scryer sync). Never describe a patch from memory or from websites.
---

# Patches, hotfixes and diffs (Scryer)

| You want | Call |
|---|---|
| Which builds are extracted, snapshots, WTL state | `extract_status` |
| What changed in the client between two builds, how many tables or rows | `patch_diff` (default: newest vs the retained build before it; section=summary, whose `totals` answer every count) |
| Rows of one table, or one kind (spell, item, npc, ...) | `patch_diff table=` / `kind=` |
| Every changed table, schema changes, spells by reachability, files, file contents | `patch_diff section=tables|schema|spells|files|contents` (only when the summary is not enough) |
| What Blizzard changed live in a build (hotfixes) | `hotfix_diff build=` |
| One hotfix wave (a downtime with no new build) | `hotfix_diff since=<snapshot date or build>` |
| One record across every build | `data_history` |
| Whether the client's hotfix cache is captured | `extract_status` (`hotfix_cache`) or `doctor` |

Reading results:

- `patch_diff` is shipped data only; hotfixes are `hotfix_diff`. Say which.
- `NOT RETAINED` builds between the two sides: the diff spans them and cannot
  say which build a change shipped in.
- Schema-changed tables have no field deltas: the columns may have moved.
- Spells `unreachable` means no player path was found (creature, server-side),
  not "cut"; `sod` means a cut Season of Discovery tier.
- `NOT MEASURED` (contents, files, push IDs) means not checked, never zero.
- A synthetic push ID (`*bulk*`, 2^24 + record ID) is a bulk load, not a push.
- Then `data_resolve` the IDs you quote.

`scryer sync` is the user's to run, in an interactive PowerShell window. Both
forms need the client launched once first (a new build's files, or today's
hotfixes), then WoW closed, Battle.net idle and WTL running
(`scryer/datamine/run-wtl.ps1`). `scryer sync --hotfixes` may also run with
WoW open, once WTL is running and `scryer hotfix session-copy install` was run
elevated once (the sync itself runs from a normal terminal): it copies the
running session's hotfixes, stops when nothing is
new, and extracts otherwise. `scryer sync --dry-run` first, then:

- new build: `scryer sync`. It prompts for one manual step in WTL (Extract
  DBCs on the builds page).
- downtime with hotfixes only: `scryer sync --hotfixes`. No manual WTL step:
  it snapshots the current overlay, re-extracts it and rebuilds `wow.db`.

Hotfix cache captures: `scryer hotfix capture` copies the client's
`DBCache.bin` into the data folder when it changed; `scryer sync` does it
first. With `hotfix_auto_capture = true` every Scryer call does it, and a
result can carry a note about new hotfix data with a next_step: tell the user
in a line or two and ask whether they want the full report
(`scryer sync --hotfixes`, then `hotfix_diff since=<date>`).

Never run extraction steps yourself unless the user asks.
