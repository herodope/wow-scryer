"""logs_table: one of the site's tables for chosen fights, trimmed.

The API returns a table as untyped JSON that may change without notice, so the
rows are recognised by their keys and anything else is refused, never guessed.
"""
from __future__ import annotations

import re

from scryer.core.envelope import cap_rows, envelope
from scryer.modules.logs import access, ledger, refs, reports
from scryer.modules.logs.access import Api, LogsError
from scryer.modules.logs.names import Names

TYPES = ("Summary", "Buffs", "Casts", "DamageDone", "DamageTaken", "Deaths", "Debuffs", "Dispels",
         "Healing", "Interrupts", "Resources", "Summons", "Survivability", "Threat")
VIEWS = ("Default", "Ability", "Source", "Target")
RATED = ("DamageDone", "DamageTaken", "Healing")    # total per second makes sense
# The API's own defaults for the arguments a call leaves out.
DEFAULTS = {"type": "Summary", "view": "Default", "side": "Friendlies", "source": 0, "target": 0,
            "ability": 0, "filter": "", "sourceAuras": "", "sourceAurasAbsent": "", "targetAuras": "",
            "targetAurasAbsent": "", "deaths": 0}
ROWS = 40

TABLE = """query($code: String!, $fights: [Int], $type: TableDataType, $view: ViewType,
  $side: HostilityType, $source: Int, $target: Int, $ability: Float, $filter: String,
  $sourceAuras: String, $sourceAurasAbsent: String, $targetAuras: String,
  $targetAurasAbsent: String, $deaths: Int) {
  reportData { report(code: $code) { revision visibility
    table(fightIDs: $fights, dataType: $type, viewBy: $view, hostilityType: $side, sourceID: $source,
      targetID: $target, abilityID: $ability, filterExpression: $filter,
      sourceAurasPresent: $sourceAuras, sourceAurasAbsent: $sourceAurasAbsent,
      targetAurasPresent: $targetAuras, targetAurasAbsent: $targetAurasAbsent, wipeCutoff: $deaths)
  } } }"""


def one_of(what: str, text: str, allowed: tuple[str, ...]) -> str:
    plain = re.sub(r"[\s_-]", "", str(text)).lower()
    for a in allowed:
        if a.lower() == plain:
            return a
    raise LogsError(f"{what} must be one of {', '.join(allowed)}, not {text!r}")


def filters(report: dict, source: str, target: str, ability: str, enemies: bool, filter_: str,
            source_auras: str, source_auras_absent: str, target_auras: str, target_auras_absent: str,
            until_deaths: int) -> dict:
    """The variables of a table's or an events query that narrow it."""
    return {"side": "Enemies" if enemies else "Friendlies",
            "source": reports.actor_id(report, source) if source else 0,
            "target": reports.actor_id(report, target) if target else 0,
            "ability": reports.ability_id(report, ability) if ability else 0,
            "filter": filter_.strip(), "sourceAuras": source_auras,
            "sourceAurasAbsent": source_auras_absent, "targetAuras": target_auras,
            "targetAurasAbsent": target_auras_absent, "deaths": until_deaths}


def fetch(api: Api, ref: refs.ReportRef, report: dict, fights: list[dict], variables: dict,
          max_points: float | None = None) -> dict:
    """The table's `data` object."""
    variables = {"code": ref.code, "fights": [f["id"] for f in fights], **variables}
    key = api.key(TABLE, variables, report["revision"])
    table = api.kept(key)
    if table is not None:
        return table
    r = api.query(TABLE, variables, max_points)
    got = ((r.data or {}).get("reportData") or {}).get("report")
    if r.errors or not isinstance(got, dict):
        raise LogsError("Warcraft Logs did not give the table: "
                        + ("; ".join(r.errors)[:300] or "no report in the answer"),
                        None if got else "Call logs_report with refresh=true: the report may be private or gone now.")
    if got.get("revision") != report["revision"]:
        raise LogsError("the report was exported again since its fights were read",
                        "Call logs_report with refresh=true, then this again.")
    table = got.get("table")
    table = table.get("data") if isinstance(table, dict) else None
    if not isinstance(table, dict):
        raise LogsError("the table is not in a format this Scryer reads")
    if not api.as_user and got.get("visibility") != "private" and not any(f.get("inProgress") for f in fights):
        api.cache.put(key, table, api.clock(), report=ref.code, revision=report["revision"], ttl=None)
    return table


