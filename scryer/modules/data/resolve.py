"""data_resolve: kind + ID or name -> ID, name and a few key fields.

Kinds (Q2): spell, item, npc, quest, map, area, faction. Everything is read
from the build's wow.db: unprefixed tables are the live view (shipped plus
hotfixes), plain_ tables are as shipped, so `hotfix_only` is a row that exists
live but not in the shipped client. Enum and flag fields are decoded through
meta.py when a mapping exists; the raw value is always shown.

Quests have no name in the client data (QuestV2 has no name column; quest
text lives in the client's WDB cache), so a quest resolves by ID only.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from scryer.modules.data import db as db_mod

KINDS = ("spell", "item", "npc", "quest", "map", "area", "faction")
ALIASES = {"creature": "npc", "zone": "area", "areatable": "area", "spellname": "spell"}
DEFAULT_MATCHES = 10
FULL_MATCHES = 100
TEXT_CAP = 200


@dataclass(frozen=True)
class Kind:
    table: str
    name_col: str | None
    fields: Callable                     # (ctx, row) -> dict
    plain_tables: tuple[str, ...] = ()   # where a shipped row would be


class Ctx:
    def __init__(self, conn, meta, full: bool):
        self.conn, self.meta, self.full = conn, meta, full
        self._cols: dict[str, set] = {}

    def cols(self, table: str) -> set:
        if table not in self._cols:
            self._cols[table] = {c for c, _ in db_mod.columns(self.conn, table)}
        return self._cols[table]

    def row(self, table: str, where: str, args: tuple, order: str = "") -> dict | None:
        if not self.cols(table):
            return None
        cur = self.conn.execute(f'SELECT * FROM "{table}" WHERE {where} {order} LIMIT 1', args)
        r = cur.fetchone()
        return dict(zip([d[0] for d in cur.description], r)) if r else None

    def label(self, table: str, col: str, ident) -> str | None:
        if ident is None or str(ident) == "-1":
            return None
        r = self.row(table, "ID = ?", (ident,))
        return r.get(col) if r else None

    def text(self, v):
        if not isinstance(v, str) or self.full or len(v) <= TEXT_CAP:
            return v
        return v[:TEXT_CAP - 1] + "…"

    def dec(self, table: str, col: str, row: dict):
        """'Name (raw)' for a decoded enum or flag field, else the raw value."""
        raw = row.get(col)
        if raw is None or self.meta is None:
            return raw
        d = self.meta.decode(table, col, raw, row)
        if not d:
            return raw
        if d["kind"] == "enum":
            if d.get("needs_context"):
                return f"{raw} (gated on {d['needs_context']})"
            return f"{d['name']} ({raw})" if d.get("name") else f"{raw} (no name in the mapping)"
        if d["kind"] == "flags":
            names = "|".join(d["names"]) or "none"
            extra = f" +unknown {d['unknown_bits']:#x}" if d.get("unknown_bits") else ""
            return f"{names} ({raw:#x}{extra})" if isinstance(raw, int) else raw
        return raw


def _pick(row: dict, *cols):
    return {c: row.get(c) for c in cols if c in row}


def _root_name(c: Ctx, kind, ident) -> str | None:
    """Name of a spell_reach root. Only kinds whose ID table is certain are
    named (skill_line -> SkillLine, item -> the item name tables); talent,
    talent_tree and class_passive roots stay raw IDs."""
    if ident is None:
        return None
    if kind == "skill_line":
        return c.label("SkillLine", "DisplayName_lang", ident)
    if kind == "item":
        return _item_name(c, ident)
    return None


def _spell(c: Ctx, row: dict) -> dict:
    sid = row["ID"]
    out = {}
    s = c.row("Spell", "ID = ?", (sid,))
    if s:
        out["rank"] = s.get("NameSubtext_lang") or None
        out["description"] = c.text(s.get("Description_lang") or None)
    lv = c.row("SpellLevels", "SpellID = ?", (sid,), "ORDER BY DifficultyID")
    if lv:
        out.update(_pick(lv, "BaseLevel", "SpellLevel", "MaxLevel"))
    misc = c.row("SpellMisc", "SpellID = ?", (sid,), "ORDER BY DifficultyID")
    if misc:
        out["SchoolMask"] = c.dec("SpellMisc", "SchoolMask", misc)
    if c.cols("sod_tags"):
        t = c.row("sod_tags", "spell_id = ?", (sid,))
        out["sod_tag"] = ({"tier": t["tier"], "live_in_forever": t["live_in_forever"],
                           "live_source": t.get("live_source")} if t else None)
    else:
        out["sod_tag"] = "NOT MEASURED: no sod_tags table in this build"
    if c.cols("spell_reach"):
        r = c.row("spell_reach", "spell_id = ?", (sid,))
        if r:
            out["reachable"] = {"reachable": r["reachable"], "root_kind": r.get("root_kind"),
                                "root_id": r.get("root_id")}
            name = _root_name(c, r.get("root_kind"), r.get("root_id"))
            if name:
                out["reachable"]["root_name"] = name
        else:
            out["reachable"] = "NOT MEASURED: no spell_reach row"
    else:
        out["reachable"] = "NOT MEASURED: no spell_reach table in this build"
    return out


def _item(c: Ctx, row: dict) -> dict:
    iid = row["ID"]
    out = {}
    it = c.row("Item", "ID = ?", (iid,))
    if it:
        out["ClassID"] = c.dec("Item", "ClassID", it)
        out["SubclassID"] = c.dec("Item", "SubclassID", it)
        out["InventoryType"] = c.dec("Item", "InventoryType", it)
    sp, src = c.row("ItemSparse", "ID = ?", (iid,)), "ItemSparse"
    if sp is None:
        sp, src = c.row("ItemSearchName", "ID = ?", (iid,)), "ItemSearchName"
    if sp:
        out["OverallQualityID"] = c.dec(src, "OverallQualityID", sp)
        out.update(_pick(sp, "ItemLevel", "RequiredLevel"))
    else:
        out["note"] = "Item row only: no ItemSparse or ItemSearchName row (common, not corruption)"
    return out


def _npc(c: Ctx, row: dict) -> dict:
    out = {"Title_lang": row.get("Title_lang") or None}
    for col in ("Classification", "CreatureType", "CreatureFamily"):
        if col in row:
            out[col] = c.dec("Creature", col, row)
    return out


def _quest(c: Ctx, row: dict) -> dict:
    out = {"name": "unavailable: QuestV2 has no name column; quest text lives in the client's "
                   "WDB cache, not a DB2"}
    x = c.row("QuestLineXQuest", "QuestID = ?", (row["ID"],))
    if x:
        out["quest_line"] = {"id": x.get("QuestLineID"),
                             "name": c.label("QuestLine", "Name_lang", x.get("QuestLineID")),
                             "order": x.get("OrderIndex")}
    return out


def _map(c: Ctx, row: dict) -> dict:
    out = _pick(row, "Directory", "ExpansionID", "MaxPlayers")
    for col in ("InstanceType", "MapType"):
        if col in row:
            out[col] = c.dec("Map", col, row)
    return out


def _area(c: Ctx, row: dict) -> dict:
    out = {}
    if "ContinentID" in row:
        out["ContinentID"] = {"id": row["ContinentID"], "name": c.label("Map", "MapName_lang", row["ContinentID"])}
    if "ParentAreaID" in row and row["ParentAreaID"]:
        out["ParentAreaID"] = {"id": row["ParentAreaID"],
                               "name": c.label("AreaTable", "AreaName_lang", row["ParentAreaID"])}
    out.update(_pick(row, "ExplorationLevel"))
    if "FactionGroupMask" in row:
        out["FactionGroupMask"] = c.dec("AreaTable", "FactionGroupMask", row)
    return out


def _faction(c: Ctx, row: dict) -> dict:
    out = {"description": c.text(row.get("Description_lang") or None)}
    out.update(_pick(row, "ReputationIndex", "Expansion"))
    if row.get("ParentFactionID"):
        out["ParentFactionID"] = {"id": row["ParentFactionID"],
                                  "name": c.label("Faction", "Name_lang", row["ParentFactionID"])}
    return out


SPECS = {
    "spell": Kind("SpellName", "Name_lang", _spell, ("plain_SpellName",)),
    "item": Kind("Item", None, _item, ("plain_ItemSparse", "plain_ItemSearchName")),
    "npc": Kind("Creature", "Name_lang", _npc, ("plain_Creature",)),
    "quest": Kind("QuestV2", None, _quest, ("plain_QuestV2",)),
    "map": Kind("Map", "MapName_lang", _map, ("plain_Map",)),
    "area": Kind("AreaTable", "AreaName_lang", _area, ("plain_AreaTable",)),
    "faction": Kind("Faction", "Name_lang", _faction, ("plain_Faction",)),
}


def normalize_kind(kind: str) -> str:
    k = (kind or "").strip().lower()
    k = ALIASES.get(k, k)
    if k not in SPECS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    return k


def _item_name(c: Ctx, iid) -> str | None:
    return (c.label("ItemSparse", "Display_lang", iid) or c.label("ItemSearchName", "Display_lang", iid))


def _status(c: Ctx, spec: Kind, ident) -> dict:
    """shipped: a row in the plain_ (as shipped) table; hotfix_only: live but
    not shipped. For items the name-bearing tables decide (ItemSparse,
    ItemSearchName)."""
    def has(t):
        return bool(c.cols(t)) and c.row(t, "ID = ?", (ident,)) is not None
    shipped = any(has(t) for t in spec.plain_tables)
    live = any(has(t.removeprefix("plain_")) for t in spec.plain_tables)
    return {"shipped": shipped, "hotfix_only": live and not shipped}


def _candidates(c: Ctx, kind: str, spec: Kind, query: str, limit: int) -> tuple[list, int]:
    """IDs for a name: exact (case-insensitive) matches, else substring matches."""
    if kind == "item":
        sqls = [("ItemSparse", "Display_lang"), ("ItemSearchName", "Display_lang")]
    elif spec.name_col:
        sqls = [(spec.table, spec.name_col)]
    else:
        return [], 0
    for op, arg in (("= ? COLLATE NOCASE", query), ("LIKE ?", f"%{query}%")):
        ids: list = []
        for t, col in sqls:
            if not c.cols(t):
                continue
            for (i,) in c.conn.execute(f'SELECT ID FROM "{t}" WHERE "{col}" {op} '
                                       f'ORDER BY length("{col}"), ID', (arg,)):
                if i not in ids:
                    ids.append(i)
        if ids:
            return ids[:limit], len(ids)
    return [], 0


def resolve(conn, meta, kind: str, query, *, full: bool = False) -> dict:
    kind = normalize_kind(kind)
    spec = SPECS[kind]
    c = Ctx(conn, meta, full)
    if not c.cols(spec.table):
        return {"kind": kind, "matches": [], "count": 0,
                "error": f"no {spec.table} table in this build (a 204-empty DB2 has no table)"}
    q = str(query).strip()
    limit = FULL_MATCHES if full else DEFAULT_MATCHES
    by = "id" if q.lstrip("-").isdigit() else "name"
    if by == "id":
        ids, total = ([int(q)] if c.row(spec.table, "ID = ?", (int(q),)) else []), None
    else:
        if kind == "quest":
            return {"kind": kind, "by": by, "matches": [], "count": 0,
                    "error": "quests have no name in the client data; resolve a quest by ID"}
        ids, total = _candidates(c, kind, spec, q, limit)
    matches = []
    for i in ids:
        row = c.row(spec.table, "ID = ?", (i,))
        if row is None:          # item named in ItemSparse with no Item row
            row = {"ID": i}
        name = _item_name(c, i) if kind == "item" else (row.get(spec.name_col) if spec.name_col else None)
        matches.append({"id": i, "name": name, **_status(c, spec, i), "fields": spec.fields(c, row)})
    out = {"kind": kind, "by": by, "query": q, "count": total if total is not None else len(matches),
           "matches": matches}
    if not matches:
        out["error"] = (f"no {kind} {q} in this build" if by == "id"
                        else f"no {kind} named like {q!r} in this build")
    return out
