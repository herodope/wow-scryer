# logs module

Warcraft Logs reports through its v2 API, with the user's own API client, and
the combat logs the game writes on this computer, which need neither the API nor
a client. Set the API up once: make a client in your Warcraft Logs account's API
settings, then store it with `python -m scryer.modules.logs.probe set-client`
from the Scryer folder. The user's own private reports also need
[a sign-in](#private-reports). The skill is `scryer:logs`.

| Tool | Answers |
|---|---|
| `logs_status` | state of the API client and the sign-in, points left, what is stored |
| `logs_report` | a report's boss fights, players, pets and NPCs, with their IDs |
| `logs_table` | one of the site's tables for chosen fights, with the site's own filters |
| `logs_events` | the events of one fight in order; each player's gear and part of their buffs at the pull |
| `logs_rankings` | percentiles of a report's players or of one character; the top of a boss |
| `logs_character` | a character's class, level, guilds and newest reports |
| `logs_guild` | a guild's newest reports, ranks in a zone, attendance, members |
| `logs_local_parse` | damage, healing, damage taken, casts and deaths from a local combat log; free, no API client |
| `logs_vs_sim` | a player's DPS in one fight next to a sim of the gear and talents they had in it |
| `logs_cache_purge` | deletes the kept answers of one report, or all |

They also run from the command line, from the Scryer folder:

```
python -m scryer.modules.logs.probe call logs_report "report=<report link>"
python -m scryer.modules.logs.probe call logs_table "report=<report link>" fights=last type=Healing
python -m scryer.modules.logs.probe call logs_local_parse fights=last
python -m scryer.modules.logs.probe call logs_vs_sim fight=last
```

| File | Holds |
|---|---|
| `refs.py` | report links and codes to `(code, host, fight)`; only `warcraftlogs.com` hosts |
| `client.py` | the query guard, access tokens and their renewal, one GraphQL request at a time |
| `signin.py` | the user's own sign-in in the browser |
| `credentials.py` | the API client and the sign-in, stored in the Windows Credential Manager |
| `ledger.py` | points spent this hour and what each query costs, shared by all Claude windows |
| `cache.py` | API answers kept on disk, with a size cap |
| `access.py` | a tool call's reads (cache, then query) and the error answers |
| `names.py` | the client data's names next to a report's own |
| `status.py` | `logs_status`, `logs_cache_purge` |
| `reports.py` | `logs_report`, and which fights, players and spells a text names |
| `tables.py` | `logs_table` |
| `events.py` | `logs_events` |
| `rankings.py` | `logs_rankings` |
| `people.py` | `logs_character`, `logs_guild`, and finding a character or guild |
| `combatlog.py` | which combat logs exist, their format, their encounters |
| `localparse.py` | `logs_local_parse` |
| `versus.py` | `logs_vs_sim` |
| `rotation.py` | the casts of a `logs_vs_sim` answer |
| `formats.py` | what the API's untyped answers hold, for `probe formats` |
| `probe.py` | live checks of the API, run by the user |

## Local combat logs

The client writes `Logs\WoWCombatLog-MMDDYY_HHMMSS.txt` while `/combatlog` is
on. `logs_local_parse` needs Advanced Combat Logging, and without `fights` or
`time` it lists the newest log's boss attempts and the other logs.

| Argument | Takes |
|---|---|
| `log` | part of a log's name, or the path of a `WoWCombatLog*.txt` file; empty is the newest |
| `fights` | IDs, `kills`, `wipes`, `encounters`, `last`, or `all` for the whole log, trash included (no rates) |
| `time` | a range in the log's clock instead of fights: `21:38-21:43` |
| `type` | `Summary` (one row per player), `DamageDone`, `DamageTaken`, `Healing`, `Casts`, `Deaths` |
| `view`, `source`, `target`, `ability` | how to group and filter the four middle types; `source=<player>` lists that player's spells |

Fight IDs count the log's own boss attempts, so they are not a report's.

### What is counted

Measured on four boss attempts (10 players) against the tables of the Warcraft
Logs report made from the same log. Damage done, healing, damage taken and casts
are equal to the point for every player, except for hits on charmed players in
one of the fights (below). The 11 deaths have the same killing blows and
overkill. Damage done per target, and hits, crits, ticks and misses for every
spell that players cast themselves, were compared on one of the four and are
equal too.

| Sum | Counts |
|---|---|
| damage done | `SWING_DAMAGE_LANDED` and the spell, periodic, ranged and damage shield events, from the raid's side to the other, less overkill. `SWING_DAMAGE` repeats the swings and is left out |
| damage taken | the same events on a player, overkill included, plus what was absorbed; pets are left out, friendly fire is not |
| healing | the amount less overheal, on players and pets, plus `SPELL_ABSORBED` for the shield's caster |
| casts | `SPELL_CAST_SUCCESS` of players, not of their pets |
| deaths | `UNIT_DIED` of players |

- Pets, totems and traps count for their owner, who is named in the unit info of
  the pet's own events and in `SPELL_SUMMON` and `SPELL_CREATE`. A row shows them
  as `pet`; the site puts them under the spell that summoned them.
- What was absorbed is the amount of the `SPELL_ABSORBED` lines, plus a hit's own
  absorbed amount when no such line precedes it. Soul Link is such a case.
- Charmed players: the log flags them as hostile. They stay on the raid's side
  here, so hitting one is damage taken and not damage done, and their own damage
  to a boss counts. The site did the same for one of two bosses' charms and
  counted hits under the other's as damage done, 17,504 of 602,026 in that
  fight. A note gives the amount when there is any.
- A fully blocked swing is a hit of 0, not a miss.
- The site's overheal also counts what is left of a shield when it ends (4,042 in
  one fight). `overheal` here is that of heals only.
