"""logs_rankings: the percentiles of a report's players, those of one
character, or one page of an encounter's ranking.

The API calls these answers plain JSON that may change without notice: rows
are recognised by their keys and anything else is refused.
"""
from __future__ import annotations

from scryer.core.envelope import cap_rows, envelope
from scryer.modules.logs import access, ledger, people, refs, reports, tables
from scryer.modules.logs.access import Api, LogsError, at
from scryer.modules.logs.names import Names

METRICS = ("default", "dps", "hps", "bossdps", "tankhps", "wdps", "playerspeed")
PER_PAGE = 100
ROWS = 25
FORMAT = "the rankings are not in a format this Scryer reads; they are not shown"

TOP = """query($encounter: Int!, $class: String, $spec: String, $metric: CharacterRankingMetricType,
  $difficulty: Int, $server: String, $region: String, $page: Int) { worldData { encounter(id: $encounter) {
  id name zone { id name } characterRankings(className: $class, specName: $spec, metric: $metric,
    difficulty: $difficulty, serverSlug: $server, serverRegion: $region, page: $page) } } }"""
REPORT_RANKS = """query($code: String!, $fights: [Int], $metric: ReportRankingMetricType) { reportData {
  report(code: $code) { rankings(fightIDs: $fights, playerMetric: $metric) } } }"""
# The API's default metric ranks healers by their damage.
ROLE_RANKS = """query($code: String!, $fights: [Int]) { reportData { report(code: $code) {
  dps: rankings(fightIDs: $fights, playerMetric: dps) hps: rankings(fightIDs: $fights, playerMetric: hps) } } }"""
CHARACTER_ENCOUNTER = """query($id: Int!, $encounter: Int!, $metric: CharacterRankingMetricType, $difficulty: Int,
  $spec: String) { characterData { character(id: $id) { encounterRankings(encounterID: $encounter,
    metric: $metric, difficulty: $difficulty, specName: $spec) } } }"""
CHARACTER_ZONE = """query($id: Int!, $zone: Int, $metric: CharacterPageRankingMetricType, $difficulty: Int,
  $spec: String) { characterData { character(id: $id) { zoneRankings(zoneID: $zone, metric: $metric,
    difficulty: $difficulty, specName: $spec) } } }"""

HEALER_NOTE = "a healer's percentile needs metric=hps: the default ranks by damage"
MOVES_NOTE = "percentiles and ranks move as others log kills; read_at says when these were read"


def _round(v) -> float | None:
    v = ledger.number(v)
    return None if v is None else round(v, 1)


def _full(row: dict) -> dict:
    return {k: v for k, v in row.items() if v is not None}


def _list(data, key: str) -> list:
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        raise LogsError(f"Warcraft Logs did not give the rankings: {data['error'][:300]}")
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise LogsError(FORMAT)
    return data[key]


def class_and_spec(api: Api, class_: str, spec: str) -> tuple[str, str]:
    """The API's slugs, checked, because it is asked with them."""
    if not class_ and not spec:
        return "Any", "Any"
    known = people.classes(api)
    if not class_:
        raise LogsError("a spec needs its class", "Pass player_class= too.")
    name = tables.one_of("player_class", class_, tuple(c["slug"] for c in known))
    specs = next(c["specs"] for c in known if c["slug"] == name)
    return name, tables.one_of("spec", spec, tuple(s["slug"] for s in specs)) if spec else "Any"


def encounter_id(text: str, report: dict | None) -> int:
    text = str(text).strip()
    if text.isdigit() and int(text):
        return int(text)
    found = {reports.boss_id(f) for f in (report or {}).get("fights") or []
             if reports.is_boss(f) and f["name"].casefold() == text.casefold()}
    if len(found) == 1:
        return found.pop()
    raise LogsError(f"no encounter {text!r}" + (" in the report" if report else ""),
                    "Pass the encounter_id that logs_report gives for the boss, or its name together with report=.")


# --- the three kinds ----------------------------------------------------------------