# --- rows -------------------------------------------------------------------------


FORMAT = "the {} table is not in a format this Scryer reads; its numbers are not shown"


def _seconds(ms) -> float | None:
    return None if ms is None else round(ms / 1000, 1)


def _full(row: dict) -> dict:
    return {k: v for k, v in row.items() if v not in (None, 0, "", [], {})}


class Rows:
    """Trims the rows of one table. `total` and `time_ms` are the table's own."""

    def __init__(self, kind: str, names: Names, time_ms: float | None, total: float | None = None):
        self.kind, self.names, self.time, self.total = kind, names, time_ms, total

    def bad(self) -> LogsError:
        return LogsError(FORMAT.format(self.kind))

    def number(self, row: dict, key: str) -> float:
        v = ledger.number(row.get(key))
        if v is None:
            raise self.bad()
        return v

    def _name(self, row) -> str:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise self.bad()
        return row["name"]

    def spell(self, row: dict) -> dict:
        return {"name": self._name(row), "spell_id": row.get("guid"),
                **self.names.label("spell", ledger.number(row.get("guid")), row["name"])}

    def actor(self, row: dict) -> dict:
        kind, icon = row.get("type"), str(row.get("icon") or "")
        return {"name": self._name(row), "id": row.get("id"), "type": kind,
                "spec": icon.partition("-")[2] if icon.startswith(f"{kind}-") else None}

    def amount(self, row: dict) -> dict:
        total = self.number(row, "total")
        out = {"total": total}
        if self.kind in RATED and self.time:
            out["per_second"] = round(total / self.time * 1000, 1)
        if self.total:
            out["share_pct"] = round(100 * total / self.total, 1)
        return out

    def top(self, row: dict, key: str) -> list[dict]:
        """A nested list: name and total. The API itself sends at most five."""
        rows = [r for r in row.get(key) or [] if ledger.number(r.get("total"))]
        rows.sort(key=lambda r: -r["total"])
        return [{**({"name": self._name(r)} if r.get("guid") is None else self.spell(r)),
                 "total": r["total"]} for r in rows]

    def entry(self, row: dict) -> dict:
        """A row of the tables that count something, per actor or per spell."""
        nested = {f"top_{k}": self.top(row, k) for k in ("abilities", "targets", "sources")}
        rest = {"total_reduced": row.get("totalReduced"), "overheal": row.get("overheal"),
                "blocked": row.get("blocked")}
        if row.get("id") is not None:
            active = ledger.number(row.get("activeTime"))
            return _full({**self.actor(row), "item_level": row.get("itemLevel"), **self.amount(row), **rest,
                          "active_pct": round(100 * active / self.time, 1) if active and self.time else None,
                          **nested})
        count = lambda key: {d.get("type"): d.get("count") for d in row.get(key) or []}  # noqa: E731
        return _full({**self.spell(row), "actor": row.get("actorName"), **self.amount(row), **rest,
                      "uses": row.get("uses"), "hits": row.get("hitCount"), "crits": row.get("critHitCount"),
                      "ticks": row.get("tickCount"), "tick_crits": row.get("critTickCount"),
                      "misses": row.get("missCount"), "miss_kinds": count("missdetails"),
                      "hit_kinds": count("hitdetails"), "uptime_s": _seconds(row.get("uptime")), **nested})

    def aura(self, row: dict) -> dict:
        up = self.number(row, "totalUptime")
        return {**self.spell(row), "uptime_pct": round(100 * up / self.time, 1) if self.time else None,
                "uptime_s": _seconds(up), "uses": row.get("totalUses")}

    def death(self, row: dict, fights: dict[int, dict]) -> dict:
        fight = fights.get(row.get("fight"))
        if fight is None:
            raise self.bad()
        taken, healed = row.get("damage") or {}, row.get("healing") or {}
        blow = row.get("killingBlow")
        return _full({**self.actor(row), "fight": fight["id"],
                      "at_s": _seconds(self.number(row, "timestamp") - fight["startTime"]),
                      "killing_blow": self.spell(blow) if blow else None, "overkill": row.get("overkill"),
                      "last_s": _seconds(row.get("deathWindow")), "damage_taken": taken.get("total"),
                      "healing_received": healed.get("total"), "top_abilities": self.top(taken, "abilities"),
                      "top_sources": self.top(taken, "sources")})

    def stopped(self, row: dict) -> dict:
        """A spell that was dispelled or interrupted, and by whom."""
        def counts(rows) -> dict:
            return {self._name(r): self.number(r, "total") for r in rows or []}

        return {**self.spell(row), "total": self.number(row, "spellsInterrupted"),
                "begun": self.number(row, "spellsBegun"), "completed": self.number(row, "spellsCompleted"),
                "by": [{"name": self._name(d), "id": d.get("id"), "total": self.number(d, "total"),
                        "with": counts(d.get("abilities")), "on": counts(d.get("actors"))}
                       for d in sorted(row["details"], key=_by("total"))]}

    def threat(self, row: dict) -> dict:
        return {**_full(self.actor(row)), "uptime_s": _seconds(self.number(row, "totalUptime")),
                "targets": [{"name": self._name(t), "id": t.get("id"),
                             "uptime_s": _seconds(self.number(t, "totalUptime"))}
                            for t in row.get("targets") or []]}


