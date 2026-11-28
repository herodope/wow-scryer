"""Compare the WoWDBDefs fallback with WTL for one build.

    scryer data check-meta [--build B] [--tables A,B] [--all] [--wtl-cache DIR]

Live mode (WTL running) compares, per table, /dbc/header/<t>?build= (columns,
foreign keys, comments, unverified columns, inbound relations) and
/dbc/meta/getMappings?tableName=<t>&build= (every mapping and its entries),
and once /dbc/relations, against dbdefs.py reading the WoWDBDefs clone.

Cache mode (--wtl-cache, an out/<build>/.enrich-cache folder of WTL header
answers) compares headers only: that cache has no inbound relations
and no per-table mappings, and it may predate the clone's current commit.
"""
from __future__ import annotations

import json
from pathlib import Path

from scryer.modules.data import dbdefs as dbdefs_mod
from scryer.modules.data.meta import dbdefs_for
from scryer.modules.data.wtl import Wtl

SAMPLE = ("Achievement", "AreaTable", "Map", "Light", "LightParams", "LightData", "Item", "ItemSparse",
          "ItemSearchName", "Spell", "SpellEffect", "SpellMisc", "SkillLineAbility", "Creature",
          "Faction", "Weather", "ChrClasses", "ChrRaces")
SHOW = 8


def _diff_map(a: dict, b: dict) -> list[str]:
    out = []
    for k in sorted(set(a) | set(b)):
        if a.get(k) != b.get(k):
            out.append(f"{k}: WTL={a.get(k)!r} WoWDBDefs={b.get(k)!r}")
    return out


def compare_header(w: dict, d: dict, relations: bool) -> list[str]:
    out = []
    if w.get("headers") != d.get("headers"):
        wa, da = w.get("headers") or [], d.get("headers") or []
        out.append(f"headers differ: only WTL {sorted(set(wa) - set(da))[:SHOW]}, only WoWDBDefs "
                   f"{sorted(set(da) - set(wa))[:SHOW]}" + ("" if set(wa) != set(da) else " (order only)"))
    out += [f"fk {x}" for x in _diff_map(w.get("fks") or {}, d.get("fks") or {})]
    out += [f"comment {x}" for x in _diff_map(w.get("comments") or {}, d.get("comments") or {})]
    wu, du = set(w.get("unverifieds") or []), set(d.get("unverifieds") or [])
    if wu != du:
        out.append(f"unverifieds: only WTL {sorted(wu - du)[:SHOW]}, only WoWDBDefs {sorted(du - wu)[:SHOW]}")
    if relations:
        wr = {k: sorted(v) for k, v in (w.get("relationsToColumns") or {}).items()}
        dr = {k: sorted(v) for k, v in (d.get("relationsToColumns") or {}).items()}
        out += [f"inbound {x}" for x in _diff_map(wr, dr)]
    return out


def _mapkey(m: dict) -> tuple:
    return (m.get("meta"), (m.get("tableName") or "").lower(), (m.get("columnName") or "").lower(),
            m.get("arrIndex"),
            (m.get("conditionalTable") or "").lower(), (m.get("conditionalColumn") or "").lower(),
            str(m.get("conditionalValue") or ""))


def _entries(m: dict):
    e = m.get("entries")
    return None if e is None else sorted((x.get("value"), x.get("name"), x.get("comment")) for x in e)


def compare_mappings(w: list, d: list) -> tuple[list[str], int]:
    wm, dm = {}, {}
    for m in w:
        wm.setdefault(_mapkey(m), []).append(_entries(m))
    for m in d:
        dm.setdefault(_mapkey(m), []).append(_entries(m))
    out = []
    for k in sorted(set(wm) | set(dm), key=str):
        if wm.get(k) != dm.get(k):
            a, b = wm.get(k), dm.get(k)
            out.append(f"mapping {k}: WTL {'absent' if a is None else [len(x or []) for x in a]} "
                       f"entries, WoWDBDefs {'absent' if b is None else [len(x or []) for x in b]}")
    return out, len(wm)


