"""logs_events: the events of one fight in order, named and trimmed.

A page of the API holds up to PAGE events and costs a point whatever its size,
so it is read whole and kept, and `offset` goes through it without a query.
"""
from __future__ import annotations

import re
from collections import Counter

from scryer.core.envelope import cap_rows, envelope
from scryer.modules.logs import access, ledger, refs, reports, tables
from scryer.modules.logs.access import Api, LogsError
from scryer.modules.logs.names import Names

TYPES = ("All", "Buffs", "Casts", "CombatantInfo", "DamageDone", "DamageTaken", "Deaths", "Debuffs",
         "Dispels", "Healing", "Interrupts", "Resources", "Summons", "Threat")
PAGE = 10000
ROWS = 100
FORMAT = "the events are not in a format this Scryer reads; they are not shown"

EVENTS = """query($code: String!, $fights: [Int], $type: EventDataType, $start: Float, $end: Float,
  $limit: Int, $side: HostilityType, $source: Int, $target: Int, $ability: Float, $filter: String,
  $sourceAuras: String, $sourceAurasAbsent: String, $targetAuras: String,
  $targetAurasAbsent: String, $deaths: Int) {
  reportData { report(code: $code) { revision visibility
    events(fightIDs: $fights, dataType: $type, startTime: $start, endTime: $end, limit: $limit,
      hostilityType: $side, sourceID: $source, targetID: $target, abilityID: $ability,
      filterExpression: $filter, sourceAurasPresent: $sourceAuras, sourceAurasAbsent: $sourceAurasAbsent,
      targetAurasPresent: $targetAuras, targetAurasAbsent: $targetAurasAbsent, wipeCutoff: $deaths) {
      data nextPageTimestamp }
  } } }"""

ACTORS = {"sourceID": "source", "targetID": "target", "attackerID": "attacker", "killerID": "killer"}
SPELLS = {"abilityGameID": "ability", "extraAbilityGameID": "extra_ability",
          "killingAbilityGameID": "killing_ability"}
# The API does not document these; matched with a combat log of the same fight.
HITS = {0: "miss", 1: "hit", 2: "crit", 4: "blocked", 6: "glancing", 7: "dodge", 8: "parry", 10: "immune",
        14: "resist", 15: "crushing", 16: "partial resist"}
BUFFS_NOTE = ("buffs is the game's own list at the pull, which lacks most raid buffs and every Battle Shout, Trueshot Aura, "
              "Leader of the Pack and Moonkin Aura: a buff missing there may have been up")
LEFT_OUT = {"timestamp", "type", "fight", "sourceMarker", "targetMarker"}
SLOTS = ("head", "neck", "shoulder", "shirt", "chest", "waist", "legs", "feet", "wrist", "hands", "finger1",
         "finger2", "trinket1", "trinket2", "back", "main_hand", "off_hand", "ranged", "tabard")


def fetch(api: Api, ref: refs.ReportRef, report: dict, fight: dict, variables: dict) -> dict:
    """One page: {data, nextPageTimestamp}."""
    variables = {"code": ref.code, "fights": [fight["id"]], "limit": PAGE, **variables}
    key = api.key(EVENTS, variables, report["revision"])
    page = api.kept(key)
    if page is not None:
        return page
    r = api.query(EVENTS, variables)
    got = access.at(r.data, "reportData", "report")
    if r.errors or not isinstance(got, dict):
        raise LogsError("Warcraft Logs did not give the events: "
                        + ("; ".join(r.errors)[:300] or "no report in the answer"),
                        None if got else "Call logs_report with refresh=true: the report may be private or gone now.")
    if got.get("revision") != report["revision"]:
        raise LogsError("the report was exported again since its fights were read",
                        "Call logs_report with refresh=true, then this again.")
    page = got.get("events")
    if not isinstance(page, dict) or not isinstance(page.get("data"), list):
        raise LogsError(FORMAT)
    if not api.as_user and got.get("visibility") != "private" and not fight.get("inProgress"):
        api.cache.put(key, page, api.clock(), report=ref.code, revision=report["revision"], ttl=None)
    return page


def _snake(key: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key).lower()


