"""The sim's equip and race tables, from `bisrun tables`, and what a spec can equip.

bisrun prints upstream's ClassArmorTypeCapabilities,
ClassWeaponTypeCapabilities, ClassRangedWeaponTypeCapabilities,
ClassRaceCapabilities and SpecCanDualWieldCapabilities
(sim/core/character_constants.go), and each shipped preset's class and spec.
slots_for() is upstream's canEquipItem (sim/core/bulk/item_rules.go, the
site's ui/sim/proto/items.ts) narrowed by the spec file's hand choices.

Read once per process and bisrun build.
"""

import json
import os
import subprocess
import tomllib

from . import harness
from .consts import (HAND_MAIN, HAND_OFF, HAND_ONE, HAND_TWO, ITEM_TYPE_SLOTS, SLOTS, WEAPON_TYPES,
                     WT_OFF_HAND, WT_SHIELD)
from .paths import CONFIG_DIR, PRESETS_DIR, current

# proto enums used here
ITEM_WEAPON, ITEM_RANGED = 13, 14
FINGER_TRINKET = (11, 12)

_cache = {}


def load():
    """{"classes": {class id: {...}}, "dualWield": [...], "races": [...], "presets": {...}}."""
    harness.require_built()
    exe = current().bisrun
    st = exe.stat()
    key = (str(exe), st.st_mtime_ns, st.st_size)
    if key not in _cache:
        from . import specs
        names = sorted({sd["preset"] for sd in specs.load().values()})
        r = subprocess.run([str(exe), "tables", *names], cwd=PRESETS_DIR, capture_output=True,
                           text=True, encoding="utf-8", timeout=120,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        if r.returncode != 0:
            msg = r.stderr.strip()[:300]
            if "flag provided but not defined" in msg or not r.stdout.strip():
                msg += " (bisrun predates the tables command: run scryer sim build)"
            raise harness.SimError(f"bisrun tables: {msg}")
        t = json.loads(r.stdout)
        t["classes"] = {int(k): v for k, v in t["classes"].items()}
        _cache.clear()
        _cache[key] = t
    return _cache[key]


def player(spec):
    """The spec preset's player: {class, className, spec, dualWield, race}."""
    from . import specs
    return load()["presets"][specs.load()[spec]["preset"]]


def class_caps(spec):
    return load()["classes"][player(spec)["class"]]


def races_for(spec):
    return list(class_caps(spec)["races"])


def check_race(spec, race):
    """Raise ValueError unless race is a proto Race the spec's class can be."""
    t = load()
    if race not in t["races"]:
        raise ValueError(f"unknown race {race!r}; races: {', '.join(t['races'])}")
    ok = races_for(spec)
    if race not in ok:
        raise ValueError(f"{race} cannot be a {player(spec)['className'].removeprefix('Class')} in "
                         f"WoW Forever (the sim's race table); races for the class: {', '.join(ok)}")


_classic = None


def new_in_forever(class_name, race):
    """Whether a race/class pair is one the original game did not have."""
    global _classic
    if _classic is None:
        with (CONFIG_DIR / "races.toml").open("rb") as f:
            _classic = tomllib.load(f)["classic"]
    return race not in _classic.get(class_name, [])


def slots_for(it, spec, any_hands=False):
    """The slots a db.json item fits for this spec, or [].

    The class rules are upstream's; the spec file's pool.main_hand and
    pool.off_hand say which of them the spec fills (one_hand, two_hand; shield,
    held, one_hand), and its pool.weapon_types which weapon types it holds in
    them. any_hands: every hand and weapon the class can use instead.
    Class-restricted items of another class fit nowhere.
    """
    from . import specs
    sd = specs.load()[spec]
    pl = player(spec)
    caps = load()["classes"][pl["class"]]
    ca = it.get("classAllowlist")
    if ca and pl["class"] not in ca:
        return []
    t = it.get("type")
    if t in FINGER_TRINKET:
        return ITEM_TYPE_SLOTS[t]
    if t == ITEM_WEAPON:
        wt = it.get("weaponType", 0)
        cap = next((w for w in caps["weapons"] if w["type"] == wt), None)
        if cap is None:
            return []
        hand = it.get("handType", 0)
        mh, oh = sd["pool"]["main_hand"], sd["pool"]["off_hand"]
        if any_hands:
            mh, oh = ("one_hand", "two_hand"), ("shield", "held", "one_hand")
        if wt == WT_SHIELD:
            return [15] if "shield" in oh else []
        if wt == WT_OFF_HAND:
            return [15] if "held" in oh else []
        kinds = sd["pool"].get("weapon_types")
        if kinds and not any_hands and wt not in {WEAPON_TYPES[k] for k in kinds}:
            return []
        if hand == HAND_TWO:
            return [14] if cap["twoHand"] and "two_hand" in mh else []
        out = []
        if hand in (HAND_MAIN, HAND_ONE) and "one_hand" in mh:
            out.append(14)
        if hand in (HAND_ONE, HAND_OFF) and "one_hand" in oh and pl["dualWield"]:
            out.append(15)
        return out
    if t == ITEM_RANGED:
        return [16] if it.get("rangedWeaponType", 0) in caps["ranged"] else []
    if t in ITEM_TYPE_SLOTS:
        armor = caps["armor"]
        return ITEM_TYPE_SLOTS[t] if armor and armor[0] >= it.get("armorType", 0) else []
    return []


def cannot_wear(it, spec, slot):
    """Why the spec's class cannot wear a db.json item in this slot, or None.
    The spec's own choice of hands does not count: a class may try a weapon its
    spec's pool leaves out."""
    fits = slots_for(it, spec, any_hands=True)
    if slot in fits:
        return None
    who = player(spec)["className"].removeprefix("Class")
    return f"it goes in {' or '.join(SLOTS[s] for s in fits)}" if fits else f"a {who} cannot wear it"
