---
name: logs
description: Warcraft Logs reports and the user's own combat log files of WoW Forever raids with Scryer's logs tools. Use for any warcraftlogs.com link or report code, for "parse my combat log" or "my last pull", and for "why did we wipe", "what was my DPS", "who died to what", damage, healing, casts, buff or debuff uptimes, dispels and interrupts of a logged fight, parses, percentiles and rankings, characters or guilds on Warcraft Logs, and "how close was my DPS to my sim". Never fetch a Warcraft Logs page, and never quote a parse or a number from memory or a website.
---

# Warcraft Logs reports and combat logs (Scryer)

Two sources:

- The user's own combat log on this computer: `logs_local_parse`. Free, needs
  no API client. Use it first for "my last pull", "my log" or tonight's raid
  when no report link is given.
- A Warcraft Logs report: the other tools, with the user's own API client. Each
  new read costs about 1 of the user's hourly points; a repeat is free. Use it
  for a link, someone else's raid, and for buffs, debuffs, dispels,
  interrupts, single events, parses and guilds.

| You want | Call |
|---|---|
| A report's fights, kills and wipes, players, NPCs | `logs_report report=<link or code>` (start here) |
| Damage, healing or damage taken | `logs_table report= fights= type=DamageDone` (`Healing`, `DamageTaken`) |
| One player's spells | the same with `source=<name>` |
| Every spell of the raid | the same with `view=Ability` |
| Who died, when, to what | `type=Deaths` |
| Buff or debuff uptimes | `type=Buffs` / `Debuffs` (`source=` narrows it to one player, `enemies=true` shows the enemies' side) |
| A fight at a glance | `type=Summary` |
| What led to a death, when a cooldown was used, the order of casts | `logs_events report= fight= from_s= to_s=` with `target=`, `source=` or `type=` |
| Gear and enchants at the pull | `logs_events report= fight= type=CombatantInfo` (its `buffs` lack most raid buffs: never call one missing from it) |
| How a raid parsed | `logs_rankings report=` |
| One player's parses | `logs_rankings character=<name> report=` (`metric=hps` for a healer; `encounter=` for one boss) |
| The best of a spec on a boss | `logs_rankings encounter=<encounter_id> player_class= spec=` |
| A character's guilds and newest reports | `logs_character character=<name> report=` |
| A guild's reports, ranks, attendance | `logs_guild report=` (`zone=`, `nights=`) |
| Points left, sign-in state | `logs_status` |
| The boss attempts in the newest local log | `logs_local_parse` (start here for a local log) |
| A local attempt: one row per player | `logs_local_parse fights=last` |
| One player's spells in it | the same with `type=DamageDone source=<name>` (`Healing`, `Casts`) |
| What hit the raid; who died to what | the same with `type=DamageTaken view=Ability`; `type=Deaths` |
| A player's DPS against a sim of their gear in that fight | `logs_vs_sim player=` (newest local log, last boss; `log=`, `fight=`), or with `report=` |
| A player's casts and opener against the sim's rotation | the same: read `casts` |
| Trash, a dungeon or a target dummy | `logs_local_parse time=21:38-21:43`, or `fights=all` for the whole log |

Choosing:

- `fights`: IDs from `logs_report`, or `kills`, `wipes`, `encounters`, `last`
  (the last boss attempt), `all`. Compare attempts with one call per fight:
  several fights in one call are added together.
- Filter instead of reading everything: `source`, `target`, `ability`,
  `source_auras` / `target_auras` (spell IDs), `until_deaths`, or `filter`, an
  expression in the site's query language (`ability.id = 11661`). Take names
  and IDs from an answer; never guess one.
- `logs_local_parse` counts its fights from 1 in each log, so its IDs are not
  the report's. Match a log and a report by `encounter_id` and start time.
- `logs_events` answers when and in what order; take totals from
  `logs_table`. Narrow it to a player and some seconds before reading on, and
  follow `next_offset` (free) before `next_from_s` (a point). Ask the user before
  reading more than one page.
- A percentile is only as good as its metric: say which one it is. Never rank
  a healer by `dps`.
- `logs_vs_sim` sims the gear and talents of that fight, not today's: use it, not
  `sim_gear`, to compare with a log. Without `player=` it takes the user's own
  character. When `race_from` is the sim's preset, ask for the race or say it is
  assumed.
- For a wipe: `Deaths` first, then `DamageTaken` with `view=Ability`, then the
  boss's health in `logs_report` (`boss_health_pct`).

Answering:

- Always give the `source_url` of a report, or the name of the local log.
- Quote `total` and `per_second`: they are what the site shows.
  `total_reduced` left out pets and totems where it was checked.
- `top_abilities`, `top_targets` and `top_sources` hold five at most and need
  not add up to the total.
- Give a `logs_vs_sim` gap with both DPS numbers, the sim's ± and iterations, and
  what differs: targets, deaths, `active_pct`, `not_simmed`. It is a gap, not a
  grade; compare gaps only between similar fights.
- With `sim_as_buffed`, split the gap: `from_buffs` is what missing buffs and
  consumables cost (name the ones in `without`), `left` is the rest. Never say how
  much of `left` one cause explains. A report has no such split: when the user
  has the local log of the fight, use `log=`.
- `casts` compares counts, not decisions: name the abilities furthest from the sim
  and what may explain it (targets, not tanking, movement, a death) before
  calling anything a mistake.
- Give the finding, not the table: what stands out and what to change.
- `name_from: report` or `log` means the user's client data lacks the name;
  `client_name` means it says otherwise. Both are normal for new bosses.
- `private: true` data stays in the conversation: never in artifacts, shared
  documents or `kb_record`. The same goes for a local log's player names,
  unless the user asks to share them.

Limits:

- Rankings use the hour's database points, a small pool of their own. When they
  are refused, give the reset time; tables and events still work. Never page
  through a ranking to collect it.
- A local log gives no buff or debuff uptimes, dispels, interrupts
  or boss health. Say so; do not estimate them.
- `logs_vs_sim` compares damage only, for the builds `sim_status` lists: no
  healing, no threat. Do not sim another build in place of a refused one.
- At the points limit, offer `logs_local_parse` when the raid is in a local log.
- A query refused for its cost: tell the user the `estimate` and pass
  `max_points` only when they agree. At the hourly limit, give the reset time
  and stop.
- No API client stored: pass on the `next_step`. Never ask for the ID or
  secret in chat.
- The user's own private reports need their sign-in: pass on the `next_step`, a
  command they run. Other people's private reports are refused; do not look for
  a way around it.
- `logs_cache_purge` only when the user asks.
- An addon or overlay may use what was worked out from Warcraft Logs data, with
  the source named; it may not show their tables or rankings substantially
  unchanged (terms, 5d). Sims, best-in-slot lists and the user's own combat logs
  are not Warcraft Logs data: these terms do not limit them.
