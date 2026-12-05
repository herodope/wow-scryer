"""Item names, quality and vendor price for the market tools, from the newest
extracted build's wow.db (the data module's builds). Without an extracted
build the market tools still answer by item ID, without names.
"""
from __future__ import annotations

from pathlib import Path

from scryer.modules.data import builds as builds_mod
from scryer.modules.data import db as db_mod

CHUNK = 500
NAME_MATCHES = 10


class ItemDb:
    """Lookups in one wow.db; `path` None means no build is extracted."""

    def __init__(self, path: Path | None, build: str | None = None, error: str | None = None):
        self.path, self.build, self.error = path, build, error

    @property
    def ok(self) -> bool:
        return self.path is not None

    def _tables(self, conn) -> set[str]:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def info(self, ids) -> dict[int, dict]:
        """{id: {name, quality, sell_price}} for the IDs found."""
        ids = sorted({int(i) for i in ids})
        if not self.ok or not ids:
            return {}
        out: dict[int, dict] = {}
        with db_mod.connect(self.path) as conn:
            t = self._tables(conn)
            cols = {r[1] for r in conn.execute('PRAGMA table_info("ItemSparse")')} if "ItemSparse" in t else set()
            sel = ["ID", "Display_lang"] + [c for c in ("OverallQualityID", "SellPrice") if c in cols]
            for i in range(0, len(ids), CHUNK):
                part = ids[i:i + CHUNK]
                marks = ",".join("?" * len(part))
                if cols:
                    for r in conn.execute(f'SELECT {", ".join(chr(34) + c + chr(34) for c in sel)} '
                                          f'FROM ItemSparse WHERE ID IN ({marks})', part):
                        d = dict(zip(sel, r))
                        out[d["ID"]] = {"name": d["Display_lang"], "quality": d.get("OverallQualityID"),
                                        "sell_price": d.get("SellPrice")}
                if "ItemSearchName" in t:
                    rest = [x for x in part if x not in out]
                    if rest:
                        scols = {r[1] for r in conn.execute('PRAGMA table_info("ItemSearchName")')}
                        q = "OverallQualityID" if "OverallQualityID" in scols else "NULL"
                        m2 = ",".join("?" * len(rest))
                        for iid, name, qual in conn.execute(
                                f'SELECT ID, Display_lang, {q} FROM ItemSearchName '
                                f'WHERE ID IN ({m2})', rest):
                            out[iid] = {"name": name, "quality": qual, "sell_price": None}
        return out

    def find(self, query: str) -> list[dict]:
        """Items named exactly like `query` (case ignored), else containing it."""
        if not self.ok:
            return []
        with db_mod.connect(self.path) as conn:
            t = self._tables(conn)
            for op, arg in (("= ? COLLATE NOCASE", query), ("LIKE ?", f"%{query}%")):
                ids: list[int] = []
                for table in ("ItemSparse", "ItemSearchName"):
                    if table not in t:
                        continue
                    for (iid,) in conn.execute(f'SELECT ID FROM "{table}" WHERE Display_lang {op} '
                                               f'ORDER BY length(Display_lang), ID', (arg,)):
                        if iid not in ids:
                            ids.append(iid)
                if ids:
                    info = self.info(ids[:NAME_MATCHES])
                    return [{"id": i, **info.get(i, {})} for i in ids[:NAME_MATCHES]] + (
                        [{"more": len(ids) - NAME_MATCHES}] if len(ids) > NAME_MATCHES else [])
        return []


def for_config(cfg) -> ItemDb:
    try:
        src = builds_mod.source(cfg)
        b = builds_mod.pick(src)
    except builds_mod.BuildError as exc:
        return ItemDb(None, error=str(exc))
    return ItemDb(builds_mod.db_path(b), b.version)
