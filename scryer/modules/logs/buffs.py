"""The buffs of a sim preset, cut down to those a player had at a pull.

logs_vs_sim sims a player twice: on the preset's buffs, and on what the combat
log shows of theirs. This module turns the second into a sim request.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Mapping

RAID, PARTY, PLAYER = "raid", "party", "player"

# (where, field of the sim's buff messages, {spell ID: the field's value}). Every
# rank counts as the sim's own, the trainer's top one; a rank from a book is 2.
AURAS = (
    (RAID, "arcaneIntellect", dict.fromkeys((1459, 1460, 1461, 10156, 10157, 23028), True)),
    (RAID, "prayerOfSpirit", dict.fromkeys((14752, 14818, 14819, 27841, 27681), True)),
    (RAID, "markOfTheWild", dict.fromkeys((1126, 5232, 6756, 5234, 8907, 9884, 9885, 21849, 21850), True)),
    (RAID, "powerWordFortitude", dict.fromkeys((1243, 1244, 1245, 2791, 10937, 10938, 21562, 21564), True)),
    (RAID, "shadowProtection", dict.fromkeys((976, 10957, 10958, 27683), True)),
    (RAID, "battleShout", {**dict.fromkeys((6673, 5242, 6192, 11549, 11550, 11551), 1), 25289: 2}),
    (RAID, "trueshotAura", dict.fromkeys((19506, 20905, 20906), True)),
    (RAID, "furiousHowl", dict.fromkeys((24604, 24605, 24603, 24597), True)),
    (RAID, "leaderOfThePack", {24932: True}),
    (RAID, "moonkinAura", {24907: True}),
    (RAID, "campLodestone", {1230164: True}),
    (RAID, "campSharpeningWheel", {1230172: True}),
    (RAID, "campFirstAidKit", {1230124: True}),
    (RAID, "campIncenseCandle", {1229513: True}),
    (RAID, "campFactionBanner", {1229718: True}),
    (RAID, "campEnchantedLute", {1230653: True}),
    (RAID, "campFishBowl", {1230098: True}),
    (RAID, "campManaWell", {1230587: True}),
    (RAID, "campChair", {1229519: True}),
    (PARTY, "retributionAura", dict.fromkeys((7294, 10298, 10299, 10300, 10301), True)),
    (PARTY, "admiralsHat", {12022: True}),
    (PARTY, "headmastersCharge", {18264: True}),
    (PLAYER, "greaterBlessingOfKings", dict.fromkeys((20217, 25898), True)),
    (PLAYER, "greaterBlessingOfMight", {**dict.fromkeys((19740, 19834, 19835, 19836, 19837, 19838, 25782), 1),
                                        25291: 2, 25916: 2}),
    (PLAYER, "greaterBlessingOfWisdom", {**dict.fromkeys((19742, 19850, 19852, 19853, 19854, 25894), 1),
                                         25290: 2, 25918: 2}),
    (PLAYER, "thorns", dict.fromkeys((467, 782, 1075, 8914, 9756, 9910), True)),
)
# The same for totems, by the summoning spell: a combat log names no buff of theirs.
TOTEMS = (
    (RAID, "strengthOfEarthTotem", {**dict.fromkeys((8075, 8160, 8161, 10442), 1), 25361: 2}),
    (RAID, "graceOfAirTotem", {**dict.fromkeys((8835, 10627), 1), 25359: 2}),
    (RAID, "windfuryTotem", dict.fromkeys((8512, 10613, 10614), True)),
    (RAID, "flametongueTotem", dict.fromkeys((8227, 8249, 10526, 16387), True)),
    (PARTY, "manaSpringTotem", dict.fromkeys((5675, 10495, 10496, 10497), "TristateEffectRegular")),
    (PARTY, "manaTideTotems", {1325256: 1}),
)
TOTEM_LIFE = 300            # seconds the buff totems stand
KEPT = {"darkInspiration"}  # comes and goes in a fight, so a pull says nothing of it

# World buffs, which the sim does not have.
WORLD = {15366, 16609, 22817, 22818, 22820, 22888, 23768, 24425, 355363, 355365, 355366, 1304452, 1304594, 1304690,
         1304751, 1304753, 1304759, 1304769}

# proto.ConsumableType: what is used in a fight and leaves no buff at the pull.
POTION, FLASK, FOOD, EXPLOSIVE, IMBUE, HERB, BANDAGE, DEVICE, ELIXIR, CONJURED = 1, 2, 3, 5, 6, 8, 9, 10, 11, 12
IN_FIGHT = {POTION, EXPLOSIVE, HERB, BANDAGE, DEVICE, CONJURED}


def _strength(item: Mapping) -> float:
    return sum((item.get("unitStats") or {}).get("stats") or [])


def consumed(auras: set[int], usual: list[int], db: Mapping[int, Mapping],
             triggered: Callable[[int], set[int]]) -> dict[int, list[int]]:
    """{consumable type: item IDs} behind the buffs. A food's buff is the one its
    eating triggers, and many foods share it: the preset's (`usual`) is taken
    when it is one of them, else the strongest. The preset's items come first, in
    its order: the sim's random rolls follow the order."""
    behind: dict[int, list[Mapping]] = {}
    for item in db.values():
        if item.get("type") in IN_FIGHT or item.get("temporaryEnchant"):
            continue
        for e in item.get("itemEffects") or []:
            buff = e.get("buffId")
            if not buff:
                continue
            for a in auras & ({buff} | (triggered(buff) if item.get("type") == FOOD else set())):
                behind.setdefault(a, []).append(item)
    out: dict[int, list[int]] = {}
    for items in behind.values():
        best = max(items, key=lambda i: (i["id"] in usual, _strength(i), -i["id"]))
        out.setdefault(best.get("type") or 0, []).append(best["id"])
    order = {i: n for n, i in enumerate(usual)}
    return {kind: sorted(set(ids), key=lambda i: (order.get(i, len(order)), i)) for kind, ids in out.items()}