def of_report(api: Api, link: str, fights: str, metric: str, names: Names) -> tuple[dict, list[str]]:
    ref = refs.parse(link)
    report = reports.load(api, ref)
    if api.as_user or report["visibility"] == "private":
        raise LogsError("rankings are not read for a private report")
    chosen = [f for f in reports.pick_fights(report, fights or ("" if ref.fight else "kills"), ref.fight) if f.get("kill")]
    if not chosen:
        raise LogsError("only kills are ranked", "Pass fights= as kills or the IDs of kills.")
    variables = {"code": ref.code, "fights": [f["id"] for f in chosen]}
    by_role = metric == "default"
    got = api.read("the report's rankings", ROLE_RANKS if by_role else REPORT_RANKS,
                   variables if by_role else {**variables, "metric": metric}, ("reportData", "report"),
                   database=True, report=ref.code, revision=report["revision"]) or {}
    sets = {m: {f["fightID"]: f for f in _list(got.get(m), "data")} for m in ("dps", "hps")} if by_role else {
        metric: {f["fightID"]: f for f in _list(got.get("rankings"), "data")}}
    out = []
    for fight in chosen:
        row = {"fight": fight["id"], "encounter": fight["name"], "encounter_id": reports.boss_id(fight),
               **names.label("encounter", reports.boss_id(fight), fight["name"]), "players": []}
        for m, by_id in sets.items():
            f = by_id.get(fight["id"])
            if f is None:
                continue
            row |= _full({"duration_s": round(f["duration"] / 1000, 1), "deaths": f.get("deaths"),
                          "speed": _team(f.get("speed")), "execution": _team(f.get("execution"))})
            for role, group in f["roles"].items():
                if by_role and (role == "healers") != (m == "hps"):
                    continue
                for c in _list(group, "characters"):
                    row["players"].append(_full({
                        "name": c["name"], "character_id": c.get("id"), "class": c.get("class"), "spec": c.get("spec"),
                        "role": role, "metric": m, "amount": _round(c["amount"]), "percentile": c["rankPercent"],
                        "rank": c.get("rank"), "of": c.get("totalParses"), "item_level": c.get("bracketData")}))
        row["players"].sort(key=lambda p: -(ledger.number(p.get("percentile")) or 0))
        if "duration_s" not in row:
            row["not_ranked"] = True
        out.append(row)
    notes = ["of is how many parses the percentile compares with; a rank with ~ is the site's estimate",
             "speed and execution are the raid's: execution counts deaths and damage taken"]
    if by_role:
        notes.append("healers are ranked by healing (hps), the others by damage (dps)")
    if any(r.get("not_ranked") for r in out):
        notes.append("not_ranked: the API gave no ranking for that kill (it can be new or its boss unranked)")
    data = {**reports.head(report, ref), "zone": report.get("zone"), "fights": out}
    if data["private"]:
        notes.append(reports.UNLISTED_NOTE)
    return data, notes


def _team(rank) -> dict | None:
    return _full({"percentile": rank.get("rankPercent"), "rank": rank.get("rank"), "of": rank.get("totalParses")}) \
        if isinstance(rank, dict) else None


def of_character(api: Api, who: dict, encounter: int | None, zone: int | None, variables: dict,
                 names: Names) -> tuple[dict, list[str]]:
    data = {"character": people.brief(who), "source_url": refs.who_url("character", who["id"]), "private": False}
    if encounter:
        got = api.read("the character's rankings", CHARACTER_ENCOUNTER, {"id": who["id"], "encounter": encounter, **variables},
                       ("characterData", "character", "encounterRankings"), database=True) or {}
        rows = [_full({"percentile": _round(k["rankPercent"]), "percentile_today": _round(k.get("todayPercent")),
                       "of": k.get("rankTotalParses"), "amount": _round(k["amount"]), "spec": k.get("spec"),
                       "item_level": k.get("bracketData"), "duration_s": round(k["duration"] / 1000, 1),
                       "at": reports._stamp(k["startTime"]), "guild": at(k, "guild", "name"),
                       "source_url": _kill(k)}) for k in _list(got, "ranks")]
        rows.sort(key=lambda r: -(r.get("percentile") or 0))
        data |= {"encounter_id": encounter, **_full({
            "kills": got.get("totalKills"), "best_amount": _round(got.get("bestAmount")),
            "median_percentile": _round(got.get("medianPerformance"))}), "ranked_kills": rows}
    else:
        got = api.read("the character's rankings", CHARACTER_ZONE, {"id": who["id"], "zone": zone, **variables},
                       ("characterData", "character", "zoneRankings"), database=True) or {}
        rows = []
        for k in _list(got, "rankings"):
            boss = k["encounter"]
            stars = k.get("allStars") or {}
            rows.append(_full({"encounter": boss["name"], "encounter_id": boss["id"], "kills": k["totalKills"],
                               **names.label("encounter", boss["id"], boss["name"]),
                               **({"percentile": _round(k["rankPercent"]), "median_percentile": _round(k.get("medianPercent")),
                                   "best_amount": _round(k.get("bestAmount")), "spec": k.get("spec"),
                                   "fastest_kill_s": round(k["fastestKill"] / 1000, 1),
                                   "all_star_points": stars.get("points"), "rank": stars.get("rank"),
                                   "region_rank": stars.get("regionRank"), "server_rank": stars.get("serverRank"),
                                   "of": stars.get("total")} if k["totalKills"] else {})}))
        data |= {"zone_id": zone, "best_average": _round(got.get("bestPerformanceAverage")),
                 "median_average": _round(got.get("medianPerformanceAverage")),
                 "all_stars": [_full({"spec": s.get("spec"), "points": s.get("points"), "of_points": s.get("possiblePoints"),
                                      "rank": s.get("rank"), "region_rank": s.get("regionRank"),
                                      "server_rank": s.get("serverRank"), "of": s.get("total")})
                               for s in got.get("allStars") or []], "encounters": rows}
    data["metric"], data["difficulty"] = got.get("metric"), got.get("difficulty")
    notes = ["percentile is against the rankings when the kill was logged" + (
        ", percentile_today against today's" if encounter else "; it is the best kill's, median_percentile that of all")]
    if got.get("metric") != "hps":
        notes.append(HEALER_NOTE)
    if who.get("hidden"):
        notes.append("the character's rankings are hidden on Warcraft Logs, so there may be none here")
    return data, notes


