"""Client names next to the names in a report or a combat log.

A report or log names every spell, NPC and boss it holds. The extracted client data
confirms a name or lacks it (most NPCs, some spells and bosses). It never
replaces one: Warcraft Logs uses IDs of its own for some rows, and spell 1 in
the client data is not what a report calls 1.
"""
from __future__ import annotations

import re

from scryer.modules.data import builds as builds_mod
from scryer.modules.data import db as db_mod

RANK = re.compile(r" \(Rank \d+\)$")     # a report's spell names carry the rank
TABLES = {"spell": ("SpellName", "Name_lang"), "npc": ("Creature", "Name_lang"),
          "encounter": ("DungeonEncounter", "Name_lang"), "item": ("ItemSparse", "Display_lang"),
          "enchant": ("SpellItemEnchantment", "Name_lang"),
          # Not names: the class of a spec ID, the talent of a chosen trait entry.
          "class_of_spec": ("ChrSpecialization", "ClassID"), "talent": ("TraitNodeEntry", "TraitDefinitionID")}


def base(name: str | None) -> str:
    return RANK.sub("", name or "")


class Names:
    """Use as a context manager: wow.db is open only inside the block. Without
    an extracted build every lookup is empty and `build` is None. `origin` says
    whose names are checked: a report's or a log's."""

    def __init__(self, cfg, origin: str = "report"):
        self.origin = origin
        self.build, self.error, self._path = None, None, None
        self._db = self._con = None
        try:
            b = builds_mod.pick(builds_mod.source(cfg))
            self.build, self._path = b.version, builds_mod.db_path(b)
        except builds_mod.BuildError as exc:
            self.error = str(exc)

    def __enter__(self) -> "Names":
        if self._path:
            self._db = db_mod.connect(self._path)
            self._con = self._db.__enter__()
            self._have = set(db_mod.tables(self._con))
        return self

    def __exit__(self, *exc) -> None:
        if self._db:
            self._db.__exit__(*exc)
        self._db = self._con = None

    def client(self, kind: str, ident) -> str | int | None:
        table, column = TABLES[kind]
        if self._con is None or table not in self._have or not isinstance(ident, (int, float)):
            return None
        r = self._con.execute(f'SELECT {column} FROM "{table}" WHERE ID=?', (int(ident),)).fetchone()
        return r[0] if r and r[0] else None

    def triggered(self, spell: int) -> set[int]:
        """The spells that a spell's effects trigger."""
        if self._con is None or "SpellEffect" not in self._have:
            return set()
        return {r[0] for r in self._con.execute(
            "SELECT EffectTriggerSpell FROM SpellEffect WHERE SpellID=? AND EffectTriggerSpell>0", (int(spell),))}

    def used(self, item: int) -> set[int]:
        """The spells that using an item casts, which is how a log names its use."""
        if self._con is None or not {"ItemEffect", "ItemXItemEffect"} <= set(self._have):
            return set()
        return {r[0] for r in self._con.execute(
            "SELECT e.SpellID FROM ItemXItemEffect x JOIN ItemEffect e ON e.ID=x.ItemEffectID "
            "WHERE x.ItemID=? AND e.TriggerType=0 AND e.SpellID>0", (int(item),))}

    def label(self, kind: str, ident, name: str | None) -> dict:
        """{} when the client has the same name, else what differs: name_from
        the origin (the client lacks it) or the client's other name."""
        if self._con is None or kind == "spell" and ident is not None and ident <= 1:
            return {}                       # the site's own IDs: 1 and below are melee swings
        mine = self.client(kind, ident)
        if mine is None:
            return {"name_from": self.origin}
        return {} if mine in (name, base(name)) else {"client_name": mine}

    def note(self) -> str:
        if self.build is None:
            return f"names are the {self.origin}'s own; no client data to check them ({self.error})"
        return (f"names are the {self.origin}'s own. Spell and boss names agree with client build {self.build} "
                f"unless marked name_from='{self.origin}' (the client data lacks it) or client_name (it says "
                "otherwise); NPC names are marked only when the client's differs, as it lacks most")
