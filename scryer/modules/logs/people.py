"""logs_character and logs_guild, and how a character or guild is found."""
from __future__ import annotations

from scryer.core.envelope import cap_rows, envelope
from scryer.modules.logs import access, refs, reports
from scryer.modules.logs import client as client_mod
from scryer.modules.logs.access import Api, LogsError, at

CLASSES_TTL = 30 * 86400
MAX_NIGHTS = 25             # the API's own cap
ROWS = 100

_SERVER = "server { name slug region { slug } }"
_CHARACTER = f"id name level classID hidden guildRank faction {{ name }} {_SERVER} guilds {{ id name }}"
_REPORTS = "{ total has_more_pages data { code title startTime endTime visibility zone { id name } } }"

LINKS = """query($code: String!) { reportData { report(code: $code) {
  region { slug } guild { id name } rankedCharacters { %s } } } }""" % _CHARACTER
CHARACTER = "query($id: Int!) { characterData { character(id: $id) { %s } } }" % _CHARACTER
# Forever names have a space; the spellings are asked for in one query.
BY_NAME = """query($a: String, $b: String, $c: String, $server: String, $region: String) { characterData {
  a: character(name: $a, serverSlug: $server, serverRegion: $region) { %s }
  b: character(name: $b, serverSlug: $server, serverRegion: $region) { %s }
  c: character(name: $c, serverSlug: $server, serverRegion: $region) { %s } } }""" % ((_CHARACTER,) * 3)
CHARACTER_REPORTS = """query($id: Int!, $limit: Int) { characterData { character(id: $id) {
  recentReports(limit: $limit) %s } } }""" % _REPORTS

_GUILD = f"id name description stealthMode competitionMode faction {{ name }} {_SERVER} tags {{ id name }} teams {{ id name }}"
GUILD = "query($id: Int!) { guildData { guild(id: $id) { %s } } }" % _GUILD
GUILD_BY_NAME = """query($name: String, $server: String, $region: String) { guildData {
  guild(name: $name, serverSlug: $server, serverRegion: $region) { %s } } }""" % _GUILD
_RANKS = "{ worldRank { number } regionRank { number } serverRank { number } }"
GUILD_RANKS = """query($id: Int!, $zone: Int) { guildData { guild(id: $id) { zoneRanking(zoneId: $zone) {
  progress %s speed %s } } } }""" % (_RANKS, _RANKS)
GUILD_REPORTS = "query($id: Int, $limit: Int) { reportData { reports(guildID: $id, limit: $limit) %s } }" % _REPORTS
GUILD_MEMBERS = """query($id: Int!, $page: Int) { guildData { guild(id: $id) { members(limit: 100, page: $page) {
  total has_more_pages data { id name classID level guildRank } } } } }"""
GUILD_ATTENDANCE = """query($id: Int!, $nights: Int) { guildData { guild(id: $id) { attendance(limit: $nights) {
  total has_more_pages data { code startTime zone { id name } players { name type presence } } } } } }"""

CLASSES = "{ gameData { classes { id name slug specs { id name slug } } } }"


def classes(api: Api) -> list[dict]:
    return api.read("the class list", CLASSES, {}, ("gameData", "classes"), ttl=CLASSES_TTL) or []


def _plain(name: str | None) -> str:
    return (name or "").casefold().replace("-", " ").strip()


def links(api: Api, link: str) -> tuple[refs.ReportRef, dict, dict]:
    """A public report: its reference, its own data, and its guild, region and ranked characters."""
    ref = refs.parse(link)
    report = reports.load(api, ref)
    if api.as_user or report["visibility"] == "private":
        raise LogsError("rankings, characters and guilds are not read from a private report")
    got = api.read("the report's characters", LINKS, {"code": ref.code}, ("reportData", "report"),
                   report=ref.code, revision=report["revision"])
    return ref, report, got or {}