class Reader:
    def __init__(self, report: dict, fight: dict, names: Names):
        self.actors = {a["id"]: a.get("name") for a in reports.actors(report)}
        self.spells = {int(a["gameID"]): a.get("name") for a in report["masterData"].get("abilities") or []
                       if a.get("gameID") is not None}
        self.start, self.names = fight["startTime"], names
        self.nested: set[str] = set()       # keys of parts that are not shown

    def seconds(self, event) -> float:
        ts = ledger.number(event.get("timestamp")) if isinstance(event, dict) else None
        if ts is None or not isinstance(event.get("type"), str):
            raise LogsError(FORMAT)
        return round((ts - self.start) / 1000, 3)

    def row(self, event: dict) -> dict:
        out = {"at_s": self.seconds(event), "event": event["type"]}
        if event["type"] == "combatantinfo":
            return {**out, **self.combatant(event)}
        for key, name in ACTORS.items():
            ident = event.get(key)
            if ident is not None and ident != -1:       # -1: nobody, such as a cast without a target
                out[name] = self.actors.get(ident) or f"actor {ident}"
        for key, name in SPELLS.items():
            ident = event.get(key)
            if ident:
                out[name] = self.spells.get(int(ident)) or f"spell {ident}"
                out["spell_id" if name == "ability" else f"{name}_id"] = ident
        for key, value in event.items():
            if key in LEFT_OUT or key in ACTORS or key in SPELLS or value is None or value is False:
                continue
            if isinstance(value, (dict, list)):
                self.nested.add(key)
            elif key == "hitType":
                out["hit"] = HITS.get(value, value)
            else:
                out[_snake(key)] = value
        return out

    def combatant(self, event: dict) -> dict:
        """A player at the pull: gear, buffs and the character's own stats."""
        gear = []
        for i, item in enumerate(event.get("gear") or []):
            if not isinstance(item, dict) or not item.get("id"):
                continue
            row = {"slot": SLOTS[i] if i < len(SLOTS) else str(i), "item_id": item["id"],
                   "name": self.names.client("item", item["id"]), "item_level": item.get("itemLevel")}
            for key, name in (("permanentEnchant", "enchant"), ("temporaryEnchant", "temporary_enchant")):
                if item.get(key):
                    row |= {name: self.names.client("enchant", item[key]), f"{name}_id": item[key]}
            gear.append({k: v for k, v in row.items() if v is not None})
        plain = {"timestamp", "type", "fight", "sourceID", "faction", "specID", "expansion"}
        return {"source": self.actors.get(event.get("sourceID")) or f"actor {event.get('sourceID')}",
                "stats": {_snake(k): v for k, v in event.items()
                          if k not in plain and ledger.number(v)},
                "gear": gear,
                "buffs": [{"name": a.get("name"), "spell_id": a.get("ability"),
                           "from": self.actors.get(a.get("source"))}
                          for a in event.get("auras") or [] if isinstance(a, dict)]}


def logs_events(cfg, link: str, type_: str = "All", fight: str = "", from_s: float = 0, to_s: float = 0,
                source: str = "", target: str = "", ability: str = "", enemies: bool = False,
                filter_: str = "", source_auras: str = "", source_auras_absent: str = "",
                target_auras: str = "", target_auras_absent: str = "", until_deaths: int = 0,
                offset: int = 0, full: bool = False, api: Api | None = None) -> dict:
    api = api or Api(cfg.data_root, cfg.logs_cache_mb)
    try:
        ref = refs.parse(link)
        kind = tables.one_of("type", type_, TYPES)
        report = reports.load(api, ref)
        reports.check_open(report)
        chosen = reports.pick_fights(report, fight, ref.fight)
        if len(chosen) != 1:
            raise LogsError("events are read for one fight at a time",
                            "Pass fight= as one ID; logs_table takes several fights.")
        one = chosen[0]
        length = one["endTime"] - one["startTime"]
        start, end = round(from_s * 1000), round(to_s * 1000) or length
        if not 0 <= start < end or start > length or offset < 0:
            raise LogsError(f"from_s and to_s are seconds into the fight, which lasts {length / 1000:g} s")
        narrowed = tables.filters(report, source, target, ability, enemies, filter_, source_auras,
                                  source_auras_absent, target_auras, target_auras_absent, until_deaths)
        page = fetch(api, ref, report, one, {"type": kind, **narrowed, "start": one["startTime"] + start,
                                             "end": one["startTime"] + min(end, length)})
        names = Names(cfg)
        with names:
            read = Reader(report, one, names)
            try:
                counts = Counter(e["type"] for e in page["data"] if read.seconds(e) is not None)
                part, cut = cap_rows(page["data"][offset:], ROWS, full)
                rows = [read.row(e) for e in part]
            except (AttributeError, KeyError, TypeError, ValueError):
                raise LogsError(FORMAT) from None
    except access.ERRORS as exc:
        return access.error(exc, api)
    after = ledger.number(page.get("nextPageTimestamp"))
    data = {**reports.head(report, ref), **api.facts(), "type": kind,
            "fight": {"id": one["id"], "name": one["name"], "kill": one.get("kill"), "duration_s": length / 1000},
            "filters": {k: v for k, v in narrowed.items() if v != tables.DEFAULTS[k]},
            "events_read": len(page["data"]), "events_read_by_type": dict(counts.most_common()),
            "offset": offset, "events": rows}
    data["source_url"] = refs.ReportRef(ref.code, ref.host, one["id"]).url
    notes = ["at_s is seconds into the fight; names of players, NPCs and spells are the report's own"]
    if cut:
        data["next_offset"] = offset + len(rows)
        notes.append("the next events of this page: the same call with offset=next_offset, at no points")
    if after is not None:
        data["next_from_s"] = round((after - one["startTime"]) / 1000, 3)
        notes.append("events_read is one page, not the whole range: the same call with from_s=next_from_s and "
                     "offset=0 reads the next one, for about 1 point")
    if any(isinstance(r.get("hit"), (int, float)) for r in rows):
        notes.append("a number in hit is a kind of the API's that Scryer does not know")
    if any(r["event"] == "combatantinfo" for r in rows):
        notes.append(BUFFS_NOTE)
    if read.nested:
        notes.append(f"parts of the events not shown: {', '.join(sorted(read.nested))}")
    if data["private"]:
        notes.append(reports.UNLISTED_NOTE)
    return envelope(data, source=access.SOURCE, verified="measured", truncated=cut or after is not None, notes=notes)