def _list(data: dict, key: str, kind: str) -> list:
    if not isinstance(data.get(key), list):
        raise LogsError(FORMAT.format(kind))
    return data[key]


def _by(key: str):
    return lambda r: -(ledger.number(r.get(key)) or 0) if isinstance(r, dict) else 0


def parse(kind: str, data: dict, fights: list[dict], names: Names) -> dict:
    """{section: rows}, each sorted with the highest first."""
    time_ms = ledger.number(data.get("totalTime"))

    def counted(rows: list, kind_: str = kind) -> list[dict]:
        total = sum(ledger.number(r.get("total")) or 0 for r in rows if isinstance(r, dict))
        make = Rows(kind_, names, time_ms, total)
        return [make.entry(r) for r in sorted(rows, key=_by("total")) if make.number(r, "total")]

    make = Rows(kind, names, time_ms)
    if kind in ("Buffs", "Debuffs"):
        return {"rows": [make.aura(r) for r in sorted(_list(data, "auras", kind), key=_by("totalUptime"))]}
    if kind == "Deaths":
        by_id = {f["id"]: f for f in fights}
        return {"rows": [make.death(r, by_id) for r in _list(data, "entries", kind)]}
    if kind == "Threat":
        return {"rows": [make.threat(r) for r in sorted(_list(data, "threat", kind), key=_by("totalUptime"))]}
    if kind == "Survivability":
        return {"deaths_by_player": counted([r for r in _list(data, "actortotals", kind) if r.get("total")]),
                "deaths_by_ability": counted(_list(data, "abilitytotals", kind))}
    if kind == "Resources":
        if _list(data, "resources", kind):
            raise LogsError(FORMAT.format(kind))
        return {"rows": []}
    if kind == "Summary":
        players = [_full({**make.actor(p), "spec": ", ".join(s.get("spec", "") for s in p.get("specs") or []),
                          "role": ", ".join(s.get("role", "") for s in p.get("specs") or [])})
                   for p in _list(data, "composition", kind)]
        deaths = [_full({**make.actor(d), "at_s": _seconds(d.get("deathTime")),
                         "killing_blow": make.spell(d["ability"]) if d.get("ability") else None})
                  for d in _list(data, "deathEvents", kind)]
        return {"players": players, "damage_done": counted(_list(data, "damageDone", kind), "DamageDone"),
                "healing_done": counted(_list(data, "healingDone", kind), "Healing"),
                "damage_taken_by_ability": counted(_list(data, "damageTaken", kind), "DamageTaken"),
                "deaths": deaths}
    rows = _list(data, "entries", kind)
    if kind in ("Dispels", "Interrupts"):       # one group that holds the rows
        rows = [make.stopped(r) for g in rows for r in _list(g, "entries", kind)]
        return {"rows": sorted(rows, key=_by("total"))}
    return {"rows": counted(rows)}


