"""logs module: Warcraft Logs reports through its API, and the client's own
combat logs without it. See docs/modules/logs.md.

    refs.py         Warcraft Logs report links and codes
    client.py       query guard, OAuth token, GraphQL POST
    credentials.py  the user's API client in the Windows Credential Manager
    ledger.py       points spent and what each query costs, shared by all windows
    cache.py        API answers kept as the API documentation allows
    access.py       a tool call's reads: cache, then query; the error answers
    names.py        client names next to a report's own
    status.py       logs_status, logs_cache_purge
    reports.py      logs_report; fights, players and spells of a report
    tables.py       logs_table
    events.py       logs_events
    rankings.py     logs_rankings
    people.py       logs_character, logs_guild; finding a character or guild
    combatlog.py    the client's WoWCombatLog files: header and encounter index
    localparse.py   logs_local_parse: damage, healing, casts and deaths of a combat log
    versus.py       logs_vs_sim: a player's logged DPS next to a sim of the same gear
    buffs.py        a sim preset's buffs cut down to those a log shows at the pull
    formats.py      what the API's untyped answers hold
    probe.py        command line checks of the live API
"""
from __future__ import annotations

from scryer.core.envelope import envelope
from scryer.modules.logs import access, events, localparse, people, rankings, reports, status, tables, versus