def _kill(k: dict) -> str | None:
    code = at(k, "report", "code")
    return refs.ReportRef(code, refs.DEFAULT_HOST, at(k, "report", "fightID")).url if code else None


def of_encounter(api: Api, encounter: int, page: int, variables: dict, full: bool) -> tuple[dict, list[str], bool]:
    got = api.read("the encounter's rankings", TOP, {"encounter": encounter, "page": page, **variables},
                   ("worldData", "encounter"), database=True)
    if got is None:
        raise LogsError(f"Warcraft Logs has no encounter {encounter}", "Take the encounter_id from logs_report.")
    ranks = got.get("characterRankings")
    rows = [_full({"place": (page - 1) * PER_PAGE + i, "name": k["name"], "class": k.get("class"), "spec": k.get("spec"),
                   "amount": _round(k["amount"]), "item_level": k.get("bracketData"),
                   "duration_s": round(k["duration"] / 1000, 1), "at": reports._stamp(k.get("startTime")),
                   "guild": at(k, "guild", "name"), "server": at(k, "server", "name"),
                   "region": at(k, "server", "region"), "source_url": _kill(k)})
            for i, k in enumerate(_list(ranks, "rankings"), 1)]
    on_page = len(rows)
    rows, cut = cap_rows(rows, ROWS, full)
    zone = at(got, "zone", "id")
    data = {"encounter": got.get("name"), "encounter_id": encounter, "zone": got.get("zone"), "private": False,
            "source_url": f"https://{refs.DEFAULT_HOST}/zone/rankings/{zone}#boss={encounter}", "page": page,
            "rows_on_page": on_page, "more_pages": ranks.get("hasMorePages"), "rankings": rows}
    return data, [HEALER_NOTE] if variables["metric"] not in ("hps", "tankhps") else [], cut


def logs_rankings(cfg, report: str = "", fights: str = "", character: str = "", server: str = "", region: str = "",
                  encounter: str = "", zone: int = 0, metric: str = "default", player_class: str = "", spec: str = "",
                  difficulty: int = 0, page: int = 1, full: bool = False, api: Api | None = None) -> dict:
    api = api or Api(cfg.data_root, cfg.logs_cache_mb)
    names, cut = Names(cfg), False
    try:
        metric = tables.one_of("metric", metric, METRICS)
        if page < 1:
            raise LogsError("page is 1 or more")
        if not (report or character or encounter):
            raise LogsError("say whose rankings", "Pass report= for a raid's parses, character= for one player's, or "
                            "encounter= for the top of a boss.")
        with names:
            try:
                if report and not character and not encounter:
                    data, notes = of_report(api, report, fights, metric, names)
                else:
                    own = people.links(api, report)[1] if report else None
                    boss = encounter_id(encounter, own) if encounter else None
                    if character:
                        zone = zone or at(own, "zone", "id") or 0
                        if not boss and not zone:
                            raise LogsError("say for which raid", "Pass zone= (the zone ID of logs_report), encounter= "
                                            "or report=.")
                        who = people.find_character(api, character, server, region, report)
                        # The class only narrows which specs exist; a character has one.
                        spec = spec and class_and_spec(api, player_class or next(
                            c["slug"] for c in people.classes(api) if c["id"] == who.get("classID")), spec)[1]
                        data, notes = of_character(api, who, boss, zone, {
                            "metric": metric, "difficulty": difficulty, "spec": spec or "Any"}, names)
                    else:
                        class_, spec = class_and_spec(api, player_class, spec)
                        data, notes, cut = of_encounter(api, boss, page, {
                            "class": class_, "spec": spec, "metric": metric, "difficulty": difficulty,
                            "server": refs.slug(server), "region": region.strip().upper()}, full)
            except (AttributeError, KeyError, StopIteration, TypeError):
                raise LogsError(FORMAT) from None
    except access.ERRORS as exc:
        return access.error(exc, api)
    return envelope({**data, **api.facts()}, source=access.SOURCE, verified="measured", truncated=cut,
                    notes=[*notes, MOVES_NOTE])
