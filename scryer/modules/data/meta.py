"""Column metadata for one build: foreign keys, unverified columns, comments,
inbound relations and enum/flag/colour mappings.

Source order: WTL when it is reachable, else the WoWDBDefs clone in
`<data_root>/vendor/WoWDBDefs` (sync_refs), parsed the way WTL parses it (dbdefs.py). Every
answer names its source. Per-build column lists (/dbc/header) come from WTL
only when WTL has that build loaded. WTL answers /dbc/header for a build it
has not loaded, but whether the answer reflects that build's layout is NOT
MEASURED, so other builds use WoWDBDefs.
/dbc/relations and /dbc/meta/getMappings do not depend on the loaded build
(source-read: RelationController.cs, MetaController.cs).

Decoding rules: a column whose enum is
gated on another column is never decoded without that column's value (it
comes back with `needs_context`), colour byte order is not asserted, and flag
bits with no name are reported as `unknown_bits`.
"""
from __future__ import annotations

import re
from pathlib import Path

from scryer.core import datamine as dm_mod
from scryer.modules.data import dbdefs as dbdefs_mod
from scryer.modules.data.wtl import Wtl

WTL, DBDEFS = "WTL", "WoWDBDefs"
RE_ARRAY = re.compile(r"^(.*)\[(\d+)\]$")

_dbdefs_cache: dict[str, dbdefs_mod.DBDefs] = {}


def dbdefs_for(root: Path) -> dbdefs_mod.DBDefs:
    key = str(Path(root).resolve())
    if key not in _dbdefs_cache:
        _dbdefs_cache[key] = dbdefs_mod.DBDefs(root)
    return _dbdefs_cache[key]


def header_to_db(name: str) -> str:
    """WTL/CSV header name -> wow.db column: Name[3] -> Name_3."""
    m = RE_ARRAY.match(name)
    return f"{m.group(1)}_{m.group(2)}" if m else name


def split_header(name: str) -> tuple[str, int | None]:
    m = RE_ARRAY.match(name)
    return (m.group(1), int(m.group(2))) if m else (name, None)


