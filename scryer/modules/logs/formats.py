"""What the API's untyped answers hold: each query of the rankings, character,
guild and event tools, sent once for one public report, with its cost and the keys, types and sample numbers of its answer.

The schema calls events and rankings plain JSON that "can change without
notice". `probe formats` shows what they hold now. Text is written as `str`
unless its key is in SHOWN, so no player, guild or report is named.
"""
from __future__ import annotations

import json

from scryer.modules.logs import client as client_mod
from scryer.modules.logs import events, people, rankings, refs, reports, tables
from scryer.modules.logs.access import Api, LogsError, at

MAX_SPENT = 40              # points: no further query is sent past this
SAMPLES = 3
SHOWN = {"type", "class", "spec", "bestSpec", "role", "metric", "slug", "visibility", "compactName", "color", "error"}

QUERIES = {
    "top": rankings.TOP, "report_ranks": rankings.ROLE_RANKS, "report_ranks_one_metric": rankings.REPORT_RANKS,
    "classes": people.CLASSES, "links": people.LINKS, "character": people.CHARACTER,
    "character_by_name": people.BY_NAME, "character_encounter": rankings.CHARACTER_ENCOUNTER,
    "character_zone": rankings.CHARACTER_ZONE, "character_reports": people.CHARACTER_REPORTS,
    "guild": people.GUILD, "guild_by_name": people.GUILD_BY_NAME, "guild_members": people.GUILD_MEMBERS,
    "guild_attendance": people.GUILD_ATTENDANCE, "guild_reports": people.GUILD_REPORTS,
    "guild_ranks": people.GUILD_RANKS, "events": events.EVENTS,
}
# These read a field labelled [Database Points].
DATABASE = {"top", "report_ranks", "report_ranks_one_metric", "character_encounter", "character_zone",
            "character_reports", "guild_reports"}


def shape(values: list, key: str = "") -> object:
    """What the values found at one place have in common. A key that some of
    the objects lack ends in '?'. Objects with a `type` are told apart by it."""
    dicts = [v for v in values if isinstance(v, dict)]
    lists = [v for v in values if isinstance(v, list)]
    rest = [v for v in values if not isinstance(v, (dict, list))]
    out: list = []
    if dicts:
        out.append({k + ("" if all(k in d for d in dicts) else "?"): shape([d[k] for d in dicts if k in d], k)
                    for k in dict.fromkeys(k for d in dicts for k in d)})
    if lists:
        items = [i for v in lists for i in v]
        kinds = {i.get("type") if isinstance(i, dict) else None for i in items}
        sizes = sorted({len(v) for v in lists})
        size = f"list of {sizes[0]}" + (f" to {sizes[-1]}" if len(sizes) > 1 else "")
        if len(kinds) > 1 and all(isinstance(k, str) for k in kinds):
            out.append({size: {f"{k} x{len(group)}": shape(group) for k in sorted(kinds)
                               if (group := [i for i in items if i["type"] == k])}})
        else:
            out.append({size: shape(items, key)} if items else size)
    if rest:
        seen: dict[str, list] = {}
        for v in rest:
            name = "null" if v is None else type(v).__name__
            samples = seen.setdefault(name, [])
            if v is not None and v not in samples and len(samples) < SAMPLES and (name != "str" or key in SHOWN):
                samples.append(v)
        out.append(" | ".join(" ".join([n, *(json.dumps(s) for s in got)]) for n, got in seen.items()))
    return out[0] if len(out) == 1 else out


