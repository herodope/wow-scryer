"""Sim-side constants: proto enum indices, slots, weight deltas, budgets."""

# proto.ItemSlot order; job "slot" fields and Gear.items use these indices.
SLOTS = ["head", "neck", "shoulder", "back", "chest", "wrist", "hands", "waist",
         "legs", "feet", "finger1", "finger2", "trinket1", "trinket2",
         "main_hand", "off_hand", "ranged"]
SLOT_LABELS = ["Head", "Neck", "Shoulder", "Back", "Chest", "Wrist", "Hands",
               "Waist", "Legs", "Feet", "Ring 1", "Ring 2", "Trinket 1",
               "Trinket 2", "Main hand", "Off hand", "Ranged"]
SLOT_INDEX = {n: i for i, n in enumerate(SLOTS)}
SLOT_ALIASES = {"ring1": 10, "ring2": 11, "finger 1": 10, "finger 2": 11,
                "trinket 1": 12, "trinket 2": 13, "mainhand": 14, "mh": 14,
                "offhand": 15, "oh": 15, "shield": 15, "held": 15,
                "libram": 16, "idol": 16, "totem": 16, "relic": 16, "wand": 16,
                "bow": 16, "gun": 16, "crossbow": 16, "thrown": 16,
                "ring 1": 10, "ring 2": 11, "main hand": 14, "off hand": 15}
# Slots that take the same items: a slot with no screen of its own reuses its pair's.
PAIRED = {10: 11, 11: 10, 12: 13, 13: 12, 14: 15, 15: 14}
# Slots whose item type carries an armorType (cloaks are excluded: all cloth).
ARMOR_SLOTS = {0, 2, 4, 5, 6, 7, 8, 9}

# db.json item "type" (proto.ItemType) -> slots it can fill.
ITEM_TYPE_SLOTS = {1: [0], 2: [1], 3: [2], 4: [3], 5: [4], 6: [5], 7: [6],
                   8: [7], 9: [8], 10: [9], 11: [10, 11], 12: [12, 13]}
# Slot -> enchant "type" in db.json, for naming an effectId by the slot it is
# on (one effectId can serve several slots under different names).
SLOT_ENCHANT_TYPE = {0: 1, 1: 2, 2: 3, 3: 4, 4: 5, 5: 6, 6: 7, 7: 8, 8: 9,
                     9: 10, 10: 11, 11: 11, 14: 13, 15: 13, 16: 14}
# enchants[].enchantType (proto.EnchantType): what a weapon enchant is limited to.
ENCHANT_TYPE_TWO_HAND, ENCHANT_TYPE_SHIELD, ENCHANT_TYPE_STAFF, ENCHANT_TYPE_OFF_HAND = 1, 2, 4, 5
# items[].handType (proto.HandType) and weaponType (proto.WeaponType).
HAND_MAIN, HAND_ONE, HAND_OFF, HAND_TWO = 1, 2, 3, 4
WT_OFF_HAND, WT_SHIELD, WT_STAFF = 5, 7, 8
# The names pool.weapon_types takes.
WEAPON_TYPES = {"axe": 1, "dagger": 2, "fist": 3, "mace": 4, "polearm": 6, "staff": 8, "sword": 9}
RANGED_SCOPED = {1, 2, 3}  # proto.RangedWeaponType a scope fits: bow, crossbow, gun

# proto.Stat
STAT_NAMES = {
    0: "Str", 1: "Agi", 2: "Sta", 3: "Int", 4: "HealPow", 5: "SP",
    6: "ArcaneSP", 7: "FireSP", 8: "FrostSP", 9: "HolySP", 10: "NatureSP",
    11: "ShadowSP", 12: "SpellPen", 13: "Spirit", 14: "AP", 15: "RAP",
    16: "FeralAP", 17: "Hit", 18: "Crit", 19: "Haste", 20: "ArPen",
    21: "Exp", 22: "Def", 23: "BlockR", 24: "BlockV", 25: "Dodge",
    26: "Parry", 27: "Armor", 28: "BonusArmor", 29: "HP", 30: "Mana",
    31: "MP5", 32: "ArcaneRes", 33: "FireRes", 34: "FrostRes",
    35: "NatureRes", 36: "ShadowRes", 37: "PhysDmg", 38: "ArmorNoMods",
}
STAT_INDEX = {v.lower(): k for k, v in STAT_NAMES.items()}
STAT_HP, STAT_ARMOR, STAT_DEF = 29, 27, 22

