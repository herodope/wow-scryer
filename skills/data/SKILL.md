---
name: data
description: WoW Forever game data from the user's own client extraction with Scryer's data tools. Use for any spell, item, NPC, quest, zone, map or faction question, any spell or item ID, "what changed between builds" for a record, hotfixes, and SQL over the extracted client tables. Never quote an ID or a value from memory.
---

# Game data (Scryer)

The data is the user's own extraction of their client, per build. Memory of
other WoW versions is wrong here: Forever reuses and changes IDs.

| You have | Call |
|---|---|
| An ID or a name (spell, item, npc, quest, map, area, faction) | `data_resolve kind query` |
| How a record changed across builds | `data_history id kind=` (or `table=`, `column=`) |
| What a whole patch or hotfix changed | `patch_diff` / `hotfix_diff` (the patchday skill) |
| A question that needs SQL | `data_schema table=` first, then `data_query sql` |
| Which tables exist | `data_schema contains="spell"` |
| What an enum or flag column means | `data_schema table= column=` |
| The rules for reading this schema | `data_schema conventions=all` |

Reading results:

- `build` is the build the answer describes; say it. `hotfix_only` rows exist
  live but not in the shipped client.
- `data_query` returns `rules`: apply each one before answering (array
  columns, unverified columns, gated enums, SoD content, base rates).
- A missing table or 0 rows is often the real answer: the build ships that
  data empty. Say so; do not hunt for a substitute.
- Foreign keys come from `data_schema` (`fk`, `referenced_by`), never from
  matching a number across columns.
- `NOT RETAINED` builds were never extracted or were pruned: no answer for
  them, not "no change".
- A spell with a `sod_tag` of `sod_rune` or `sod_book_candidate` may be cut
  content; `reachable` 0 is not proof either way.