class Run:
    def __init__(self, api: Api):
        self.api, self.calls = api, {}
        self.stopped: str | None = None

    def ask(self, name: str, variables: dict, query: str | None = None):
        """The answer's data. `query` when `name` is not the query's own."""
        query = query or name
        if self.stopped is None and (self.api.points or 0) > MAX_SPENT:
            self.stopped = f"over {MAX_SPENT} points are spent"
        if self.stopped is not None:
            return None
        if any(v is None for v in variables.values()):
            self.calls[name] = {"skipped": "an earlier answer lacked what this asks for"}
            return None
        try:
            r = self.api.query(QUERIES[query], variables, database=query in DATABASE)
        except client_mod.LimitReached as exc:
            self.stopped = str(exc)
            return None
        except client_mod.ApiError as exc:
            self.calls[name] = {"failed": str(exc)}
            return None
        self.calls[name] = {"cost": (r.budget or {}).get("currentRequest"), "errors": r.errors,
                            "bytes": len(json.dumps(r.data)), "answer": shape([r.data])}
        return r.data


def run(api: Api, ref: refs.ReportRef, fight: str = "") -> dict:
    """Asks for each kind once. The character is the first visible one that
    ranked in the report; the guild is the report's, else that character's."""
    report = reports.load(api, ref)
    if api.as_user or report["visibility"] != "public":
        raise LogsError("the formats are read from a public report only")
    chosen = reports.pick_fights(report, fight, ref.fight or "last")[0]
    encounter, zone = reports.boss_id(chosen) or None, at(report, "zone", "id")
    code, fights = ref.code, [chosen["id"]]
    r = Run(api)

    top = {"encounter": encounter, "class": "Any", "spec": "Any", "metric": "default", "difficulty": 0,
           "server": "", "region": "", "page": 1}
    rows = at(r.ask("top", top), "worldData", "encounter", "characterRankings", "rankings")
    first = rows[0] if isinstance(rows, list) and rows else {}
    r.ask("top_one_spec", {**top, "class": at(first, "class"), "spec": at(first, "spec")}, "top")
    r.ask("report_ranks", {"code": code, "fights": fights})
    r.ask("report_ranks_one_metric", {"code": code, "fights": fights, "metric": "default"})
    r.ask("classes", {})

    links = at(r.ask("links", {"code": code}), "reportData", "report")
    seen = [c for c in at(links, "rankedCharacters") or [] if isinstance(c, dict) and not c.get("hidden")]
    # Whether the API finds a character by the name, server and region it gives itself.
    who = seen[0] if seen else {}
    name = who.get("name")
    r.ask("character_by_name", {"a": name, "b": name and name.replace(" ", "-"), "c": name and name.replace(" ", ""),
                                "server": at(who, "server", "slug"), "region": at(who, "server", "region", "slug")})
    ident = who.get("id")
    one = {"metric": "default", "difficulty": 0, "spec": "Any"}
    r.ask("character", {"id": ident})
    r.ask("character_encounter", {"id": ident, "encounter": encounter, **one})
    r.ask("character_zone", {"id": ident, "zone": zone, **one})
    r.ask("character_reports", {"id": ident, "limit": 3})

    guild = at(links, "guild", "id") or next((g.get("id") for c in seen for g in c.get("guilds") or []), None)
    got = at(r.ask("guild", {"id": guild}), "guildData", "guild")
    r.ask("guild_by_name", {"name": at(got, "name"), "server": at(got, "server", "slug"),
                            "region": at(got, "server", "region", "slug")})
    r.ask("guild_members", {"id": guild, "page": 1})
    r.ask("guild_attendance", {"id": guild, "nights": 2})
    r.ask("guild_reports", {"id": guild, "limit": 3})
    r.ask("guild_ranks", {"id": guild, "zone": zone})

    span = {**{k: v for k, v in tables.DEFAULTS.items() if k != "view"}, "type": "All", "limit": events.PAGE,
            "code": code, "fights": fights, "start": chosen["startTime"], "end": chosen["endTime"]}
    after = at(r.ask("events", span), "reportData", "report", "events", "nextPageTimestamp")
    r.ask("events_second_page", {**span, "start": after}, "events")
    r.ask("events_combatants", {**span, "type": "CombatantInfo"}, "events")
    return {"host": client_mod.API_HOST, "encounter": encounter, "zone": zone, "queries": api.sent,
            "points_spent": api.points, **({"stopped": r.stopped} if r.stopped else {}), "calls": r.calls}