# --- the tool ---------------------------------------------------------------------


NESTED_NOTE = ("top_abilities, top_targets and top_sources are the site's five highest, so they need not "
               "add up to the row's total; view='Ability' or source= lists everything")
STOPPED_NOTE = ("total: how often the spell was dispelled or interrupted, of the times it was begun; "
                "completed: the times it was not")
REDUCED_NOTE = ("the site shows total; total_reduced (the API's totalReduced, undocumented) left out pets and "
                "totems where it was checked, in damage done")


def logs_table(cfg, link: str, type_: str = "DamageDone", fights: str = "", view: str = "Default",
               source: str = "", target: str = "", ability: str = "", enemies: bool = False,
               filter_: str = "", source_auras: str = "", source_auras_absent: str = "",
               target_auras: str = "", target_auras_absent: str = "", until_deaths: int = 0,
               max_points: float = 0, full: bool = False, api: Api | None = None) -> dict:
    api = api or Api(cfg.data_root, cfg.logs_cache_mb)
    try:
        ref = refs.parse(link)
        kind, view = one_of("type", type_, TYPES), one_of("view", view, VIEWS)
        report = reports.load(api, ref)
        reports.check_open(report)
        chosen = reports.pick_fights(report, fights, ref.fight)
        variables = {"type": kind, "view": view, **filters(
            report, source, target, ability, enemies, filter_, source_auras, source_auras_absent,
            target_auras, target_auras_absent, until_deaths)}
        table = fetch(api, ref, report, chosen, variables, max_points or None)
        names = Names(cfg)
        with names:
            try:
                sections = parse(kind, table, chosen, names)
            except (AttributeError, KeyError, TypeError):
                raise LogsError(FORMAT.format(kind)) from None
    except access.ERRORS as exc:
        return access.error(exc, api)
    time_ms = ledger.number(table.get("totalTime"))
    data = {**reports.head(report, ref), **api.facts(), "type": kind, "view": view,
            "fights": [{"id": f["id"], "name": f["name"], "kill": f.get("kill"),
                        "duration_s": _seconds(f["endTime"] - f["startTime"])} for f in chosen],
            "time_s": _seconds(time_ms),
            "filters": {k: v for k, v in variables.items() if k not in ("type", "view") and v != DEFAULTS[k]}}
    if len(chosen) == 1:
        data["source_url"] = refs.ReportRef(ref.code, ref.host, chosen[0]["id"]).url
    if kind not in ("Buffs", "Debuffs", "Deaths", "Threat", "Resources"):
        data["totals"] = {k: sum(r.get("total", 0) for r in rows) for k, rows in sections.items()
                          if any("total" in r for r in rows)}
    cut = False
    for key, rows in sections.items():          # after the totals, which count every row
        sections[key], c = cap_rows(rows, ROWS, full)
        if c:
            data.setdefault("rows_in_all", {})[key] = len(rows)
        cut = cut or c
    text = str(sections)
    notes = [names.note()]
    if "'top_" in text:
        notes.append(NESTED_NOTE)
    if "'total_reduced'" in text:
        notes.append(REDUCED_NOTE)
    if kind in ("Dispels", "Interrupts") and sections["rows"]:
        notes.append(STOPPED_NOTE)
    if data["private"]:
        notes.append(reports.UNLISTED_NOTE)
    return envelope({**data, **sections}, source=access.SOURCE, verified="measured", truncated=cut, notes=notes)