- `UNIT_DIED` ends in 1 for a feigned death: 97 of the 98 in eight logs were
  hunters'. They are not counted, and the answer says how many there were.
- The `UNIT_DIED` line of a priest can come up to 15.1 s after the fatal hit, or
  twice; no other class had one over a second late in eight logs. It counts once,
  at the fatal hit.

NOT MEASURED against the site, because those fights held none:

- `DAMAGE_SPLIT` on a player (Blessing of Sacrifice): counted as damage taken by
  whom it hits.
- Environmental damage: counted as damage taken.
- Damage that an enemy's shield absorbed: shown as `absorbed_by_target`, not in
  the total.
- The one count of a priest's two death lines.

An event whose field count differs from the measured one is left out and
reported. When more than 1 % are, or the log's version is not 22, or advanced
logging was off, the answer holds no numbers. Damage and healing events the
parser does not know are named in the notes.

Buffs, debuffs, dispels, interrupts and boss health are not read.

### The files

`combatlog.index` reads one file as a stream and returns its header, its
encounters with the byte offsets of their first and last line, and who summoned
what.

Measured on eight Forever 1.60.1 logs (12 to 220 MB, 105 encounters):

- The header is `COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,1.60.1,PROJECT_ID,18`.
  It names no build number, so a log cannot be tied to one exact client build.
- One file holds up to 20 `COMBAT_LOG_VERSION` lines, and up to 10 lines whose
  time is earlier than the line before.
- Indexing all eight (about 730 MB) takes 2.3 s; splitting every field of a
  127 MB log takes 2.6 s. `logs_local_parse` takes 0.15 s for a boss fight and 5 s
  for all of a 220 MB log.
- In one raid night, `Creature` in the extracted client data names 2 of the 79
  NPCs, and `SpellName` lacks 34 of the 893 spells, 27 of them cast by creatures.
  The log carries a name for each. `DungeonEncounter` (build 71542) names 5 of
  the 9 Barrow Deeps encounters.

Measured on one log and the Warcraft Logs report made from it (8 boss attempts):
IDs, order and results agree, starts to the millisecond and durations within
15 ms. Match them by encounter ID, not by name: 3485 is "Torment of the Sayaad"
in the log and "Ravus and Darlissa" in the report.

