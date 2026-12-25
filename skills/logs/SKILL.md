---
name: logs
description: Warcraft Logs reports of WoW Forever raids with Scryer's logs tools. Use for any warcraftlogs.com link or report code, and for "why did we wipe", "what was my DPS", "who died to what", damage, healing, casts, buff or debuff uptimes, dispels and interrupts of a logged fight. Never fetch a Warcraft Logs page, and never quote a parse or a number from memory or a website.
---

# Warcraft Logs reports (Scryer)

The numbers come from the Warcraft Logs API with the user's own API client.
Each new read costs about 1 of the user's hourly points; a repeat is free.

| You want | Call |
|---|---|
| A report's fights, kills and wipes, players, NPCs | `logs_report report=<link or code>` (start here) |
| Damage, healing or damage taken | `logs_table report= fights= type=DamageDone` (`Healing`, `DamageTaken`) |
| One player's spells | the same with `source=<name>` |
| Every spell of the raid | the same with `view=Ability` |
| Who died, when, to what | `type=Deaths` |
| Buff or debuff uptimes | `type=Buffs` / `Debuffs` (`source=` narrows it to one player, `enemies=true` shows the enemies' side) |
| A fight at a glance | `type=Summary` |
| Points left, sign-in state | `logs_status` |

Choosing:

- `fights`: IDs from `logs_report`, or `kills`, `wipes`, `encounters`, `last`
  (the last boss attempt), `all`. Compare attempts with one call per fight:
  several fights in one call are added together.
- Filter instead of reading everything: `source`, `target`, `ability`,
  `source_auras` / `target_auras` (spell IDs), `until_deaths`, or `filter`, an
  expression in the site's query language (`ability.id = 11661`). Take names
  and IDs from an answer; never guess one.
- For a wipe: `Deaths` first, then `DamageTaken` with `view=Ability`, then the
  boss's health in `logs_report` (`boss_health_pct`).

Answering:

- Always give the `source_url`.
- Quote `total` and `per_second`: they are what the site shows.
  `total_reduced` left out pets and totems where it was checked.
- `top_abilities`, `top_targets` and `top_sources` hold five at most and need
  not add up to the total.
- Give the finding, not the table: what stands out and what to change.
- `name_from: report` means the user's client data lacks the name;
  `client_name` means it says otherwise. Both are normal for new bosses.
- `private: true` data stays in the conversation: never in artifacts, shared
  documents or `kb_record`.

Limits:

- Rankings, percentiles, event-by-event timelines, guild pages and reading the
  local combat log files are not available. Say so; do not estimate them.
- A query refused for its cost: tell the user the `estimate` and pass
  `max_points` only when they agree. At the hourly limit, give the reset time
  and stop.
- No API client stored: pass on the `next_step`. Never ask for the ID or
  secret in chat.
- `logs_cache_purge` only when the user asks.
- Never write an addon or overlay that shows Warcraft Logs data: its terms
  forbid it.
