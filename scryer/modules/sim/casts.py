"""What each ability did in a sim, and the casts of one simmed fight in order.

bisrun gives both on request (harness.run jobs with "actions" and "castLog").
The sim names an action by spell, item or its own number; names come from the
sim's database, then from the extracted client data. The sim's log is text:
read_log reads the lines of the player's casts that an entry of the rotation
made, which leaves out white hits, procs and pets.
"""

import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field

from .report import table
from .simdb import db

# proto.OtherAction: what the sim does that is no spell or item.
WHITE_HITS, AUTO_SHOTS = 3, 4
OTHER = {WHITE_HITS: "White hits", AUTO_SHOTS: "Auto shots", 10: "Mana gained", 11: "Rage gained", 20: "Moving",
         23: "Item swap", 24: "Resource potion", 25: "Defensive potion", 26: "Offensive potion"}
RESOURCES = ("rage", "energy", "focus", "mana")
ROWS = 20           # of the ability table
UNTOLD = 0.15       # casts a fight: under it bisrun's 20 logged fights can miss what the rotation casts
OLD_BUILD = "the built sim is older than this Scryer; run scryer sim build"

_config = None      # the loaded scryer.toml, whose client data names the spells the sim's database lacks


def use_config(cfg):
    global _config
    _config = cfg


@contextmanager
def client_spells():
    """A lookup {spell ID: name} in the newest extracted client data; one that
    knows nothing when there is none."""
    from scryer.modules.data import builds as builds_mod
    from scryer.modules.data import db as db_mod
    try:
        path = builds_mod.db_path(builds_mod.pick(builds_mod.source(_config)))
    except builds_mod.BuildError:
        yield lambda spell: None
        return
    with db_mod.connect(path) as conn:
        name = db_mod.table_name(conn, "SpellName")

        def look(spell):
            row = conn.execute(f'SELECT Name_lang FROM "{name}" WHERE ID=?', (spell,)).fetchone() if name else None
            return row[0] if row and row[0] else None
        yield look


def action_name(spell, item, other, client):
    """client: a lookup of spell names in the client data."""
    if spell:
        return db().spells.get(spell) or client(spell) or f"spell {spell}"
    if item:
        return (db().consumables.get(item) or {}).get("name") or db().name(item)
    return OTHER.get(other) or f"action {other}"


# --- what each ability did ------------------------------------------------------


@dataclass
class Ability:
    """One ability by name, all its ranks and parts together; per minute of the fight."""
    name: str
    pet: str = ""
    casts: float | None = None      # None: only what other abilities set off
    damage: float = 0.0
    threat: float = 0.0
    spells: dict = field(default_factory=dict)      # spell ID -> whether the rotation casts that one
    items: set = field(default_factory=set)


def abilities(o, client):
    """The abilities of a job run with "actions", or None when the built sim is too
    old to give them. casts counts what the rotation cast, the white hits and shots,
    and a pet's own abilities: the sim also counts an ability's own effects and many
    procs as casts."""
    if not o.get("Actions") or not o.get("Seconds"):
        return None
    per_min = 60 / o["Seconds"]
    out = {}
    for a in o["Actions"]:
        spell, item, other, pet = (a.get(k) or d for k, d in (("Spell", 0), ("Item", 0), ("Other", 0), ("Pet", "")))
        name = action_name(spell, item, other, client)
        x = out.setdefault((name, pet), Ability(name, pet))
        x.damage += a["Damage"] * per_min
        x.threat += a["Threat"] * per_min
        own = bool(a.get("Pressed") or other in (WHITE_HITS, AUTO_SHOTS)
                   or not a.get("Passive") and (pet or 0 < a["Casts"] < UNTOLD))
        if spell:
            x.spells[spell] = x.spells.get(spell, False) or own
        if item:
            x.items.add(item)
        if own:
            x.casts = (x.casts or 0) + a["Casts"] * per_min
    return list(out.values())