A last line without a line end is still being written and is left out. An
encounter with no `ENCOUNTER_END` has `end`, `kill` and `duration_ms` = None;
`logs_local_parse` reads it up to the next one or the end of the log and marks it
`unfinished`.
`Index.known` is false for a log version whose fields were not measured.

Logs hold other players' names and GUIDs. Test fixtures are synthetic.

## A logged DPS next to the sim

`logs_vs_sim` takes one player in one fight, from a local combat log (the newest,
or `log=`) or from a report (`report=`), and sims what that player wore in it. It
needs the sim module, built (`scryer sim build`), and the extracted client data;
it needs no rules profile.

| Argument | Takes |
|---|---|
| `report` or `log` | a report's link or code, or part of a log's name; neither: the newest local log |
| `fight` | one ID, or `last`; left out, the link's fight, else the last boss attempt |
| `player` | a name from the fight; left out, the user's own [saved character](characters.md) that was in it |
| `race` | the player's race, when the answer says it is not known |
| `targets` | how many targets the sim hits (1) |
| `target` | the sim's Target ± in percent of the mean (0.1, as `sim_gear`) |

| Part of the answer | Holds |
|---|---|
| `logged` | damage and DPS, the targets it went to; from a local log when the player died, from a report `active_pct` |
| `sim` | DPS with its 95 % ± and iterations, and `one_fight_sd`: how much one simmed fight differs from the next |
| `sim_as_buffed` | for a local log: the same sim with only the buffs and consumables seen at the pull; `without` and `with` name what differs from `sim_assumes` |
| `gap` | logged less simmed DPS, as a share of the sim and in `one_fight_sd`s; with `sim_as_buffed` also `from_buffs` (what the missing buffs cost the sim) and `left` (the rest) |
| `casts` | the player's casts next to the sim's: `per_minute` for each ability, and `opener`, the first 12 casts of both (see below) |
| `not_simmed` | items, enchants, suffixes, talents and world buffs the sim lacks |
| `auras_at_pull` | what was on the player at the pull; from a report only part of it |
| `sim_assumes` | the preset's buffs, debuffs, consumables, targets and target level |

