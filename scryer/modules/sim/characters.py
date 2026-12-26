"""The user's characters as sim input: gear argument "character:<name>".

Profiles come from the characters module's store (<data_root>/characters/,
filled from the ScryerSnapshot and WowSimsExporter addons' saved data). A
lookup syncs the store from the game folder first, the same as the
character tools do.

What carries over from a profile: equipped items with enchants and random
suffixes, race and the talent string. Buffs, consumables, the rotation and the
encounter stay the spec preset's. Items, enchants or suffixes the sim's
database does not hold are left out and listed.
"""

from scryer.modules import characters as _characters
from scryer.modules.characters import store as S

from . import harness, tables
from .consts import SLOT_LABELS, SLOTS
from .gear import Gear
from .paths import current
from .simdb import db

PREFIX = "character:"


def is_ref(gear):
    return isinstance(gear, str) and gear.strip().lower().startswith(PREFIX)


def profile(query):
    """The stored profile for a name, after syncing from the game folder."""
    p = current()
    st = _characters.store_for(p.data_root)
    st.sync(p.client)
    try:
        return st.find(query)
    except S.CharacterError as exc:
        raise ValueError(str(exc)) from exc


def from_ref(gear):
    return profile(gear.strip()[len(PREFIX):])


def race(p):
    r = (p.get("race") or "").replace(" ", "")
    return f"Race{r}" if r else None


def sim_spec(p):
    """The spec whose spec file's "character" entry matches the profile's class and
    spec, and whose needed talent the profile has (when it stores talents)."""
    for key, sd in harness.load_specs().items():
        ch = sd.get("character") or {}
        if ch.get("class") == p.get("class") and ch.get("spec") == p.get("spec") \
                and has_talent(p.get("talents"), ch.get("talent")):
            return key
    return None


def has_talent(talents, need):
    """Whether a talent string holds a point in need {tree, index}, both from 1.
    True when either is missing."""
    if not talents or not need:
        return True
    trees = str(talents).split("-")
    tree = trees[need["tree"] - 1] if len(trees) >= need["tree"] else ""
    return tree[need["index"] - 1:need["index"]] not in ("", "0")


def _needs(sd):
    t = (sd.get("character") or {}).get("talent")
    return f" with {t['name']}" if t else ""


def configured():
    return ", ".join(f"{k} ({(sd.get('character') or {}).get('spec')} "
                     f"{(sd.get('character') or {}).get('class')}{_needs(sd)})"
                     for k, sd in harness.load_specs().items())


def _suffix(item, it):
    """The suffix id in the sim's db of a stored item, or (0, note): the item
    string's bonus list holds it on this client (the sim's options are the same
    ItemBonusList ids), an exporter save has it as random_suffix."""
    raw, opts = it.get("random_suffix") or 0, item.get("randomSuffixOptions") or []
    held = next((b for b in S.item_bonuses(it) if b in opts), 0)
    if held:
        return held, None
    if not raw:
        return 0, "which random suffix it has is not known" if opts else None
    if raw in opts:
        return raw, None
    if -raw in opts:
        return -raw, None
    return 0, f"suffix {raw} is not among the item's sim options"


def gear(p):
    """(Gear, notes) for the profile's equipped items."""
    d = db()
    g = Gear()
    notes = []
    for i, it in enumerate(p.get("gear") or []):
        if i >= len(SLOTS) or not it:
            continue
        item = d.item(it["id"])
        if not item:
            notes.append(f"{SLOT_LABELS[i]}: item {it['id']} is not in the sim's database (slot left empty)")
            continue
        sfx, why = _suffix(item, it)
        if why:
            notes.append(f"{SLOT_LABELS[i]}: {item['name']}: {why} (simmed without it)")
        g.items[i] = (it["id"], sfx)
        e = it.get("enchant") or 0
        if e and e not in d.enchants:
            notes.append(f"{SLOT_LABELS[i]}: enchant {e} is not in the sim's database (left off)")
        elif e:
            g.ench[i] = e
    return g, notes


def owned(p, slot, spec):
    """(keys, missing): (id, suffix) keys of the profile's stored bag and bank
    items that fit slot for this spec (tables.slots_for), and the ids of stored
    items the sim's db does not hold (consumables, trade goods and the like
    included)."""
    d = db()
    out, missing = [], []
    for it in S.owned_items(p):
        item = d.item(it["id"])
        if not item:
            missing.append(it["id"])
            continue
        slots = tables.slots_for(item, spec)
        if slot in slots:
            sfx, _ = _suffix(item, it)
            if (it["id"], sfx) not in out:
                out.append((it["id"], sfx))
    return out, sorted(set(missing))


def label(p):
    return (f"character {p['name']} ({p.get('race')} {p.get('spec')} {p['class']}, "
            f"level {p.get('level')}, gear saved {S.section_text(p, 'gear') or '?'})")


def gear_saved(p):
    return S.section_text(p, "gear") or "?"


def owned_source(p):
    """Where the owned items come from, for messages."""
    parts = [f"{w} {S.section_text(p, w)} ({len(p[w].get('items') or [])} items)"
             for w in ("bags", "bank") if isinstance(p.get(w), dict)]
    return ", ".join(parts) or "none stored"