def register(host) -> None:
    ctx = host.context

    def with_config(fn) -> dict:
        cfg = getattr(ctx, "config", None)
        if cfg is None:
            return envelope({"error": getattr(ctx, "config_error", None) or "no scryer.toml loaded"},
                            source=access.SOURCE, verified="unverified")
        return fn(cfg)

    @host.tool("logs_status", title="Warcraft Logs access", open_world=True, description=(
        "Warcraft Logs API access: whether an API client is stored and works, whether the user has "
        "signed in for their own private reports, the hour's points and database points (limit, "
        "spent, left, reset time), and what Scryer has stored from the API. Costs 1 point, 2 when "
        "the user is signed in. Call it when a logs tool reports a limit or a refused sign-in."))
    def logs_status() -> dict:
        return with_config(lambda c: status.logs_status(c.data_root, cache_mb=c.logs_cache_mb))

    @host.tool("logs_report", title="Warcraft Logs report", open_world=True, description=(
        "A Warcraft Logs report by its link or code; call it for any warcraftlogs.com link and never "
        "fetch the site's pages. Title, zone, times, boss fights (id, kill, "
        "duration, boss health at a wipe), players, pets and NPCs with the IDs the other logs tools "
        "take. trash=true adds the trash fights. About 1 point, then kept: refresh=true reads it "
        "again (a report still being uploaded is read again after 5 minutes by itself)."))
    def logs_report(report: str, trash: bool = False, refresh: bool = False, full: bool = False) -> dict:
        return with_config(lambda c: reports.logs_report(c, report, trash, refresh, full))

    @host.tool("logs_table", title="Warcraft Logs table", open_world=True, description=(
        "One of Warcraft Logs' tables for chosen fights of a report: totals per player or per spell, with "
        "per-second rates. type: Summary, DamageDone, DamageTaken, Healing, Casts, Buffs, Debuffs, Deaths, "
        "Dispels, Interrupts, Summons, Survivability, Threat, Resources. fights: IDs ('7' or '7,9'), kills, "
        "wipes, encounters, last (the last boss attempt) or all; left out, the link's fight. view: Ability, "
        "Source or Target. source, target, ability: a name or ID from logs_report or an earlier table. "
        "enemies=true shows the enemies' side. filter: an expression in the site's own query language, such "
        "as ability.id = 116. *_auras: comma-separated auras that must be on (or absent from) the source or "
        "target. until_deaths: ignore what follows that many deaths. About 1 point, then kept."))
    def logs_table(report: str, type: str = "DamageDone", fights: str = "", view: str = "Default",
                   source: str = "", target: str = "", ability: str = "", enemies: bool = False,
                   filter: str = "", source_auras: str = "", source_auras_absent: str = "",
                   target_auras: str = "", target_auras_absent: str = "", until_deaths: int = 0,
                   max_points: float = 0, full: bool = False) -> dict:
        return with_config(lambda c: tables.logs_table(
            c, report, type, fights, view, source, target, ability, enemies, filter, source_auras,
            source_auras_absent, target_auras, target_auras_absent, until_deaths, max_points, full))

    @host.tool("logs_events", title="Warcraft Logs events", open_world=True, description=(
        "The events of one fight of a Warcraft Logs report in order, for what a table cannot tell: what happened "
        "before a death, when a cooldown or buff was used, the order of casts, each player's gear and buffs at the "
        "pull (type=CombatantInfo). Prefer logs_table for totals. type: All, Casts, DamageDone, DamageTaken, Healing, "
        "Buffs, Debuffs, Deaths, Dispels, Interrupts, Resources, Summons, Threat, CombatantInfo. fight: one ID, or "
        "last. from_s, to_s: seconds into the fight. source, target, ability, enemies, filter, *_auras, until_deaths: "
        "as in logs_table; narrow with them first. Shows 100 events: next_offset goes on at no points, next_from_s "
        "reads the next page. About 1 point a page, then kept."))
    def logs_events(report: str, type: str = "All", fight: str = "", from_s: float = 0, to_s: float = 0,
                    source: str = "", target: str = "", ability: str = "", enemies: bool = False, filter: str = "",
                    source_auras: str = "", source_auras_absent: str = "", target_auras: str = "",
                    target_auras_absent: str = "", until_deaths: int = 0, offset: int = 0, full: bool = False) -> dict:
        return with_config(lambda c: events.logs_events(
            c, report, type, fight, from_s, to_s, source, target, ability, enemies, filter, source_auras,
            source_auras_absent, target_auras, target_auras_absent, until_deaths, offset, full))

    @host.tool("logs_rankings", title="Warcraft Logs rankings", open_world=True, description=(
        "Warcraft Logs percentiles (parses) and ranks, one of three. report= (and fights=, default its kills): every "
        "player's percentile, healers by healing and the others by damage, and the raid's speed and execution. "
        "character= with zone=, encounter= or report=: that character's percentiles per boss of the zone, or each "
        "ranked kill of one boss. encounter= alone: the boss's top players, 100 a page, narrowed by player_class, "
        "spec, region, server. character: a name with report= (best), an ID, a link, or a name with server= and region=. "
        "encounter: the encounter_id of logs_report. metric: default, dps, hps, bossdps, tankhps, wdps, playerspeed; "
        "for one healer pass hps. Uses 1 to 6 of the hour's database points, then kept 6 hours."))
    def logs_rankings(report: str = "", fights: str = "", character: str = "", server: str = "", region: str = "",
                      encounter: str = "", zone: int = 0, metric: str = "default", player_class: str = "",
                      spec: str = "", difficulty: int = 0, page: int = 1, full: bool = False) -> dict:
        return with_config(lambda c: rankings.logs_rankings(
            c, report, fights, character, server, region, encounter, zone, metric, player_class, spec, difficulty,
            page, full))

    @host.tool("logs_character", title="Warcraft Logs character", open_world=True, description=(
        "A character on Warcraft Logs: class, level, guilds and the newest public reports. character: a name "
        "with report= of a report it is in (best), an ID, a link of the site, or a name with server= and region=, "
        "which the API can fail to find. Percentiles are in "
        "logs_rankings. About 3 points, then kept 6 hours."))
    def logs_character(character: str, server: str = "", region: str = "", report: str = "") -> dict:
        return with_config(lambda c: people.logs_character(c, character, server, region, report))

    @host.tool("logs_guild", title="Warcraft Logs guild", open_world=True, description=(
        "A guild on Warcraft Logs: its newest public reports, and on request its ranks in a zone (zone= the zone ID "
        "of logs_report), who attended the last nights= reports (up to 25, about 1 point each), and its members "
        "(members=true, 100 a page). guild: an ID, a link, or a name with server= and region=; or report= of one of "
        "its reports alone. About 2 points without the extras, then kept 6 hours."))
    def logs_guild(guild: str = "", server: str = "", region: str = "", report: str = "", zone: int = 0,
                   nights: int = 0, members: bool = False, page: int = 1, full: bool = False) -> dict:
        return with_config(lambda c: people.logs_guild(c, guild, server, region, report, zone, nights, members, page,
                                                       full))

    @host.tool("logs_local_parse", title="Local combat log", description=(
        "The user's own WoWCombatLog file on this computer, without Warcraft Logs and at no points: damage, "
        "healing, damage taken, casts and deaths. No fights and no time: lists the newest log's boss attempts "
        "with their IDs, and the other logs. log: part of a log's name, or a path. fights: IDs, kills, wipes, "
        "encounters, last (the last boss attempt), or all for the whole log. time: a range in the log's clock "
        "instead, such as 21:38-21:43. type: Summary (one row per player), DamageDone, DamageTaken, Healing, "
        "Casts, Deaths (killing blow and last hits). view: Ability, Source or Target. source, target, "
        "ability: a name or ID from an earlier answer; source=<player> lists that player's spells."))
    def logs_local_parse(log: str = "", fights: str = "", type: str = "Summary", view: str = "Default",
                         source: str = "", target: str = "", ability: str = "", time: str = "",
                         full: bool = False) -> dict:
        return with_config(lambda c: localparse.logs_local_parse(
            c, log, fights, type, view, source, target, ability, time, full))

    @host.tool("logs_vs_sim", title="Logged DPS next to the sim", open_world=True, description=(
        "One player's logged DPS in one fight next to a sim of what they wore in it: the gear, enchants, suffixes and "
        "talents at the pull, simmed for the fight's length. For 'how close was I to my sim' or 'was my DPS good for my "
        "gear'. Gives both numbers, the gap, the simmed spread of one fight, the auras at the pull and what the sim "
        "assumes; for a local log also a second sim with only the buffs and consumables they had at the pull, so how much "
        "of the gap missing buffs explain. Also the player's casts per minute and first casts next to the sim's: for 'was my "
        "rotation right' or 'compare my opener'. report: a link or code; left out, the newest local combat log (log= names another), at no points. "
        "fight: one ID, or last (default). player: a name from the fight; left out, the user's own saved character. "
        "race: only when the answer says it is not known. targets: how many the sim hits (default 1). DPS specs and tanks "
        "that sim_status lists; not healing. Up to 5 points for a report not read before."))
    def logs_vs_sim(report: str = "", log: str = "", fight: str = "", player: str = "", race: str = "",
                    targets: int = 1, target: float = 0) -> dict:
        return with_config(lambda c: versus.logs_vs_sim(c, report, log, fight, player, race, targets, target))

    @host.tool("logs_cache_purge", title="Delete kept Warcraft Logs answers", read_only=False,
               destructive=True, description=(
        "Delete what Scryer keeps of Warcraft Logs' answers: scope='all', or a report's link or code. "
        "Only when the user asks; reading it again costs points."))
    def logs_cache_purge(scope: str) -> dict:
        return with_config(lambda c: status.logs_cache_purge(c.data_root, scope, c.logs_cache_mb))