- From the log or report: gear, enchants, random suffixes, talents and the
  fight's length. From the spec's preset: buffs, debuffs, consumables (the
  weapon's oil, stone or poison too), rotation and the target.
- Neither a log nor a report names a race. A saved character has one: it is
  found by GUID in a log, and by name and class in a report. For anyone else the
  sim takes `race`, or the preset's race, and `race_from` says which.
- The talents pick the spec, as for `character:<key>`. A build the sim has no
  spec for (a healer, for example) is refused; no other build is simmed in its
  place. A fight under 15 seconds is refused too.
- Only damage is compared. A combat log holds no threat, so a tank's sim
  metrics have no counterpart here.
- The gap is not a verdict on the player. The sim never moves, changes targets
  or dies, and it has every buff in `sim_assumes`. `gap.from_buffs` is the share
  of the buffs; how much each of the others explains is NOT MEASURED.

`sim_as_buffed` takes these from the log, and the rest from the preset:

| Part | Counts when |
|---|---|
| raid buffs, blessings, auras, Thorns, camp buffs | on the player at the pull, any rank; the sim gives the trainer's top rank, or the book's when that was up |
| totems (Strength of Earth, Grace of Air, Windfury, Flametongue, Mana Spring, Mana Tide) | a player put one down in the 5 minutes before the pull or in the fight: a combat log names no totem buff, so whether the player stood in its range is not known |
| flask, elixirs, food, juju, scrolls, alcohol | their buff was on the player. Foods share buffs: the preset's food is taken when it gives the buff, else the strongest that does |
| weapon oil or stone | it is a temporary enchant of the hand |
| debuffs on the target, poisons and other weapon imbues, potions, explosives, runes, Dark Inspiration | always, as in the preset |

`casts` compares the casts with the sim that `next_to` names: `sim_as_buffed` when there is
one, else `sim`.

- `per_minute` counts the logged casts over the whole fight and what the sim's rotation
  casts on average, all ranks of an ability together. A death or time out of range
  lowers the logged side. The 20 most cast abilities are listed; `more_abilities`
  counts the rest, and one under 0.3 a minute on both sides is left out.
- `opener` gives seconds from the pull, when a cast ends. The log's part starts up to 10
  seconds before the pull, as far as the log goes back; a report holds nothing before it.
  The sim's part is one simmed fight, an example.
- Abilities are matched by spell ID, then by name; an item by the spell its use casts,
  from the client data. White hits, Auto Shot and pets are left out. `not_compared`
  names logged casts that the sim says no player makes, such as a proc. A logged cast
  with 0 in the sim is one the sim's rotation does not use, or a proc it does not know.
- It does not say which cast was wrong: that needs the cooldowns, resources and
  procs of the moment, which are NOT MEASURED here.

Measured on one fight of a prot warrior in a log and its report: the same casts per
minute and the same opener.

The game's own list of a player's buffs at the pull (`COMBATANT_INFO`) is not
enough. Of 8,932 raid buffs that a refresh or removal in the fight proves were up,
in eight logs, it holds 7 %, and never Battle Shout, Trueshot Aura, Leader of the Pack
or Moonkin Aura. The log's buff events before the pull hold 97 % with it. So a buff
counts when that list has it, when the earlier events left it on, or when its first
event in the fight is a refresh or a removal. A buff cast before the log began, without
an event since and missing from the list, is not seen. For one fight, over the whole raid, this gave 68 of the
69 buffs the site shows from its start. A report gives the same short list, so it gets
no `sim_as_buffed`: use the local log of the fight.

Simulated check: with every buff and consumable of a preset marked as seen, the
second sim equals the first for all 13 specs (1,500 iterations, the same seed).

Measured on the eight logs: all 1,708 `COMBATANT_INFO` lines have one layout (33
fields, 19 inventory slots), and every one parses. A talent there is a trait node,
a `TraitNodeEntry` ID and a rank; the entry names the `TraitDefinition` that the
sim's talent trees use. For the one character with a saved profile the talent
string equals the profile's. An item's random suffix is an `ItemBonusList` ID,
which is also the ID of the sim's suffix options. A report's `CombatantInfo` events
hold the same (`bonusIDs`), and for two players of one fight the log and its
report gave the same damage, build and simmed DPS on the preset's buffs.

A report not read before costs up to 5 points: 2 for the report, 1 for its
`CombatantInfo` events, 1 for the damage table, 1 for the player's casts. A sim takes seconds, and a local log
needs two.

## Warcraft Logs API

The API documentation gives one address, `www.warcraftlogs.com`, and the
client uses it. Measured 2026-12-25 on that address:

- It serves a report from `forever.warcraftlogs.com` by its code.
- `worldData { zones }` lists 44 zones, all retail, none of Forever, but
  `zone(id:)` answers for a Forever zone: 3003 is Barrow Deeps, expansion 3001
  "Forever", with its 9 encounters. Take the zone ID from a report, never from
  the list. It serves the rankings of Forever encounters too.
- Every answer carries `Cache-Control: no-cache, private`.
- A report with its fight list cost 1.01 points, the full zone list 2.21, a
  zone by ID 1 (the minimum for any query).
- `rateLimitData` has more fields than the documentation names: the database
  point limit and use, and `currentRequest`, the query's own cost. Read a cost
  from `currentRequest.total`: `pointsSpentThisHour` counts the running query
  as 1 point whatever it costs, and shows the rest only in the next answer.
- Field descriptions label rankings and report lists `[Database Points]`;
  events, tables, graphs, fights and master data are `[User-Eligible Points]`.
  Events, tables, graphs, rankings and player details may change format without
  notice.

Read in the API's schema: a report's `events`, `table` and `graph`
take `filterExpression`, an expression in the site's own query language (its
Queries > New Expression tab), and separate filters for source, target,
ability, auras present or absent, kills or wipes, and a death count after
which events are ignored. `reportComponentData.evaluateScript` runs a
JavaScript against a report on their side; its cost, and whether a public API
client may call it, are NOT MEASURED. The schema has no field for pins.