def abilities_table(o, metric, client):
    """metric: "Tps" sorts by threat, anything else by damage."""
    found = abilities(o, client)
    if found is None:
        return f"No ability table: {OLD_BUILD}."
    dps = sum(x.damage for x in found) / 60
    tps = sum(x.threat for x in found if not x.pet) / 60        # the set's TPS leaves the pet's out
    main, other = ("threat", "damage") if metric == "Tps" else ("damage", "threat")
    found.sort(key=lambda x: (-getattr(x, main), -getattr(x, other), -(x.casts or 0)))
    shown = [x for x in found if (x.casts or 0) >= 0.5 or max(x.damage, x.threat) >= 60]
    rest = shown[ROWS:]

    def row(name, casts, damage, threat, pet=""):
        return [name, "–" if casts is None else f"{casts:.1f}", f"{damage / 60:.1f}",
                f"{100 * damage / 60 / dps:.1f}" if dps else "–", f"{threat / 60:.1f}",
                f"{100 * threat / 60 / tps:.1f}" if tps and not pet else "–"]

    rows = [row(x.name + (f" ({x.pet})" if x.pet else ""), x.casts, x.damage, x.threat, x.pet)
            for x in shown[:ROWS]]
    if rest:
        rows.append(row(f"{len(rest)} more", None, sum(x.damage for x in rest),
                        sum(x.threat for x in rest if not x.pet)))
    return (table(["Ability", "Casts/min", "DPS", "DPS %", "TPS", "TPS %"], rows)
            + "\n(Casts/min: what the rotation cast, and white hits; – is set off by something else, such as a proc. "
            "Not listed: under 1 DPS and TPS and cast less than once in two minutes.)")


# --- one fight in order ---------------------------------------------------------


@dataclass
class Cast:
    at: float           # seconds from the pull; before it negative
    done: float         # when its cast time is over
    spell: int
    name: str
    queued: bool        # pressed for the next swing, which is a cast of its own
    cost: float
    have: float | None  # of the resource, just before
    entry: str          # the rotation's entry: "priority 24", "prepull 1"


_ID = r"\{(Spell|Item|Other)ID: (\d+)(?:, Tag: (-?\d+))?\}"
_CAST = re.compile(r"\[(-?[\d.]+)\] \[[^\]]*\(#1\)\] Casting " + _ID
                   + r" \(Cost = ([\d.]+), Cast Time = ([^,)]+).*\) APL: (.+)")
_CHANGE = re.compile(r"\[-?[\d.]+\] \[[^\]]*\(#1\)\] (Gained|Spent) [\d.]+ (" + "|".join(RESOURCES)
                     + r") from .*?\((-?[\d.]+) --> (-?[\d.]+)\)")
_DURATION = re.compile(r"([\d.]+)(ms|µs|ns|h|m|s)")
_UNITS = {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "µs": 1e-6, "ns": 1e-9}


def seconds(text):
    """A Go duration, such as 1.5s, 490ms or 1m2.5s."""
    return sum(float(n) * _UNITS[u] for n, u in _DURATION.findall(text))


def read_log(text, client):
    """(casts in order, the resource they are paid with) from the log of one fight."""
    found, spent, have = [], Counter(), {}
    for line in text.split("\n"):
        if m := _CHANGE.match(line):
            what, kind, before, after = m.groups()
            have[kind] = float(after)
            spent[kind] += what == "Spent"
            if found and what == "Spent":       # exact, where the last line before the cast can be a tick old
                found[-1][1].setdefault(kind, float(before))
        elif m := _CAST.match(line):
            found.append((m.groups(), dict(have)))
    main = max(RESOURCES, key=lambda k: spent[k]) if spent.total() else ""
    # An ability queued for the next swing is cast twice: with tag 1 at the press, without one at the swing.
    swings = {(kind, ident) for (_, kind, ident, tag, *_), _ in found if not tag}
    out = []
    for (at, kind, ident, tag, cost, long, entry), held in found:
        ids = {k: int(ident) if k == kind else 0 for k in ("Spell", "Item", "Other")}
        out.append(Cast(float(at), float(at) + seconds(long), ids["Spell"],
                        action_name(*ids.values(), client), tag == "1" and (kind, ident) in swings,
                        float(cost), held.get(main), entry.strip()))
    return out, main


def order_table(text, until, client):
    """The casts of one fight up to `until` seconds."""
    found, main = read_log(text, client)
    shown = [c for c in found if c.at <= until]
    if not shown:
        return "No cast of the rotation in this time."
    head = main.capitalize() or "Resource"
    return table(["Second", "Cast", head, "Cost", "Rotation entry"], [
        [f"{c.at:.2f}", c.name + (" (queued)" if c.queued else ""), "–" if c.have is None else f"{c.have:.0f}",
         f"{c.cost:.0f}", c.entry] for c in shown])