def find_character(api: Api, text: str, server: str = "", region: str = "", report: str = "") -> dict:
    """The API's own fields of the character `text` names: its ID, its link, or
    its name, on a server or in a report."""
    w = refs.who("character", text, server, region)
    if w.ident:
        got = api.read("the character", CHARACTER, {"id": w.ident}, ("characterData", "character"))
        if got is None:
            raise LogsError(f"Warcraft Logs has no character with ID {w.ident}")
        return got
    if report:
        _, own, found = links(api, report)
        hits = [c for c in found.get("rankedCharacters") or [] if _plain(c.get("name")) == _plain(w.name)]
        if len(hits) == 1:
            return hits[0]
        here = [a for a in reports.actors(own, "Player") if _plain(a.get("name")) == _plain(w.name)]
        if len(hits) > 1:
            raise LogsError(f"several characters of the report are named {w.name!r}", "Pass the ID of one.",
                            matches=[brief(c) for c in hits])
        if not here:
            raise LogsError(f"the report has no player {w.name!r}", "Use a name from logs_report.")
        w = refs.Who(name=w.name, server=w.server or refs.slug(here[0].get("server") or ""),
                     region=w.region or str(at(found, "region", "slug") or ""))
    if not w.server or not w.region:
        raise LogsError("a character's name needs its server and region",
                        "Pass server= and region= (such as us or eu), or report= of a report the character is in.")
    ways = list(dict.fromkeys((w.name, w.name.replace(" ", "-"), w.name.replace(" ", ""))))
    got = api.read("the character", BY_NAME, {
        "a": ways[0], "b": ways[min(1, len(ways) - 1)], "c": ways[-1], "server": w.server, "region": w.region},
        ("characterData",)) or {}
    hits = {c["id"]: c for c in got.values() if c}
    if len(hits) > 1:
        raise LogsError(f"several characters match {w.name!r}", "Pass the ID of one.",
                        matches=[brief(c) for c in hits.values()])
    if not hits:
        raise LogsError(f"Warcraft Logs did not find a character {w.name!r} on {w.server} ({w.region})",
                        "The API's lookup by name can miss a character the site has. Pass report= of a report with a "
                        "boss kill of theirs, or the ID in the character's link on the site.")
    return next(iter(hits.values()))


def find_guild(api: Api, text: str, server: str = "", region: str = "", report: str = "") -> dict:
    if not text and report:
        guild = links(api, report)[2].get("guild")
        if not guild:
            raise LogsError("the report was uploaded without a guild")
        text = str(guild["id"])
    w = refs.who("guild", text, server, region)
    if w.ident:
        got = api.read("the guild", GUILD, {"id": w.ident}, ("guildData", "guild"))
    elif not w.server or not w.region:
        raise LogsError("a guild's name needs its server and region",
                        "Pass server= and region= (such as us or eu), or report= of one of its reports.")
    else:
        got = api.read("the guild", GUILD_BY_NAME, {"name": w.name, "server": w.server, "region": w.region},
                       ("guildData", "guild"))
    if got is None:
        raise LogsError(f"Warcraft Logs has no guild {text!r}" + ("" if w.ident else f" on {w.server} ({w.region})"))
    return got


def brief(c: dict) -> dict:
    return {"id": c["id"], "name": c.get("name"), "server": at(c, "server", "name"),
            "region": at(c, "server", "region", "slug")}


def report_rows(page: dict | None) -> list[dict]:
    """Public reports only."""
    return [{"title": r.get("title"), "zone": at(r, "zone", "name"), "started": reports._stamp(r.get("startTime")),
             "duration_min": round((r["endTime"] - r["startTime"]) / 60000),
             "source_url": refs.ReportRef(r["code"], refs.DEFAULT_HOST).url}
            for r in (page or {}).get("data") or [] if r and r.get("visibility") == "public"]


def _recent(api: Api, notes: list[str], what: str, query: str, ident: int, path: tuple[str, ...]) -> list[dict] | None:
    """The newest reports. They cost database points, so a spent limit leaves
    them out and the rest of the answer stands."""
    try:
        return report_rows(api.read(what, query, {"id": ident, "limit": 10}, path, database=True))
    except client_mod.LimitReached as exc:
        notes.append(f"recent reports are left out: {exc}")
        return None


def logs_character(cfg, character: str, server: str = "", region: str = "", report: str = "",
                   api: Api | None = None) -> dict:
    api = api or Api(cfg.data_root, cfg.logs_cache_mb)
    notes: list[str] = []
    try:
        c = find_character(api, character, server, region, report)
        named = {k["id"]: k["name"] for k in classes(api)}
        recent = _recent(api, notes, "the character's reports", CHARACTER_REPORTS, c["id"],
                         ("characterData", "character", "recentReports"))
    except access.ERRORS as exc:
        return access.error(exc, api)
    if c.get("hidden"):
        notes.append("the character's rankings are hidden on Warcraft Logs")
    data = {**brief(c), "source_url": refs.who_url("character", c["id"]), "private": False, **api.facts(),
            "class": named.get(c.get("classID")), "level": c.get("level"), "faction": at(c, "faction", "name"),
            "guilds": c.get("guilds") or [], "guild_rank": c.get("guildRank"),
            "rankings_hidden": c.get("hidden"), "recent_reports": recent}
    return envelope(data, source=access.SOURCE, verified="measured", notes=notes)


