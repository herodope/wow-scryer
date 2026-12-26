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
    combatlog.py    the client's WoWCombatLog files: header and encounter index
    localparse.py   logs_local_parse: damage, healing, casts and deaths of a combat log
    probe.py        command line checks of the live API
"""
from __future__ import annotations

from scryer.core.envelope import envelope
from scryer.modules.logs import access, localparse, reports, status, tables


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

    @host.tool("logs_cache_purge", title="Delete kept Warcraft Logs answers", read_only=False,
               destructive=True, description=(
        "Delete what Scryer keeps of Warcraft Logs' answers: scope='all', or a report's link or code. "
        "Only when the user asks; reading it again costs points."))
    def logs_cache_purge(scope: str) -> dict:
        return with_config(lambda c: status.logs_cache_purge(c.data_root, scope, c.logs_cache_mb))