# Stats a spec file can weigh, with the bonus the two-seed method adds. The
# deltas are large enough to clear paired-sim noise and small enough to stay
# local (a weight is the slope at the gear it was measured on).
WEIGHT_DELTAS = {0: 30, 1: 30, 2: 30, 3: 30, 5: 30, 6: 30, 7: 30, 8: 30, 9: 30, 10: 30, 11: 30, 12: 10, 13: 30, 14: 60,
                 15: 60, 17: 10, 18: 14, 19: 10, 20: 100, 21: 10, 22: 10, 23: 10,
                 24: 30, 25: 12, 26: 15, 27: 300, 30: 300, 31: 10, 37: 10}

# Ratings that stop counting at a cap, how much of one to take off, in turn,
# until its weight below the cap shows, and how many times the weight at the gear
# that has to be to count as more (weights.below_caps).
CAPPED_STATS = (17, 21)
CAP_STEPS = (40, 80, 160)
CAP_RAISE = 1.25

METRICS = ("Dps", "Tps", "Dtps", "Tmi")
LOWER_BETTER = {"Dtps", "Tmi"}

# One flag sets every optimizer knob. Times are measured on the machine the
# acceptance run used; see docs/modules/sim.md.
# final_target: the Target ± (percent of the mean, 95 %) the climbed seed sets
# are ranked to and the final set is simmed to, each capped at RANKING_CAP.
# weight_target: the EP ± (90 %) the EP weights run to for a DPS or TPS
# objective; weight_iters: their fixed count per stat for DTPS or TMI, which
# upstream's target cannot apply to (weights.for_ep).
# screen_iters: a screened slot's candidates first run a SCREEN_FIRST share of
# them; the best SCREEN_KEEP times screen_top, with those within noise of the
# last one, run the full count, and only that score counts.
# finish_*: the pass over the best finish_seeds climbed sets (Optimizer.finish):
# a short sim of every swap at finish_iters, the best finish_moves of them and
# their pairs on the Batch ranking to finish_target, for at most FINISH_ROUNDS
# changes per set, no more than FINISH_PER_SLOT swaps of one slot in a round. When
# nothing is ahead, the best finish_moves pairs of set pieces that switch on a
# bonus run to BONUS_TARGET: such a pair is worth a few tenths of a percent, which
# quick's finish_target does not tell from noise. finish_fixed: the count a DTPS or
# TMI objective's changes are scored at instead of that ranking.
# finish_keep: 0, or the number of swaps, and of bonus pairs, that get past a short
# sim at a quarter of finish_iters and are tried again in the set's next round. With
# it, two climbed sets that meet are finished once, and DTPS and TMI changes run on
# the Batch ranking to FINISH_TARGETS, but for dtps_min_hp: the ranking does not
# score the health floor.
SCREEN_FIRST, SCREEN_KEEP = 0.2, 3
FINISH_ROUNDS, FINISH_PER_SLOT = 8, 2
BONUS_TARGET = 0.1
FINISH_TARGETS = {"Dtps": 0.35, "Tmi": 1.0}
BUDGETS = {
    "quick":    {"climb_iters": 400, "passes": 2, "armor_cands": 4, "screen_top": 5,
                 "screen_iters": 1000, "ench_iters": 2000, "final_target": 0.1,
                 "weight_target": 0.1, "weight_iters": 4000, "post_ench_passes": 0,
                 "finish_seeds": 2, "finish_moves": 8, "finish_iters": 400, "finish_target": 0.2,
                 "finish_fixed": 2000, "finish_keep": 60},
    "standard": {"climb_iters": 1500, "passes": 3, "armor_cands": 6, "screen_top": 7,
                 "screen_iters": 1500, "ench_iters": 4000, "final_target": 0.05,
                 "weight_target": 0.05, "weight_iters": 8000, "post_ench_passes": 1,
                 "finish_seeds": 3, "finish_moves": 18, "finish_iters": 600, "finish_target": 0.1,
                 "finish_fixed": 3000, "finish_keep": 0},
    "thorough": {"climb_iters": 2500, "passes": 4, "armor_cands": 8, "screen_top": 10,
                 "screen_iters": 2500, "ench_iters": 4000, "final_target": 0.05,
                 "weight_target": 0.03, "weight_iters": 16000, "post_ench_passes": 1,
                 "finish_seeds": 4, "finish_moves": 22, "finish_iters": 1000, "finish_target": 0.1,
                 "finish_fixed": 5000, "finish_keep": 0},
}