def logs_guild(cfg, guild: str = "", server: str = "", region: str = "", report: str = "", zone: int = 0,
               nights: int = 0, members: bool = False, page: int = 1, full: bool = False,
               api: Api | None = None) -> dict:
    api = api or Api(cfg.data_root, cfg.logs_cache_mb)
    notes: list[str] = []
    cut = False
    try:
        if not 0 <= nights <= MAX_NIGHTS or page < 1:
            raise LogsError(f"nights is 0 to {MAX_NIGHTS} and page 1 or more")
        g = find_guild(api, guild, server, region, report)
        ident, more = g["id"], {}
        if zone:
            got = api.read("the guild's ranks", GUILD_RANKS, {"id": ident, "zone": zone},
                           ("guildData", "guild", "zoneRanking")) or {}
            more["ranks"] = {"zone_id": zone, **{kind: {k.removesuffix("Rank"): at(got, kind, k, "number") for k in
                                                        ("worldRank", "regionRank", "serverRank")}
                                                 for kind in ("progress", "speed")}}
        more["recent_reports"] = _recent(api, notes, "the guild's reports", GUILD_REPORTS, ident,
                                         ("reportData", "reports"))
        if nights:
            got = api.read("the guild's attendance", GUILD_ATTENDANCE, {"id": ident, "nights": nights},
                           ("guildData", "guild", "attendance")) or {}
            more["attendance"], c = attendance(got.get("data") or [], full)
            cut = cut or c
        if members:
            named = {k["id"]: k["name"] for k in classes(api)}
            got = api.read("the guild's members", GUILD_MEMBERS, {"id": ident, "page": page},
                           ("guildData", "guild", "members")) or {}
            more["members"] = [{"id": m["id"], "name": m.get("name"), "class": named.get(m.get("classID")),
                                "level": m.get("level"), "guild_rank": m.get("guildRank")} for m in got.get("data") or []]
            more["member_total"], more["more_pages"] = got.get("total"), got.get("has_more_pages")
    except access.ERRORS as exc:
        return access.error(exc, api)
    data = {**brief(g), "source_url": refs.who_url("guild", g["id"]), "private": False, **api.facts(),
            "faction": at(g, "faction", "name"), "description": g.get("description") or None,
            "teams": g.get("teams") or [], "report_tags": g.get("tags") or [], **more}
    if g.get("stealthMode"):
        notes.append("the guild is in stealth mode on Warcraft Logs: keep it out of artifacts and shared documents")
    if nights:
        notes.append("attendance counts the players in the guild's reports, one report a night; two reports of one "
                     "night count twice")
    return envelope(data, source=access.SOURCE, verified="measured", truncated=cut, notes=notes)


def attendance(nights: list[dict], full: bool) -> tuple[dict, bool]:
    seen: dict[str, dict] = {}
    for night in nights:
        for p in night.get("players") or []:
            row = seen.setdefault(p["name"], {"name": p["name"], "class": p.get("type"), "present": 0, "bench": 0,
                                              "missed": []})
            row["present"] += p.get("presence") == 1
            row["bench"] += p.get("presence") == 2
    for row in seen.values():
        row["missed"] = [i for i, n in enumerate(nights, 1)
                         if row["name"] not in {p["name"] for p in n.get("players") or []}]
        if not row["bench"]:
            del row["bench"]
    rows, cut = cap_rows(sorted(seen.values(), key=lambda r: (-r["present"], r["name"])), ROWS, full)
    return {"nights": [{"night": i, "started": reports._stamp(n.get("startTime")), "zone": at(n, "zone", "name"),
                        "players": len(n.get("players") or []),
                        "source_url": refs.ReportRef(n["code"], refs.DEFAULT_HOST).url}
                       for i, n in enumerate(nights, 1)], "players": rows}, cut