The client:

- The API client is stored once per Windows user and serves Claude Code,
  Claude Desktop and the command line. Its access token stays in memory.
- `with_budget` accepts one read query with its fragments, refuses mutations
  and subscriptions, and adds the rate limit fields.
- Requests are not retried, redirects are refused, and errors carry no token,
  secret or response body.
- A refused access token is dropped, and the next query signs in again.

### Private reports

Public and unlisted reports need the API client only. For a private report of
their own the user signs in once, from the Scryer folder:

```
python -m scryer.modules.logs.probe sign-in
python -m scryer.modules.logs.probe sign-out
```

- `sign-in` opens Warcraft Logs' consent page in the browser and waits up to 5
  minutes for the answer at `http://localhost:47615/callback`, on this computer
  only. The API client must have that redirect URL, letter for letter. Another
  `http://localhost` or `http://127.0.0.1` URL works with `--redirect <URL>`.
- It asks for the scopes `view-user-profile` (to know who is signed in) and
  `view-private-reports`.
- The access token and the refresh token are two entries of the Windows
  Credential Manager, tied to the API client ID. An access token that ends within
  a minute is renewed with the refresh token. When that is refused the sign-in is
  deleted and the answer says to sign in again. A refresh token over about 2,500
  characters does not fit an entry and is not kept.
- `sign-out` and `forget-client` delete them from this computer. The permission
  given at Warcraft Logs is not withdrawn.
- The public API is asked first, and the sign-in is used only for a report it does
  not give. The first private report of a session therefore costs one point more.
- A private report is shown only when its uploader is the signed-in user. Others
  that the account can read, such as a guild's, are refused (terms, 5c).
- Nothing read with the sign-in is kept in the cache.
- Archived reports stay closed: their tables need a subscription, and Scryer does
  not use the sign-in for them.

Measured 2026-12-25 on one account: a sign-in lasts 360 days and comes with a
refresh token that fits its entry. A private report with its fights, players and
spells cost 2.03 points, the public query before it 1 and a table 1.

NOT MEASURED: whether the renewal works, and whether the user's or the API
client's points pay for a private report. `python -m scryer.modules.logs.probe user-points --report <link>`
reads one report with `@onlySpendUserPoints`, a directive that refuses to spend
the API client's points on any field, and prints the cost. The tools do not set
it: a user without points left can then still read a report on the client's.

### Points

The limits are per account and every Claude window runs its own server, so the
readings are kept in one file, `data_root\logs\ledger.sqlite`. It holds the last
rate limit reading and, per query text (as a hash, without its variables), the
last and highest cost. A query is checked against it before it is sent:

| Refused when | Until |
|---|---|
| the points left are fewer than the query's highest cost so far (at least 1) | the hourly reset |
| 80 % of the database points are spent, for a query that reads such a field | the hourly reset |
| Warcraft Logs answered HTTP 429 with a `Retry-After` time | that time is over |
| the query has cost more than 10 % of the hourly points before, or more than the caller's `max_points` | the caller passes a high enough `max_points` |

The limits are read from each answer, never assumed. A query that has not run
before has no known cost and is sent. Points spent by other programs on the
same account show up with the next answer. Whether
`databasePointsSpentThisHour` already counts the running query is NOT MEASURED;
the ledger adds the query's own database points, so it can only read too high.

`logs_status` sends one query (1 point), and a second one when the user is signed
in. It returns whether the API client is stored and signs in, whether the user's
own sign-in works and has points left, both point pools with their reset time, and the files in
`data_root\logs`. When no query can be sent it shows the last reading with the
time it was read (`live` is false).

To store the client and check the live API, from the repo root:

```
python -m scryer.modules.logs.probe set-client
python -m scryer.modules.logs.probe status
python -m scryer.modules.logs.probe run --report <report link>
python -m scryer.modules.logs.probe tables --report <report link>
python -m scryer.modules.logs.probe formats --report <report link>
python -m scryer.modules.logs.probe forget-client
```