def as_seen(request: dict, auras: set[int], summoned: set[int], imbues: tuple[int, int], db: Mapping[int, Mapping],
            triggered: Callable[[int], set[int]]) -> dict:
    """A copy of the preset's request with the buffs, flask, elixirs, food and
    weapon oils or stones of the pull. imbues: the temporary enchants of both
    hands. Debuffs, poisons and what is used in the fight stay the preset's."""
    out = copy.deepcopy(request)
    party = out["raid"]["parties"][0]
    player = party["players"][0]
    places = {RAID: out["raid"], PARTY: party, PLAYER: player}
    for table, had in ((AURAS, auras), (TOTEMS, summoned)):
        for where, key, values in table:
            buffs = places[where].setdefault("buffs", {})
            was = buffs.pop(key, None)
            seen = [v for spell, v in values.items() if spell in had]
            if seen:        # the preset's own value says more than "it was there": improved, or how many
                buffs[key] = was if was and not isinstance(was, bool) and max(seen) != 2 else max(seen)
    c = player.setdefault("consumables", {})
    extra = c.get("extraIds") or []
    usual = [c.get("flaskId"), c.get("foodId"), *(c.get("elixirIds") or []), *extra]
    had = consumed(auras, usual, db, triggered)
    flasks, foods = had.pop(FLASK, []), had.pop(FOOD, [])
    c["flaskId"], c["foodId"] = (flasks or [0])[0], (foods or [0])[0]
    c["elixirIds"] = had.pop(ELIXIR, [])
    more = [i for i in extra if db.get(i, {}).get("type") in IN_FIGHT] + flasks[1:] + foods[1:]
    more += [i for ids in had.values() for i in ids]
    c["extraIds"] = sorted(more, key=lambda i: (extra.index(i) if i in extra else len(extra), i))
    oils = {(i["temporaryEnchant"] or {}).get("effectId"): i["id"] for i in db.values()
            if i.get("type") == IMBUE and i.get("temporaryEnchant")}
    c["mhImbueId"], c["ohImbueId"] = (oils.get(enchant, 0) for enchant in imbues)
    return out
