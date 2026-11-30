"""data_history: one record's changes across the retained Forever builds.

Each retained build is read on its own (there is no cross-build database):
its wow.db when it has one, else its CSVs (older builds keep only their CSVs).
Builds captured in builds.json but never extracted, or pruned,
are listed as NOT RETAINED; beta builds are not part of the history.

Rows are keyed on their table's ID column. `variant` live reads the
unprefixed tables (db2_hotfixed/), plain reads plain_ (db2/).
"""
from __future__ import annotations

import csv
import sys
from dataclasses import dataclass

from scryer.core import datamine as dm_mod
from scryer.modules.data import db as db_mod
from scryer.modules.data.meta import header_to_db

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

# kind -> [(table, column holding the kind's ID)]
SPECS = {
    "spell": [("SpellName", "ID"), ("Spell", "ID"), ("SpellMisc", "SpellID"), ("SpellLevels", "SpellID"),
              ("SpellEffect", "SpellID"), ("SpellPower", "SpellID"), ("SpellCooldowns", "SpellID"),
              ("SpellCategories", "SpellID"), ("SpellAuraOptions", "SpellID")],
    "item": [("Item", "ID"), ("ItemSparse", "ID"), ("ItemSearchName", "ID")],
    "npc": [("Creature", "ID")],
    "quest": [("QuestV2", "ID")],
    "map": [("Map", "ID")],
    "area": [("AreaTable", "ID")],
    "faction": [("Faction", "ID")],
}
MAX_CHANGES = 60


@dataclass
class Read:
    status: str                    # read | no table | no wow.db or CSV
    rows: dict                     # (table, row ID) -> {column: value}
    source: str


def _norm(v):
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v)
    try:
        return float(s)
    except ValueError:
        return s


def _key(v):
    """Row IDs: ints from wow.db, strings from CSV."""
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return v


def _same(a, b) -> bool:
    return _norm(a) == _norm(b)


def _from_db(b: dm_mod.BuildDir, specs, ident, variant) -> Read:
    rows, missing = {}, []
    with db_mod.connect(b.path / "wow.db") as conn:
        for table, col in specs:
            t = ("plain_" + table) if variant == "plain" else table
            cols = [c for c, _ in db_mod.columns(conn, t)]
            if not cols:
                missing.append(table)
                continue
            if col not in cols:
                continue
            cur = conn.execute(f'SELECT * FROM "{t}" WHERE "{col}" = ?', (ident,))
            names = [d[0] for d in cur.description]
            for r in cur.fetchall():
                rec = dict(zip(names, r))
                rows[(table, _key(rec.get("ID")))] = rec
    status = "read" if len(missing) < len(specs) else "no table"
    return Read(status, rows, "wow.db")


def _from_csv(b: dm_mod.BuildDir, specs, ident, variant) -> Read:
    folder = b.path / ("db2" if variant == "plain" else "db2_hotfixed")
    rows, missing = {}, 0
    for table, col in specs:
        p = folder / f"{table}.csv"
        if not p.is_file():
            missing += 1
            continue
        with open(p, encoding="utf-8", newline="") as fh:
            rd = csv.reader(fh)
            header = [header_to_db(h.strip()) for h in next(rd, [])]
            if col not in header:
                continue
            k, idk = header.index(col), header.index("ID") if "ID" in header else None
            for r in rd:
                if k < len(r) and _same(r[k], ident):
                    rec = dict(zip(header, r))
                    rows[(table, _key(rec.get("ID")) if idk is not None else None)] = rec
    status = "read" if missing < len(specs) else "no table"
    return Read(status, rows, "CSV")


def history(src, kind: str | None, ident, *, table: str | None = None, column: str = "ID",
            variant: str = "live", full: bool = False) -> dict:
    if table:
        column = column or "ID"
        for what, name in (("table", table), ("column", column)):
            if not db_mod.valid_name(name):
                raise ValueError(f"{what} must be a name of letters, digits and _, not {name!r}")
        specs = [(table, column)]
    else:
        from scryer.modules.data.resolve import normalize_kind
        kind = normalize_kind(kind)
        specs = SPECS[kind]
    if variant not in ("live", "plain"):
        raise ValueError("variant must be live or plain")
    try:
        ident = int(str(ident).strip())
    except ValueError as exc:
        raise ValueError("id must be an integer") from exc

    timeline = []
    builds = dm_mod.forever_builds(src.dm)
    gone = dm_mod.not_retained(src.dm)
    for b in builds:
        if b.wow_db:
            rd = _from_db(b, specs, ident, variant)
        elif b.csv:
            rd = _from_csv(b, specs, ident, variant)
        else:
            rd = Read("no wow.db or CSV", {}, "-")
        timeline.append((b.version, rd))

    changes, prev, prev_v, first_seen = [], None, None, {}
    for version, rd in timeline:
        if rd.status != "read":
            continue
        if prev is None:
            for key in rd.rows:
                first_seen[key] = version
        else:
            for key in sorted(set(prev) | set(rd.rows), key=lambda k: (k[0], str(k[1]))):
                a, b2 = prev.get(key), rd.rows.get(key)
                if a is None:
                    first_seen.setdefault(key, version)
                    changes.append({"build": version, "from": prev_v, "table": key[0], "row": key[1],
                                    "change": "added"})
                elif b2 is None:
                    changes.append({"build": version, "from": prev_v, "table": key[0], "row": key[1],
                                    "change": "removed"})
                else:
                    diff = {c: [a.get(c), b2.get(c)] for c in sorted(set(a) | set(b2))
                            if not _same(a.get(c), b2.get(c))}
                    if diff:
                        changes.append({"build": version, "from": prev_v, "table": key[0],
                                        "row": key[1], "change": "changed", "fields": diff})
        prev, prev_v = rd.rows, version

    newest = next((rd for _, rd in reversed(timeline) if rd.status == "read"), None)
    cap = None if full else MAX_CHANGES
    out = {
        "kind": kind, "table": table, "id": ident, "variant": variant,
        "builds": [{"build": v, "status": rd.status, "source": rd.source,
                    "rows": len(rd.rows) if rd.status == "read" else None} for v, rd in timeline],
        "not_retained": gone,
        "first_seen": [{"table": k[0], "row": k[1], "build": v} for k, v in sorted(
            first_seen.items(), key=lambda kv: (kv[0][0], str(kv[0][1])))],
        "changes": changes if cap is None else changes[:cap],
        "change_count": len(changes),
        "present_in_newest": bool(newest and newest.rows),
    }
    out["_truncated"] = cap is not None and len(changes) > cap
    if timeline and timeline[0][1].status == "read" and out["first_seen"]:
        oldest = timeline[0][0]
        out["note_oldest"] = (f"rows present in {oldest}, the oldest retained build, may predate it: "
                              "older builds are not retained or are beta builds")
    return out
