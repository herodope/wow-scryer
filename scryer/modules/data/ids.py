"""Check literal spell and item IDs an addon passes to the API.

scan_addon (api module) finds calls such as GetSpellInfo(12345) or
C_Item.GetItemInfo(19019) whose first argument is a number literal and hands
them here. Each ID is looked up in the default build's live tables
(SpellName for spells; Item, ItemSparse or ItemSearchName for items).

Findings are leads, severity ID: an ID with no row is measured, what the API
returns for it is not (server-side spells exist). A spell
tagged sod_rune or sod_book_candidate is flagged as possibly cut content.
"""
from __future__ import annotations

from scryer.modules.data import builds as builds_mod
from scryer.modules.data import db as db_mod


def validate(cfg, candidates: list[tuple]) -> tuple[list[tuple], str | None, str]:
    """candidates: (kind, id, file, line, call). Returns (findings, build, note).

    findings: ("ID", file, line, call, message). Raises BuildError when no
    build can be read."""
    src = builds_mod.source(cfg)
    b = builds_mod.pick(src)
    spells = sorted({c[1] for c in candidates if c[0] == "spell"})
    items = sorted({c[1] for c in candidates if c[0] == "item"})
    have_spell, have_item, sod = set(), set(), {}
    with db_mod.connect(builds_mod.db_path(b)) as conn:
        tables = set(db_mod.tables(conn))

        def present(table, ids):
            found = set()
            if table not in tables:
                return found
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                q = f'SELECT ID FROM "{table}" WHERE ID IN ({",".join("?" * len(chunk))})'
                found |= {r[0] for r in conn.execute(q, chunk)}
            return found

        have_spell = present("SpellName", spells)
        for t in ("Item", "ItemSparse", "ItemSearchName"):
            have_item |= present(t, items)
        if "sod_tags" in tables and spells:
            q = f'SELECT spell_id, tier, live_in_forever FROM sod_tags WHERE spell_id IN ({",".join("?" * len(spells))})'
            sod = {r[0]: (r[1], r[2]) for r in conn.execute(q, spells)}
    out = []
    for kind, ident, f, ln, call in candidates:
        if kind == "spell":
            if ident not in have_spell:
                out.append(("ID", f, ln, call, f"spell {ident} has no SpellName row in {b.version}: "
                                               "the client has no name for it (server-side spells exist; verify in game)"))
            elif ident in sod and sod[ident][0] in ("sod_rune", "sod_book_candidate") and not sod[ident][1]:
                out.append(("ID", f, ln, call, f"spell {ident} is tagged {sod[ident][0]} (Season of "
                                               "Discovery content, possibly cut): data_resolve it"))
        elif kind == "item" and ident not in have_item:
            out.append(("ID", f, ln, call, f"item {ident} has no Item, ItemSparse or ItemSearchName "
                                           f"row in {b.version}"))
    note = f"{len(spells)} spell and {len(items)} item ID literal(s) checked against {b.version} wow.db"
    return out, b.version, note