# Encounter presets: overrides applied to the base request's first target.
# "boss" is the preset's own raid boss (lvl 63, physical melee).
ENCOUNTERS = {
    "boss": {},
    "trash62": {"tlevel": 62, "tmindmg": 900, "thealth": 300000, "duration": 60},
}

SPELL_SCHOOLS = {"physical": "SpellSchoolPhysical", "arcane": "SpellSchoolArcane",
                 "fire": "SpellSchoolFire", "frost": "SpellSchoolFrost",
                 "holy": "SpellSchoolHoly", "nature": "SpellSchoolNature",
                 "shadow": "SpellSchoolShadow"}

# Default seeds. Every comparison uses one seed for all of its jobs (common
# random numbers), so differences are paired.
#
# The sim seeds iteration i with RandomSeed + i (Simulation.reseedRands), so
# seeds 77 and 78 share all but one iteration stream and are not independent
# samples. A second, independent seed must sit more than the run's iteration
# count away: use seed + k * SEED_STRIDE.
SEED_STRIDE = 10_000_019
SEED_CLIMB, SEED_SCREEN, SEED_ENCH, SEED_WEIGHTS = 101, 5, 202, 11
SEED_FINISH = 70_000_001     # the finishing pass; clear of every climb/screen/enchant seed
SEED_RANK = 80_000_001       # the climbed seed sets' ranking; clear of every climb/screen/enchant seed
SEED_FINAL = 90_000_001      # the final sim; clear of every other seed's iterations
SEED_COMPARE = 77

# Upstream's ranking (sim/core/bulk, sim/core/rounds) at the pin: the Target ±
# its site defaults to (percent of the mean, 95 %), the paired standard errors
# past which two rows' order is settled, and the iterations cap per lane.
DEFAULT_TARGET = 0.1
# The Target ± a ranking of items defaults to on the metrics that vary most per
# iteration: at DEFAULT_TARGET every row of a DTPS or TMI ranking runs to the cap.
RANKING_TARGETS = {"Dtps": 0.5, "Tmi": 1.0}
SETTLE_Z = 3.0
RANKING_CAP = 40000

# Upstream's stat weights (sim/core/statweight.go) at the pin: with a target,
# every stat starts at WEIGHTS_FLOOR iterations per side and runs until each
# targeted EP's 90 % ± (Z90 standard errors, in EP of the reference stat) is at
# most the target; the site's default target is DEFAULT_EP_CI with no cap. Ours
# caps each side at WEIGHTS_MAX_MULT × WEIGHTS_FLOOR (40,000 iterations).
DEFAULT_EP_CI = 0.1
WEIGHTS_FLOOR = 500
WEIGHTS_MAX_MULT = 80
Z90 = 1.645
# The worn weapons' weights (weights.weapons) run to this many times the stats'
# target, for at most WEAPON_MAX_MULT × WEIGHTS_FLOOR iterations per side at the
# default target (more for a tighter one, as its square): telling damage per hit
# from DPS takes many times the iterations a stat does.
WEAPON_TARGET_MULT, WEAPON_MAX_MULT = 3, 10
# The metrics upstream's target can apply to (StatWeightsTargetMetric).
EP_TARGET_METRICS = ("Dps", "Tps")