def compare_relations(w: dict, d: dict) -> list[str]:
    out = []
    for k in sorted(set(w) | set(d)):
        a, b = sorted(w.get(k) or []), sorted(d.get(k) or [])
        if a != b:
            out.append(f"{k}: only WTL {sorted(set(a) - set(b))[:SHOW]}, only WoWDBDefs "
                       f"{sorted(set(b) - set(a))[:SHOW]}" + (" (duplicates)" if set(a) == set(b) else ""))
    return out


def run(wtl_url: str, defs_root: Path, build: str, tables: list[str], manifest: dict,
        cache_dir: Path | None = None) -> dict:
    defs = dbdefs_for(defs_root)
    bt = dbdefs_mod.parse_build(build)
    mtables = manifest.get("tables") or {}
    wtl = Wtl(wtl_url)
    loaded, reason = (None, "cache mode") if cache_dir else wtl.probe(force=True)
    res = {"build": build, "mode": "cache" if cache_dir else "live", "wtl_build": loaded,
           "wtl_reason": reason, "defs_root": str(defs_root), "tables": {}, "relations": None}
    if not cache_dir and loaded is None:
        res["error"] = f"WTL {reason}. Start it (WoW and Battle.net closed), or pass --wtl-cache."
        return res
    if not cache_dir and loaded != build:
        res["note"] = (f"WTL has {loaded} loaded, not {build}: /dbc/header answers for another "
                       "build are compared as WTL returns them")
    for t in tables:
        info = mtables.get(t) or {}
        empty = ((info.get("rows") or {}).get("plain") or 0) == 0
        d = defs.header(t, bt, info.get("layouthash"), empty=empty)
        entry = {"empty": empty}
        if cache_dir:
            p = Path(cache_dir) / f"header-{t.lower()}.json"
            try:
                blob = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                entry["status"] = "not in cache"
                res["tables"][t] = entry
                continue
            w = blob.get("data") or {}
            if w.get("source") != "wtl":
                entry["status"] = "cache entry is not a WTL answer"
                res["tables"][t] = entry
                continue
            diffs = compare_header(w, d, relations=False)
        else:
            w = wtl.header(t, build) or {}
            if w.get("error") and d.get("error"):
                entry["status"] = "no definition (both)"
                res["tables"][t] = entry
                continue
            diffs = compare_header(w, d, relations=True)
            mdiff, nmaps = compare_mappings(wtl.mappings(t, build) or [],
                                            defs.get_mappings(t, bt))
            diffs += mdiff
            entry["mappings"] = nmaps
        entry["fks"] = len(d.get("fks") or {})
        entry["unverifieds"] = len(d.get("unverifieds") or [])
        entry["status"] = "match" if not diffs else "DIFFER"
        if diffs:
            entry["diffs"] = diffs[:20]
        res["tables"][t] = entry
    if not cache_dir:
        w_rel = wtl.relations() or {}
        rdiff = compare_relations(w_rel, defs.relations())
        res["relations"] = {"wtl_keys": len(w_rel), "wowdbdefs_keys": len(defs.relations()),
                            "status": "match" if not rdiff else "DIFFER", "diffs": rdiff[:20]}
    return res


def render(res: dict) -> str:
    lines = [f"check-meta {res['build']} ({res['mode']}): WTL {res.get('wtl_build') or '-'} "
             f"({res.get('wtl_reason')}); WoWDBDefs {res.get('defs_root')}"]
    if res.get("error"):
        return "\n".join(lines + [res["error"]])
    if res.get("note"):
        lines.append(res["note"])
    for t, e in res["tables"].items():
        extra = "" if "fks" not in e else f"  fks={e['fks']} unverified={e['unverifieds']}" + (
            f" mappings={e['mappings']}" if "mappings" in e else "") + (" (empty table)" if e["empty"] else "")
        lines.append(f"  {e['status']:<12} {t}{extra}")
        for d in e.get("diffs", []):
            lines.append(f"      {d}")
    if res.get("relations"):
        r = res["relations"]
        lines.append(f"  {r['status']:<12} /dbc/relations: {r['wtl_keys']} keys (WTL), "
                     f"{r['wowdbdefs_keys']} (WoWDBDefs)")
        for d in r["diffs"]:
            lines.append(f"      {d}")
    n = sum(e["status"] == "match" for e in res["tables"].values())
    lines.append(f"{n}/{len(res['tables'])} tables match")
    return "\n".join(lines)