`set-client` keeps the stored secret when Enter is pressed at its prompt. `run`
sends up to five queries and stops at a refused sign-in. It writes `probe.json`
(rate limit fields, zones, cache headers, points read, how many fights the
report has and its raid zone) and `schema.json` to `data_root\logs\`.
`tables` reads every table type for one fight (17 queries) and prints what each
cost and holds. `formats` sends each query of the rankings, character, guild and event
tools once for a public report's fight (about 20 queries, none after 40 points)
and writes their costs, keys, types and sample numbers to `formats.json`
in the same folder, without the names of players or guilds. `forget-client` deletes the sign-in and everything stored from the
API too.

### Reports and tables

`logs_report` takes a link or a code. A `#fight=` in the link is the default
fight of `logs_table`; its `fights` argument takes IDs, `kills`, `wipes`,
`encounters`, `last` (the last boss attempt) or `all`. A boss fight the site
turned into trash keeps its boss and is marked `counted_as_trash`.

`logs_table` reads the site's 14 table types. Measured 2026-12-25 on one
report:

- Each table cost 1 point, whatever its size; a report with its fights, players
  and spells cost 2.01.
- The per-player, per-spell and per-target views of the same damage add up to
  the same total.
- A row's own list of abilities, targets or sources holds at most five, so it
  need not add up to the row's total. `view=Ability` or `source=` lists all.
- `hits` includes critical and glancing hits; `hit_kinds` splits them.
- Spell ID 1 is melee, and negative IDs are melee of another school. They are
  the site's own IDs: spell 1 of the client data is something else.
- The site shows `total`. Some rows also carry `totalReduced`, a lower total
  with no documentation, shown as `total_reduced`. For damage done it was the
  total without pets and totems, for both players who had it. What it leaves
  out of healing and damage taken is NOT MEASURED.
- Rates are the total divided by the table's `totalTime`. One player's total,
  rate, and hits, casts, crits and misses per spell match the site's page.
- Over several fights `totalTime` is the sum of their durations.
- A Dispels row counts a debuff: `begun` times applied, `total` times removed
  and `completed` times not, with who removed it, from whom and with what.
- `filter` and `source_auras` (a spell ID) work: one spell's filter gave that
  spell's total in the unfiltered table.

Interrupts are read as Dispels are; no Interrupts row has been seen, so that is
NOT MEASURED. The rows of the Resources table are NOT MEASURED either, and such
a table is refused when it holds any. A table whose rows lack the keys
Scryer reads is refused too, never shown in part.

Names are the report's own. A spell or boss is marked `name_from: report` when
the extracted client data lacks it, and `client_name` shows the client's name
where it differs.

### Events

`logs_events` reads one fight. `from_s` and `to_s` are seconds into it, and the
filters are those of `logs_table`. Measured 2026-12-25 on one boss fight:

- A page holds up to 10,000 events and cost 1 point, as a page of 100 did. So
  Scryer reads a whole page, keeps it, and shows 100 events of it at a time:
  `next_offset` goes on in the page at no points, `next_from_s` reads the next
  page. The page's 10,001 events covered 218 of the fight's 265 seconds.
- `events_read_by_type` counts the page, also what is not shown.
- `hit` names the API's undocumented `hitType` number (hit, crit, glancing, dodge
  and so on). The names were matched line by line with the combat log of the
  fight; an unknown number is shown as it is.
- Each player's damage events add up to the player's total in the DamageDone
  table, without pets and totems: those are events of their own source.
- `CombatantInfo` holds each player's gear with enchants, buffs and stats at the
  pull. Item and enchant names come from the client data. The talents are IDs
  only and are not shown; `logs_vs_sim` reads them.

### Rankings, characters and guilds

`logs_rankings` answers one of three questions:

| Pass | Answer |
|---|---|
| `report` | every player's percentile on the report's kills (or `fights`), and the raid's speed and execution |
| `character` with `zone`, `encounter` or `report` | the character's percentiles per boss of the zone, or for each ranked kill of one boss |
| `encounter` alone | a page of the boss's ranking, narrowed by class, spec, region or server |

