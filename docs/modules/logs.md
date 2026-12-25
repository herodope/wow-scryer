# logs module

Combat logs from two sources: the client's own `WoWCombatLog` files, read
locally, and Warcraft Logs reports through its v2 API with the user's own API
client. The module is **parked**: Claude sees none of its tools and it has no
skill. Its one tool so far, `logs_status`, runs from the command line.

| File | Holds |
|---|---|
| `refs.py` | report links and codes to `(code, host, fight)`; only `warcraftlogs.com` hosts |
| `client.py` | the query guard, the client credentials sign-in, one GraphQL request at a time |
| `credentials.py` | the API client, stored in the Windows Credential Manager |
| `ledger.py` | points spent this hour and what each query costs, shared by all Claude windows |
| `status.py` | `logs_status`: sign-in state, points left, stored files |
| `combatlog.py` | which combat logs exist, their format, their encounters |
| `probe.py` | live checks of the API, run by the user |

## Local combat logs

The client writes `Logs\WoWCombatLog-MMDDYY_HHMMSS.txt`. `combatlog.index`
reads one file as a stream and returns its header and encounters, each with
the byte offsets of its first and last line. It reads no damage or healing.

Measured on eight Forever 1.60.1 logs (12 to 220 MB, 105 encounters):

- The header is `COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,1.60.1,PROJECT_ID,18`.
  It names no build number, so a log cannot be tied to one exact client build.
- One file holds up to 20 `COMBAT_LOG_VERSION` lines, and up to 10 lines whose
  time is earlier than the line before.
- Indexing all eight (about 730 MB) takes 2.3 s; splitting every field of a
  127 MB log takes 2.6 s.
- In one raid night, `Creature` in the extracted client data names 2 of the 79
  NPCs, and `SpellName` lacks 34 of the 893 spells, 27 of them cast by creatures.
  The log carries a name for each. `DungeonEncounter` (build 71542) names 5 of
  the 9 Barrow Deeps encounters.

A last line without a line end is still being written and is left out. An
encounter with no `ENCOUNTER_END` has `end`, `kill` and `duration_ms` = None.
`Index.known` is false for a log version whose fields were not measured.

Logs hold other players' names and GUIDs. Test fixtures are synthetic.

## Warcraft Logs API

The API documentation gives one address, `www.warcraftlogs.com`, and the
client uses it. Measured 2026-12-25 on that address:

- It serves a report from `forever.warcraftlogs.com` by its code.
- `worldData { zones }` lists 44 zones, all retail, none of Forever, but
  `zone(id:)` answers for a Forever zone: 3003 is Barrow Deeps, expansion 3001
  "Forever", with its 9 encounters. Take the zone ID from a report, never from
  the list. Rankings of a Forever encounter are NOT MEASURED.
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

Read in the API's schema, not run: a report's `events`, `table` and `graph`
take `filterExpression`, an expression in the site's own query language (its
Queries > New Expression tab), and separate filters for source, target,
ability, auras present or absent, kills or wipes, and a death count after
which events are ignored. `reportComponentData.evaluateScript` runs a
JavaScript against a report on their side; its cost, and whether a public API
client may call it, are NOT MEASURED. The schema has no field for pins.

The client:

- The API client is stored once per Windows user and serves Claude Code,
  Claude Desktop and the command line. The access token stays in memory.
- `with_budget` accepts one read query with its fragments, refuses mutations
  and subscriptions, and adds the rate limit fields.
- Requests are not retried, redirects are refused, and errors carry no token,
  secret or response body.
- A refused access token is dropped, and the next query signs in again.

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

`logs_status` sends one query (1 point) and returns whether the API client is
stored and signs in, both point pools with their reset time, and the files in
`data_root\logs`. When no query can be sent it shows the last reading with the
time it was read (`live` is false).

To store the client and check the live API, from the repo root:

```
python -m scryer.modules.logs.probe set-client
python -m scryer.modules.logs.probe status
python -m scryer.modules.logs.probe run --report <report link>
python -m scryer.modules.logs.probe forget-client
```

`set-client` keeps the stored secret when Enter is pressed at its prompt. `run`
sends up to five queries and stops at a refused sign-in. It writes `probe.json`
(rate limit fields, zones, cache headers, points read, how many fights the
report has and its raid zone) and `schema.json` to `data_root\logs\`.
`forget-client` deletes both files and the ledger too.

### API terms

Each user makes their own API client and accepts the
[RPGLogs API terms](https://www.archon.gg/wow/articles/help/rpg-logs-api-terms-of-service).
The rules this module keeps (section numbers are the terms'):

| Section | Rule here |
|---|---|
| 2a | personal use only; commercial use needs RPGLogs' approval |
| 2d, 2e | one API client per user; a reached limit stops the query |
| 4a | no general pass-through of the API for others to use |
| 4b | the client ID and secret stay in the Credential Manager and out of the repo |
| 5c | another user's non-public report is never shown to anyone without their opt-in |
| 5d | copies are kept only as the [API documentation](https://www.archon.gg/wow/articles/help/api-documentation) ("Caching Responses") advises, in one store the user can delete; analysis, not mirrored tables; no in-game display; the source is always named |
| 5e | the API only, never pages of an RPGLogs site |
| 8b | when API access ends, everything stored from it is deleted |

What is sent and stored: queries go to Warcraft Logs with the user's own
client. Stored on the computer: the API client, the ledger and the two files
`run` writes. A tool's result goes to the Claude app that called it. Combat logs
are read on the user's computer and are not API content.

Scryer is not affiliated with or endorsed by RPGLogs.