class Meta:
    def __init__(self, wtl_url: str, defs_root: Path | None, build: str, *, prefer: str = "auto",
                 layouts: dict[str, str] | None = None):
        self.build = build
        self.build_t = dbdefs_mod.parse_build(build)
        self.wtl = Wtl(wtl_url)
        self.defs = dbdefs_for(defs_root) if defs_root else None
        self.layouts = layouts or {}          # table -> layout hash, from manifest.json
        self.prefer = prefer
        self._maps: dict[str, tuple[list, str]] = {}
        loaded, reason = (None, "not asked") if prefer == "wowdbdefs" else self.wtl.probe()
        self.wtl_build, self.wtl_reason = loaded, reason

    @classmethod
    def for_build(cls, cfg, src, bdir, prefer: str = "auto") -> "Meta":
        from scryer.modules.data import builds
        man = builds.manifest(bdir)
        layouts = {k: v.get("layouthash") for k, v in (man.get("tables") or {}).items()
                   if isinstance(v, dict) and v.get("layouthash")}
        return cls(cfg.wtl_url, dm_mod.wowdbdefs_dir(src.dm), bdir.version, prefer=prefer, layouts=layouts)

    # --- which source answers ------------------------------------------------

    @property
    def wtl_up(self) -> bool:
        return self.prefer != "wowdbdefs" and self.wtl_build is not None

    @property
    def defs_ok(self) -> bool:
        return self.defs is not None and self.defs.available

    def unavailable(self) -> str | None:
        if self.wtl_up or self.defs_ok:
            return None
        return (f"column metadata unavailable: WTL {self.wtl_reason}, and no WoWDBDefs clone at "
                f"{self.defs.root if self.defs else 'an unknown path'}")

    def notes(self) -> list[str]:
        if self.wtl_up and self.wtl_build != self.build:
            return [f"WTL has {self.wtl_build} loaded, not {self.build}: column lists come from "
                    "WoWDBDefs; relations and enum mappings from WTL"]
        if not self.wtl_up and self.prefer != "wowdbdefs":
            return [f"WTL {self.wtl_reason}: enum names, relations and unverified-column flags "
                    "come from WoWDBDefs (same definitions WTL reads); row values are from wow.db"]
        return []

    # --- header (columns, fks, unverified, comments, inbound) ------------------

    def header(self, table: str, empty: bool = False) -> dict:
        """/dbc/header shape plus `source`. Keys are header names (Name[i])."""
        if self.wtl_up and self.wtl_build == self.build:
            h = self.wtl.header(table, self.build)
            if isinstance(h, dict) and not h.get("error"):
                h["source"] = WTL
                return h
        if self.defs_ok:
            h = self.defs.header(table, self.build_t, self.layouts.get(table), empty=empty)
            h["source"] = DBDEFS
            return h
        return {"headers": [], "fks": {}, "comments": {}, "unverifieds": [], "relationsToColumns": {},
                "error": self.unavailable() or "no metadata", "source": None}

    def relations_to(self, target: str) -> tuple[list[str], str | None]:
        if self.wtl_up:
            r = self.wtl.relations_to(target)
            if isinstance(r, list):
                return r, WTL
        if self.defs_ok:
            return self.defs.relations_to(target), DBDEFS
        return [], None

    # --- enum / flag / colour mappings ------------------------------------------

    def mappings(self, table: str) -> tuple[list[dict], str | None]:
        key = table.lower()
        if key in self._maps:
            return self._maps[key]
        res: tuple[list, str | None] = ([], None)
        if self.wtl_up:
            m = self.wtl.mappings(table, self.build)
            if isinstance(m, list):
                res = (m, WTL)
        if res[1] is None and self.defs_ok:
            res = (self.defs.get_mappings(table, self.build_t), DBDEFS)
        self._maps[key] = res
        return res

    def column_mappings(self, table: str, column: str) -> list[dict]:
        """Every mapping for one column (header name), conditional ones included."""
        base, arr = split_header(column)
        out = []
        for m in self.mappings(table)[0]:
            if (m.get("columnName") or "").lower() != base.lower():
                continue
            if m.get("arrIndex") not in (None, arr):
                continue
            out.append(m)
        return out

    def decode(self, table: str, column: str, value, context: dict | None = None) -> dict | None:
        """Decode one cell. `column` is a header name; `context` maps the row's
        other header names to raw values, for gated enums."""
        maps = self.column_mappings(table, column)
        if not maps:
            return None
        try:
            n = int(str(value).strip())
        except (TypeError, ValueError):
            return None
        uncond = [m for m in maps if not m.get("conditionalTable")]
        uncond.sort(key=lambda m: m.get("arrIndex") is None)   # indexed before bare
        cond = [m for m in maps if m.get("conditionalTable")]
        picked = uncond[0] if uncond else None
        if cond:
            gate = f"{cond[0].get('conditionalTable')}::{cond[0].get('conditionalColumn')}"
            hit = None
            if context:
                low = {str(k).lower(): str(v).strip() for k, v in context.items()}
                for m in cond:
                    col = (m.get("conditionalColumn") or "").lower()
                    if col and low.get(col) == str(m.get("conditionalValue") or "").strip():
                        hit = m
                        break
            if hit is not None:
                picked = hit
            elif picked is None:
                return {"kind": "enum", "raw": n, "name": None, "unresolved": True, "needs_context": gate}
        meta, entries = picked.get("meta"), picked.get("entries") or []
        if meta == 2:
            b = [(n >> s) & 0xFF for s in (0, 8, 16, 24)]
            return {"kind": "color", "raw": n, "bytes": b,
                    "hex_rgb": "#%02X%02X%02X" % (b[2], b[1], b[0]),
                    "hex_bgr": "#%02X%02X%02X" % (b[0], b[1], b[2]), "byte_order": "unasserted"}
        if meta == 0:
            names, matched = [], 0
            for e in entries:
                v = e.get("value")
                if isinstance(v, int) and v and (n & v) == v:
                    names.append(e.get("name") or f"bit_{v:#x}")
                    matched |= v
            left = n & ~matched
            return {"kind": "flags", "raw": n, "names": names, "unknown_bits": left or None,
                    "unresolved": bool(left) or (n != 0 and not names)}
        if meta == 1:
            for e in entries:
                if e.get("value") == n:
                    return {"kind": "enum", "raw": n, "name": e.get("name"), "unresolved": False}
            return {"kind": "enum", "raw": n, "name": None, "unresolved": True}
        return None