- The API's default metric ranked the healers of a report by their damage
  (measured). Without `metric`, a report's healers are read with `hps` and the
  others with `dps`. For one healer or a boss's top healers pass `metric=hps`;
  the answer names the metric it used.
- A character is named by its ID, its link on the site, or its name with
  `server` and `region`. With `report` it is found among the report's ranked
  characters. Without it the name is asked for as given, with a hyphen and
  without the space, and the API can fail to find it: it found neither of two
  characters it holds (measured), whose names have a space.
- `logs_guild` takes an ID, a link, a name with server and region, or `report`
  alone. `nights` counts who was in the guild's last reports; `members` lists the
  roster.
- Only public reports are listed, and private reports have no rankings here.
- One call reads one page. Nothing walks through a ranking.

Costs measured 2026-12-25, in points (database points in brackets): a report's
rankings for one metric 2 (3), for both metrics 4, a page of an encounter's ranking 1.02 (1), a
character's zone 5.01 (5), one boss of it 1.01 (1), recent reports 1 (1), a
guild's or character's own data 1, attendance 2.01 for 2 nights.

### What is kept

Answers are kept in `data_root\logs\cache.sqlite`, so a repeat costs nothing.

| Answer | Kept |
|---|---|
| a report that ended over 2 hours ago | until it is purged or the cap removes it |
| a report that ended later than that, or has a fight in progress | 5 minutes |
| a table of finished fights | until it is purged or the cap removes it |
| a page of events of a finished fight | until it is purged or the cap removes it |
| rankings, characters, guilds | 6 hours |
| the list of classes and specs | 30 days |
| a table or events with a fight in progress | no |
| anything of a private report, or read with the sign-in | no |

`refresh=true` on `logs_report` reads a report again. When its revision has
changed, the tables of the old one are deleted; when Warcraft Logs no longer
gives the report, everything of it is. The cap is `logs_cache_mb` in
scryer.toml (200 by default, 0 keeps nothing), and the least recently used
answers go first. `logs_cache_purge` with a report deletes what was read from it,
its rankings included; characters, guilds and boss rankings go with `all`, which
deletes the file.

Every answer names its report (`source_url`), when it was read, what it cost,
and `private: true` for a report that is not public.

### API terms

Each user makes their own API client and accepts the
[RPGLogs API terms](https://www.archon.gg/wow/articles/help/rpg-logs-api-terms-of-service).
The rules this module keeps (section numbers are the terms'):

| Section | Rule here |
|---|---|
| 2a | personal use only; commercial use needs RPGLogs' approval |
| 2d, 2e | one API client per user; a reached limit stops the query |
| 4a | no general pass-through of the API for others to use |
| 4b | the client ID, the secret and the sign-in stay in the Credential Manager and out of the repo |
| 5c | another user's private report is refused, also when the signed-in account can read it |
| 5d | copies are kept only as the [API documentation](https://www.archon.gg/wow/articles/help/api-documentation) ("Caching Responses") advises, in one store the user can delete; analysis, not mirrored tables: content is not shown substantially unchanged in a new place, such as an addon, an overlay or another site, while results worked out from it may be; the source is always named |
| 5e | the API only, never pages of an RPGLogs site |
| 8b | when API access ends, everything stored from it is deleted |

What is sent and stored: queries go to Warcraft Logs with the user's own
client, and with the user's sign-in for their private reports. Stored on the
computer: the API client, the sign-in, the ledger, the kept answers
and the files `run` and `formats` write. They hold the names of the players in the
reports read. A tool's result goes to the Claude app that called it. Combat logs
are read on the user's computer and are not API content; `logs_local_parse` stores
nothing, and its result, with the names of the players in the log, goes to the
Claude app too. `logs_vs_sim` runs the sim on this computer and sends nothing of a
log or a report anywhere else.

Scryer is not affiliated with or endorsed by RPGLogs.
