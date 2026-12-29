"""sim module: objectives, seeds, paths, envelopes and registration, the job
runner, and (when a built sim is present) the rules, item database quirks,
unique and limit-category rules, the harness and character gear.

Every test works in a temporary data_root. The tests that need the sim read
the checkout and bisrun of the data_root named by the user's SCRYER_DATA_ROOT,
read-only, and skip when it has no built sim; everything they write goes to
the temporary folder. Characters, GUIDs and rules profiles are invented.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scryer.core import registry
from scryer.core.envelope import EVIDENCE
from scryer.modules import sim as sim_mod
from scryer.modules.sim import harness, jobs, paths
from scryer.modules.sim.consts import BUDGETS, SEED_STRIDE
from scryer.modules.sim.objective import parse, parse_bool
from tests import USER_ENV

_real = USER_ENV.get("SCRYER_DATA_ROOT")
REAL = paths.SimPaths(Path(_real)) if _real else None
HAVE_DB = bool(REAL and REAL.db_json.is_file())
HAVE_SIM = bool(HAVE_DB and REAL.bisrun.is_file())

WRACK_TALENTS = "25500020135201351-0050203001-05"
MIND_FLAY_TALENTS = "00530200103-3-50042201251312051"
FURY_TALENTS = "30303213102-050530035122100231"
FURY_2H_TALENTS = "30303213032-050500350122110231"
ARMS_TALENTS = "30303213132215201-05050005012-1"
SHIELD_SLAM_TALENTS = "04-05050005-050530120301021351"
SHIELD_SLAM_OFFENSIVE_TALENTS = "103-0505000500-050032120331021351"
DEATH_MARK_TALENTS = "005320012-320002-025210231321101151"
VENOM_TALENTS = "00530320241001-320013220201232115"
COMBAT_SS_TALENTS = "00530320201-3200132202012321551"
MUTILATE_TALENTS = "00530311231251031-32030302020103-001"
HEMO_SF_TALENTS = "0053031121135102-02-0052030313210001"
ELEMENTAL_TALENTS = "3500331023101351-04-053150001001"
BALANCE_TALENTS = "5532220115001321--5553"
CAT_TALENTS = "050021-53200032123012125001-055"
CAT_HYBRID_TALENTS = "050012-50230302123110125011-055"
BEAR_TALENTS = "-50230332123110125511-055"
ARCANE_TALENTS = "050205223101311531-5500003-003"
ARCANE_FIRE_TALENTS = "050205203100311531-525000012001-003"
DALREND = (12940, 12939)    # Dal'Rend's Arms: a main-hand and an off-hand sword
FELSTRIKER = 12590
PERSUADER = 22384       # a one-hander, unique
FLURRY_AXE = 871        # a one-hander, not unique
CHARGE = 13937          # Headmaster's Charge, a staff
TOME = 13353            # Book of the Dead, a held off-hand item
DAGGER = 13964          # Witchblade, main hand
BOW = 280020            # the hunter preset's bow
PREMIER_CHAIN_HEAD = 272491     # hunters only, mail
STAFF = 13161            # Trindlehaven Staff
ACA = 272437            # Adaptive Combat Assistant: not unique, limit category 707
WEAKNESS = 272438       # Weakness Analyzer: limit category 707
HOTS = 13164            # Heart of the Scale: unique
TWISTING_NETHER = 19290 # Darkmoon Card: Twisting Nether
MASTER_ANGLER = 19979   # Hook of the Master Angler
SIGNET = 275968         # Initiate's Signet of Ferocity: limit category 710
FURY_VISOR = 20521      # warrior Sunken Temple quest reward
BAND = 284716           # Band of the Better Half
ELEMENTAL_FOCUS = 20682 # Elemental Focus Band
GREATHELM = 226976      # Soulforge Greathelm (T0.5)
ARTISAN = (273914, 273913, 273912)  # Justice Epaulets, Gloves, Legplates: limit category 708

# An invented profile holding the exclusions the tests check.
TEST_RULES = {"faction": "horde", "race": "RaceUndead", "exclude_limit_categories": [710],
              "exclude_quest_ids": [8413, 8422, 8425], "exclude_item_ids": [BAND, ELEMENTAL_FOCUS],
              "exclude_random_suffix": True, "allow_unknown_source": True}


def _sources(sd):
    """The files a spec's preset is made from: a setup, and what is laid over it."""
    src = sd["preset_source"]
    return [src] if isinstance(src, str) else src


class _Paths(paths.SimPaths):
    """A temporary data_root that reads the real checkout and bisrun."""

    @property
    def vendor(self):
        return REAL.vendor

    @property
    def bin(self):
        return REAL.bin


class TempRoot(unittest.TestCase):
    """A temporary data_root with the invented rules profile 'test_rules'."""

    real_sim = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        old = paths._current
        self.addCleanup(setattr, paths, "_current", old)
        cls = _Paths if self.real_sim else paths.SimPaths
        paths._current = self.p = cls(self.root)
        self.p.rules.mkdir(parents=True)
        (self.p.rules / "test_rules.json").write_text(json.dumps(TEST_RULES), encoding="utf-8")


class ObjectiveTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse("TPS").metric, "Tps")
        o = parse("dtps_min_hp:5000")
        self.assertEqual((o.metric, o.min_hp), ("Dtps", 5000.0))
        self.assertTrue(o.lower_better)

    def test_no_substring_matching(self):
        # 't05' in 'Tmi_not05' is True: objectives and toggles are parsed, not matched.
        with self.assertRaises(ValueError):
            parse("Tmi_not05")
        self.assertFalse(parse_bool("off", "t05"))
        with self.assertRaises(ValueError):
            parse_bool("not05", "t05")

    def test_scores(self):
        better, worse = {"Tmi": 40, "Dtps": 200, "Err": ""}, {"Tmi": 41, "Dtps": 190, "Err": ""}
        self.assertGreater(parse("tmi").score(better), parse("tmi").score(worse))
        self.assertGreater(parse("dtps").score(worse), parse("dtps").score(better))
        self.assertLess(parse("tps").score({"Err": "boom"}), -1e8)
        hp = parse("dtps_min_hp:5000")
        low = {"Dtps": 190, "Tmi": 40, "Err": "", "Final": [0] * 29 + [4000]}
        ok = {"Dtps": 195, "Tmi": 40, "Err": "", "Final": [0] * 29 + [5000]}
        self.assertGreater(hp.score(ok), hp.score(low))


class RankingRuleTest(unittest.TestCase):
    """The verdict against the current item and the Target ± / count choice."""

    def test_verdict(self):
        from scryer.modules.sim.analysis import verdict
        # Past 3 paired standard errors: settled, direction by the metric.
        self.assertEqual(verdict(-10, 2, 1650, 1660, 0.1, False), "behind")
        self.assertEqual(verdict(-10, 2, 1650, 1660, 0.1, True), "ahead")
        self.assertEqual(verdict(1, 0, 1661, 1660, 0.1, False), "ahead")  # no spread, not 0
        # Inside 3 SE, and 3 SE within 0.1 % of the lower mean (1.65): a tie.
        self.assertEqual(verdict(0.5, 0.5, 1650.5, 1650, 0.1, False), "tie")
        self.assertEqual(verdict(0, 0, 1650, 1650, 0.1, False), "tie")     # identical lanes
        # Inside 3 SE but 3 SE wider than the margin: stopped at the cap unsettled.
        self.assertEqual(verdict(0.05, 0.1, 14.5, 14.45, 0.1, True), "unsettled")

    def test_precision_choice(self):
        from scryer.modules.sim.analysis import ranking_target
        from scryer.modules.sim.api import _precision
        from scryer.modules.sim.consts import DEFAULT_TARGET, RANKING_CAP
        self.assertEqual(_precision(None, 2000), (None, 2000))          # a count alone: fixed
        self.assertEqual(_precision(None, None), (DEFAULT_TARGET, RANKING_CAP))
        self.assertEqual(_precision(0.5, 8000), (0.5, 8000))            # target, capped
        # A ranking's default depends on its metric; a given target or count wins.
        for metric, t in (("Dps", 0.1), ("Tps", 0.1), ("Dtps", 0.5), ("Tmi", 1.0)):
            self.assertEqual(ranking_target(metric), t)
            self.assertEqual(_precision(None, None, ranking_target(metric)), (t, RANKING_CAP))
        self.assertEqual(_precision(0.1, None, 1.0), (0.1, RANKING_CAP))
        self.assertEqual(_precision(None, 2000, 1.0), (None, 2000))
        with self.assertRaises(ValueError):
            _precision(0, None)


class SeedTest(unittest.TestCase):
    def test_stride_clears_every_budget(self):
        # Iteration i is seeded RandomSeed + i; a second seed must not overlap.
        most = max(max(b.values()) for b in BUDGETS.values())
        self.assertGreater(SEED_STRIDE, 100 * most)


class OwnStatsTest(unittest.TestCase):
    """pool.own_stats: a weight already counts what a stat is converted into."""

    def test_converted_stats_are_taken_out(self):
        from scryer.modules.sim.pool import conversions, own_stats
        # Strength gives 2 attack power, Agility 1 and 2 armor; a talent adds 10 % Spirit (stat 3 here).
        per_point = {0: [1.0, 0, 2.0, 0, 0], 1: [0, 1.0, 1.0, 0, 2.0], 2: [0, 0, 1.0, 0, 0],
                     3: [0, 0, 0, 1.1, 0], 4: [0, 0, 0, 0, 1.0]}
        conv, mult = conversions(per_point)
        self.assertEqual((len(conv), mult), (3, {3: 1.1}))
        self.assertEqual(own_stats([12, 11, 35 + 20, 11, 22 + 5], conv, mult), [12, 11, 20, 10, 5])

    def test_a_conversion_of_a_converted_stat(self):
        from scryer.modules.sim.pool import conversions, own_stats
        per_point = {0: [1.0, 1.0, 0.5], 1: [0, 1.0, 0.5], 2: [0, 0, 1.0]}
        self.assertEqual(own_stats([10, 14, 9], *conversions(per_point)), [10, 4, 2])


class PathsTest(unittest.TestCase):
    def test_layout(self):
        root = Path(tempfile.gettempdir()) / "data_root"
        p = paths.SimPaths(root)
        self.assertEqual(p.checkout, root / "sim" / "vendor" / "forever")
        self.assertEqual(p.bisrun.parent, root / "sim" / "bin")
        self.assertEqual(p.rules, root / "sim" / "rules")
        self.assertEqual(p.results, root / "sim" / "results")
        # The shipped go.mod's replace path names the checkout from the build copy.
        rel = (p.build_dir / "../../vendor/forever").resolve()
        self.assertEqual(rel, p.checkout.resolve())
        gomod = (paths.BISRUN_SRC / "go.mod").read_text(encoding="utf-8")
        self.assertIn("=> ../../vendor/forever", gomod)

    def test_specs_name_shipped_presets(self):
        for spec, sd in harness.load_specs().items():
            self.assertTrue((paths.PRESETS_DIR / sd["preset"]).is_file(), spec)
            for name in _sources(sd):       # a path with folders names a file of the sim checkout
                self.assertTrue("/" in name or (paths.PRESETS_DIR / name).is_file(), spec)


class SpecFileTest(unittest.TestCase):
    """config/specs/<spec>.toml: slots by name, toggles."""

    def test_slots_by_name(self):
        sd = harness.load_specs()["prot_paladin"]
        self.assertEqual(sd["screen_slots"], [12, 14, 15, 16])
        self.assertEqual(sd["close_call_slots"], [1, 3, 10, 11, 12, 13, 14, 15])
        self.assertEqual(list(sd["enchant_options"])[:2], [0, 8])
        self.assertEqual(sd["pool"]["main_hand"], ["one_hand"])
        self.assertEqual(sd["weights"]["unit"], {"Tps": 5, "Dps": 5, "Tmi": 2})

    def test_hunter_weighs_its_own_stats(self):
        from scryer.modules.sim.consts import STAT_NAMES, WEIGHT_DELTAS
        sd = harness.load_specs()["sv_hunter"]
        names = [STAT_NAMES[s] for s in sd["weights"]["stats"]]
        self.assertTrue({"RAP", "ArPen", "Haste", "PhysDmg"} <= set(names), names)
        self.assertNotIn("SP", names)
        self.assertEqual(sd["weights"]["unit"], {"Tps": 1, "Dps": 1})       # Agility
        self.assertTrue(set(sd["weights"]["stats"]) <= set(WEIGHT_DELTAS))
        self.assertEqual(sd["enchant_options"][16], [664, 8720])            # scopes
        self.assertEqual(sd["screen_slots"], [12, 14, 16])

    def test_turret_hunter_weighs_no_melee_stats(self):
        from scryer.modules.sim.consts import STAT_NAMES
        sd = harness.load_specs()["mm_hunter"]
        names = {STAT_NAMES[s] for s in sd["weights"]["stats"]}
        self.assertTrue({"Agi", "RAP", "Int", "MP5"} <= names, names)
        self.assertFalse({"Str", "AP", "Exp"} & names, names)
        self.assertEqual(sd["character"], {"class": "hunter", "spec": "marksman"})

    def test_enhancement_swings_a_two_hander(self):
        from scryer.modules.sim.consts import STAT_NAMES, WEIGHT_DELTAS
        sd = harness.load_specs()["enh_shaman"]
        names = {STAT_NAMES[s] for s in sd["weights"]["stats"]}
        self.assertTrue({"AP", "Str", "SP", "NatureSP", "FireSP", "SpellPen", "Hit", "Exp"} <= names, names)
        self.assertTrue(set(sd["weights"]["stats"]) <= set(WEIGHT_DELTAS))
        self.assertEqual(sd["weights"]["unit"], {"Tps": 14, "Dps": 14})     # attack power
        self.assertEqual(sd["character"], {"class": "shaman", "spec": "enhancement"})
        # Upstream ships the Pummeler swap set switched off.
        req = json.loads(harness.preset_path("enh_shaman").read_text(encoding="utf-8"))
        self.assertNotIn("enableItemSwap", req["raid"]["parties"][0]["players"][0])

    def test_fury_wields_a_weapon_in_each_hand(self):
        from scryer.modules.sim.characters import has_talent
        sd = harness.load_specs()["fury_warrior"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["one_hand"], ["one_hand"]))
        self.assertTrue({14, 15} <= set(sd["screen_slots"]))
        self.assertEqual(sd["enchant_options"][14], sd["enchant_options"][15])
        self.assertEqual(sd["weights"]["unit"], {"Tps": 14, "Dps": 14})     # attack power
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(FURY_TALENTS, need))
        self.assertFalse(has_talent(FURY_2H_TALENTS, need))
        # Each hand carries a stone.
        req = json.loads(harness.preset_path("fury_warrior").read_text(encoding="utf-8"))
        c = req["raid"]["parties"][0]["players"][0]["consumables"]
        self.assertEqual(c["mhImbueId"], c["ohImbueId"])

    def test_two_hand_fury_holds_one_weapon(self):
        from scryer.modules.sim.characters import has_talent
        specs = harness.load_specs()
        sd = specs["fury_2h_warrior"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["two_hand"], []))
        self.assertIn(14, sd["screen_slots"])
        self.assertNotIn(15, sd["enchant_options"])
        self.assertEqual(sd["weights"]["unit"], {"Tps": 14, "Dps": 14})     # attack power
        # Each Fury build has a talent the other lacks, so a character fits one spec only.
        need, dual = sd["character"]["talent"], specs["fury_warrior"]["character"]["talent"]
        self.assertTrue(has_talent(FURY_2H_TALENTS, need))
        self.assertFalse(has_talent(FURY_TALENTS, need))
        self.assertFalse(has_talent(FURY_2H_TALENTS, dual))
        two, one = (json.loads(harness.preset_path(k).read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
                    for k in ("fury_2h_warrior", "fury_warrior"))
        self.assertEqual(two["talentsString"], FURY_2H_TALENTS)
        # One stone; the rest of the setup is the dual-wield build's.
        self.assertNotIn("ohImbueId", two["consumables"])
        self.assertEqual({**two["consumables"], "ohImbueId": one["consumables"]["ohImbueId"]}, one["consumables"])
        for k in ("race", "buffs", "dpsWarrior"):
            self.assertEqual(two[k], one[k], k)
        self.assertNotEqual(two["rotation"], one["rotation"])

    def test_arms_needs_mortal_strike(self):
        from scryer.modules.sim.characters import has_talent
        sd = harness.load_specs()["arms_warrior"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["two_hand"], []))
        self.assertIn(14, sd["screen_slots"])
        self.assertEqual(sd["weights"]["unit"], {"Tps": 14, "Dps": 14})     # attack power
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(ARMS_TALENTS, need))
        for other in (FURY_TALENTS, FURY_2H_TALENTS):
            self.assertFalse(has_talent(other, need))
        arms, fury = (json.loads(harness.preset_path(k).read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
                      for k in ("arms_warrior", "fury_2h_warrior"))
        self.assertEqual(arms["talentsString"], ARMS_TALENTS)
        for k in ("race", "consumables", "buffs", "dpsWarrior"):
            self.assertEqual(arms[k], fury[k], k)
        self.assertNotEqual(arms["rotation"], fury["rotation"])

    def test_protection_warrior_needs_shield_slam(self):
        from scryer.modules.sim.characters import has_talent
        specs = harness.load_specs()
        sd = specs["prot_warrior"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["one_hand"], ["shield"]))
        self.assertTrue({14, 15} <= set(sd["screen_slots"]))
        self.assertEqual(sd["default_metric"], "tps")
        self.assertEqual(sd["weights"]["unit"], {"Tps": 0, "Dps": 0, "Tmi": 2})     # Strength, Stamina
        # Both of upstream's tank builds have the talent; no damage build does.
        need = sd["character"]["talent"]
        for tank in (SHIELD_SLAM_TALENTS, SHIELD_SLAM_OFFENSIVE_TALENTS):
            self.assertTrue(has_talent(tank, need))
        for other in (FURY_TALENTS, FURY_2H_TALENTS, ARMS_TALENTS):
            self.assertFalse(has_talent(other, need))
        # The set toggle holds a full set for each kind of objective, with no piece in both.
        tank, dps = (sd["toggles"]["t05"]["on_pieces"][k] for k in ("tank", "dps"))
        self.assertEqual((len(tank), len(dps), set(tank) & set(dps)), (8, 8, set()))
        self.assertEqual(dps, specs["arms_warrior"]["toggles"]["t05"]["on_pieces"]["dps"])
        # The same fight and tank healing as the other tank spec.
        war, pal = (json.loads(harness.preset_path(k).read_text(encoding="utf-8")) for k in ("prot_warrior", "prot_paladin"))
        self.assertEqual(war["encounter"], pal["encounter"])
        self.assertEqual(war["raid"]["tanks"], pal["raid"]["tanks"])
        w, p = (x["raid"]["parties"][0]["players"][0] for x in (war, pal))
        self.assertEqual(w["talentsString"], SHIELD_SLAM_TALENTS)
        for k in ("healingModel", "inFrontOfTarget"):
            self.assertEqual(w[k], p[k], k)

    def test_subtlety_wields_a_weapon_in_each_hand(self):
        from scryer.modules.sim.characters import has_talent
        sd = harness.load_specs()["sub_rogue"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["one_hand"], ["one_hand"]))
        self.assertTrue({14, 15} <= set(sd["screen_slots"]))
        self.assertEqual(sd["enchant_options"][14], sd["enchant_options"][15])
        self.assertEqual(sd["weights"]["unit"], {"Tps": 14, "Dps": 14})     # attack power
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(DEATH_MARK_TALENTS, need))
        self.assertFalse(has_talent(DEATH_MARK_TALENTS[:-1] + "0", need))
        p = json.loads(harness.preset_path("sub_rogue").read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
        self.assertEqual(p["talentsString"], DEATH_MARK_TALENTS)
        # A stone and a poison on each hand, the poisons in the build's order.
        c = p["consumables"]
        self.assertEqual(c["mhImbueId"], c["ohImbueId"])
        self.assertEqual((c["mhWeaponImbueId"], c["ohWeaponImbueId"]), (8985, 8928))    # Deadly, Instant
        # The build's toggles are the rotation file's own defaults.
        flags = {v["name"]: v["value"].get("const", {}).get("val") for v in p["rotation"]["valueVariables"]}
        for name in ("Use Slice and Dice", "Use Backstab", "Use Expose Armor", "Start In Stealth"):
            self.assertEqual(flags[name], "false", name)

    def test_combat_plays_venom_with_slice_and_dice(self):
        from scryer.modules.sim.characters import has_talent
        sd = harness.load_specs()["combat_rogue"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["one_hand"], ["one_hand"]))
        self.assertTrue({14, 15} <= set(sd["screen_slots"]))
        self.assertEqual(sd["weights"]["unit"], {"Tps": 14, "Dps": 14})     # attack power
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(VENOM_TALENTS, need))
        self.assertFalse(has_talent(COMBAT_SS_TALENTS, need))
        p = json.loads(harness.preset_path("combat_rogue").read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
        self.assertEqual(p["talentsString"], VENOM_TALENTS)
        c = p["consumables"]
        self.assertEqual(c["mhImbueId"], c["ohImbueId"])
        self.assertEqual((c["mhWeaponImbueId"], c["ohWeaponImbueId"]), (8928, 8985))    # Instant, Deadly
        # Slice and Dice is off in the rotation file and on in the build.
        flags = {v["name"]: v["value"].get("const", {}).get("val") for v in p["rotation"]["valueVariables"]}
        self.assertEqual(sd["preset_vars"], {"Use Slice and Dice": True})
        self.assertEqual(flags["Use Slice and Dice"], "true")
        for name in ("Use Backstab", "Use Expose Armor", "Start In Stealth"):
            self.assertEqual(flags[name], "false", name)

    def test_mutilate_holds_two_daggers(self):
        from scryer.modules.sim.characters import has_talent
        sd = harness.load_specs()["mutilate_rogue"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["one_hand"], ["one_hand"]))
        self.assertEqual(sd["pool"]["weapon_types"], ["dagger"])
        self.assertTrue({14, 15} <= set(sd["screen_slots"]))
        self.assertEqual(sd["weights"]["unit"], {"Tps": 14, "Dps": 14})     # attack power
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(MUTILATE_TALENTS, need))
        self.assertFalse(has_talent(HEMO_SF_TALENTS, need))
        p = json.loads(harness.preset_path("mutilate_rogue").read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
        self.assertEqual(p["talentsString"], MUTILATE_TALENTS)
        c = p["consumables"]
        self.assertEqual((c["mhWeaponImbueId"], c["ohWeaponImbueId"]), (8928, 8985))    # Instant, Deadly
        flags = {v["name"]: v["value"].get("const", {}).get("val") for v in p["rotation"]["valueVariables"]}
        self.assertEqual(sd["preset_vars"], {"Use Slice and Dice": True})
        self.assertEqual(flags["Use Slice and Dice"], "true")
        for name in ("Use Backstab", "Use Expose Armor", "Start In Stealth"):
            self.assertEqual(flags[name], "false", name)

    def test_weapon_types_are_checked(self):
        from scryer.modules.sim import specs
        raw = {"label": "X", "preset": "x.json", "default_metric": "dps",
               "pool": {"phase": 1, "max_req_level": 60, "min_quality": 2, "min_ilvl": 45}}
        self.assertNotIn("weapon_types", specs.parse("x", raw)["pool"])
        for bad in (["knife"], [], "dagger"):
            raw["pool"]["weapon_types"] = bad
            with self.assertRaisesRegex(specs.SpecError, "pool.weapon_types takes a list of axe, dagger"):
                specs.parse("x", raw)

    def test_excluded_items_are_checked(self):
        from scryer.modules.sim import specs
        raw = {"label": "X", "preset": "x.json", "default_metric": "dps",
               "pool": {"phase": 1, "max_req_level": 60, "min_quality": 2, "min_ilvl": 45}}
        self.assertNotIn("exclude_items", specs.parse("x", raw)["pool"])
        for bad in (["Howling Hide"], 284262, [True]):
            raw["pool"]["exclude_items"] = bad
            with self.assertRaisesRegex(specs.SpecError, "pool.exclude_items takes a list of item ids"):
                specs.parse("x", raw)

    def test_rotation_variables_are_set_by_name(self):
        req = {"raid": {"parties": [{"players": [{"rotation": {"valueVariables": [
            {"name": "A", "value": {"const": {"val": "false"}}}, {"name": "B", "value": {"currentTime": {}}}]}}]}, {}]}}
        harness.set_rotation_vars(req, {"A": True, "B": "3s"})
        got = req["raid"]["parties"][0]["players"][0]["rotation"]["valueVariables"]
        self.assertEqual([v["value"] for v in got], [{"const": {"val": "true"}}, {"const": {"val": "3s"}}])
        with self.assertRaisesRegex(harness.SimError, "no variable 'C'; it has: A, B"):
            harness.set_rotation_vars(req, {"C": True})

    def test_roles_sharing_a_set_id_name_their_own_pieces(self):
        specs = harness.load_specs()
        for a, b in (("enh_shaman", "ele_shaman"), ("balance_druid", "feral_cat")):
            (x, y) = (specs[k]["toggles"]["t05"] for k in (a, b))
            self.assertEqual(x["set_id"], y["set_id"])
            self.assertFalse(set(x["on_pieces"]["dps"]) & set(y["on_pieces"]["dps"]))

    def test_the_cat_needs_blood_frenzy_and_its_opener(self):
        from scryer.modules.sim.characters import has_talent
        sd = harness.load_specs()["feral_cat"]
        self.assertEqual((sd["pool"]["main_hand"], sd["pool"]["off_hand"]), (["two_hand"], []))
        self.assertEqual(sd["weights"]["unit"], {"Tps": 0, "Dps": 0})       # Strength
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(CAT_TALENTS, need))
        for other in (CAT_HYBRID_TALENTS, BEAR_TALENTS):
            self.assertFalse(has_talent(other, need))
        p = json.loads(harness.preset_path("feral_cat").read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
        self.assertEqual(p["talentsString"], CAT_TALENTS)
        self.assertTrue(p["enableItemSwap"])
        self.assertEqual(p["itemSwap"]["items"][14]["id"], 9449)            # Manual Crowd Pummeler

    def test_the_mage_plays_arcane(self):
        from scryer.modules.sim.characters import has_talent
        from scryer.modules.sim.consts import STAT_NAMES
        sd = harness.load_specs()["arcane_mage"]
        self.assertTrue({"ArcaneSP", "FireSP", "Mana"} <= {STAT_NAMES[s] for s in sd["weights"]["stats"]})
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(ARCANE_TALENTS, need))
        self.assertFalse(has_talent("050205223101301531-5500003-003", need))
        p = json.loads(harness.preset_path("arcane_mage").read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
        self.assertEqual(p["talentsString"], ARCANE_TALENTS)
        self.assertEqual((p["consumables"]["mhImbueId"], p["consumables"]["mhWeaponImbueId"]), (20750, 277502))

    def test_arcane_fire_needs_heating_up(self):
        from scryer.modules.sim.characters import has_talent
        from scryer.modules.sim.consts import STAT_NAMES
        specs = harness.load_specs()
        sd = specs["arcane_fire_mage"]
        self.assertTrue({"ArcaneSP", "FireSP", "Mana"} <= {STAT_NAMES[s] for s in sd["weights"]["stats"]})
        need = sd["character"]["talent"]
        self.assertTrue(has_talent(ARCANE_FIRE_TALENTS, need))
        self.assertFalse(has_talent(ARCANE_TALENTS, need))
        # The build has Arcane Wrath too, so its spec has to come before arcane_mage.
        self.assertTrue(has_talent(ARCANE_FIRE_TALENTS, specs["arcane_mage"]["character"]["talent"]))
        self.assertLess(list(specs).index("arcane_fire_mage"), list(specs).index("arcane_mage"))
        fire, arcane = (json.loads(harness.preset_path(k).read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
                        for k in ("arcane_fire_mage", "arcane_mage"))
        self.assertEqual(fire["talentsString"], ARCANE_FIRE_TALENTS)
        for k in ("equipment", "consumables", "mage", "buffs"):
            self.assertEqual(fire[k], arcane[k], k)
        self.assertNotEqual(fire["rotation"], arcane["rotation"])

    def test_every_toggle_seeds_its_set(self):
        # Without on_pieces for the metric a set is only met one piece at a time.
        for spec, sd in harness.load_specs().items():
            for name, tog in sd["toggles"].items():
                variant = "tank" if sd["default_metric"] in ("dtps", "tmi") else "dps"
                self.assertEqual(len(tog["on_pieces"].get(variant) or []), 8, f"{spec} {name}")

    def test_a_capped_rating_is_weighed_below_the_cap(self):
        from scryer.modules.sim import weights as W
        r = {"w": {"AP": {"Dps": 0.25}, "Hit": {"Dps": 0.1}, "Exp": {"Dps": 1.3}}}
        asked = []

        def measure_at(stats, bonus):
            asked.append((list(stats), bonus))
            over = bonus["17"] > -80                    # 40 off still leaves this gear at the hit cap
            return {"w": {"Hit": {"Dps": 0.0 if over else 1.5}, "Exp": {"Dps": 1.4}},
                    "samples": {"Hit": 0 if over else 500, "Exp": 500}}
        w, raised = W.below_caps(r, [14, 17, 21], "Dps", measure_at)
        self.assertEqual(asked, [([17, 21], {"17": -40, "21": -40}), ([17], {"17": -80})])
        self.assertEqual((w["Hit"]["Dps"], w["Exp"]["Dps"], w["AP"]["Dps"]), (1.5, 1.3, 0.25))
        self.assertEqual(raised, ["Hit"])               # expertise is worth about the same there
        self.assertEqual(r["w"]["Hit"]["Dps"], 0.1)     # the gear's own weight stays
        # Nothing worth more below, or no such stat weighed: no second vector.
        r["w"]["Hit"]["Dps"] = 1.4
        self.assertEqual(W.below_caps(r, [14, 17, 21], "Dps", measure_at), (None, []))
        self.assertEqual(W.below_caps(r, [14], "Dps", measure_at), (None, []))

    def test_casters_mix_hands(self):
        from scryer.modules.sim.optimize import mixed_hands
        self.assertEqual(sorted(k for k, sd in harness.load_specs().items() if mixed_hands(sd)),
                         ["aff_warlock", "arcane_fire_mage", "arcane_mage", "balance_druid", "ele_shaman", "shadow_priest"])

    def test_shadow_priest_needs_mind_flay(self):
        from scryer.modules.sim.characters import has_talent
        sd = harness.load_specs()["shadow_priest"]
        need = sd["character"]["talent"]
        self.assertEqual(need["name"], "Mind Flay")
        self.assertTrue(has_talent(MIND_FLAY_TALENTS, need))
        self.assertFalse(has_talent("00530200103-3-50042200251312051", need))
        self.assertEqual(sd["weights"]["unit"], {"Tps": 5, "Dps": 5})       # spell damage

    def test_needed_talent(self):
        from scryer.modules.sim.characters import has_talent
        need = {"name": "Wrack", "tree": 1, "index": 17}
        self.assertTrue(has_talent(WRACK_TALENTS, need))
        self.assertFalse(has_talent("2550002013520105--0550205003", need))      # 16 digits
        self.assertFalse(has_talent("00000000000000000-5", need))
        self.assertTrue(has_talent("", need))           # none stored: the preset's apply
        self.assertTrue(has_talent("5", None))

    def test_bad_values_are_refused(self):
        from scryer.modules.sim import specs
        raw = {"label": "X", "preset": "x.json", "default_metric": "dps",
               "pool": {"phase": 1, "max_req_level": 60, "min_quality": 2, "min_ilvl": 1}}
        self.assertEqual(specs.parse("x", raw)["toggles"], {})
        for bad in ({"pool": {**raw["pool"], "main_hand": ["three_hand"]}},
                    {"optimizer": {"screen_slots": ["elbow"]}},
                    {"default_metric": "hps"},
                    {"character": {"class": "warlock", "talent": {"name": "Wrack", "tree": 1}}},
                    {"weights": {"stats": ["Luck"]}},
                    {"weights": {"weapons": ["trinket1"]}}):
            with self.assertRaises(specs.SpecError, msg=bad):
                specs.parse("x", {**raw, **bad})

    def test_weapons_weighed(self):
        got = {k: sd["weights"]["weapons"] for k, sd in harness.load_specs().items()}
        self.assertEqual({k: v for k, v in got.items() if v}, {
            "prot_paladin": [14], "ret_paladin": [14], "enh_shaman": [14], "feral_cat": [14],
            "fury_2h_warrior": [14], "arms_warrior": [14], "prot_warrior": [14],
            "fury_warrior": [14, 15], "sub_rogue": [14, 15], "combat_rogue": [14, 15],
            "mutilate_rogue": [14, 15],
            "sv_hunter": [14, 16], "mm_hunter": [16]})

    def test_toggles(self):
        from scryer.modules.sim import specs
        sd = harness.load_specs()["prot_paladin"]
        self.assertEqual(specs.toggles(sd), {"t05": True})
        self.assertEqual(specs.toggles(sd, {"t05": "off"}), {"t05": False})
        self.assertEqual(specs.toggles(sd, "t05=off"), {"t05": False})
        self.assertEqual(specs.off_sets(sd, {"t05": False}), {1673: "T0.5"})
        self.assertEqual(specs.off_sets(sd, {"t05": True}), {})
        self.assertEqual(specs.toggles_suffix({"t05": False}), "not05")
        with self.assertRaisesRegex(ValueError, "unknown set toggle 'tier9'"):
            specs.toggles(sd, {"tier9": "on"})
        with self.assertRaises(ValueError):
            specs.toggles(sd, "t05")
        # Records from before set toggles hold a bare t05 bool.
        self.assertEqual(specs.toggles_of({"t05": False}), {"t05": False})
        self.assertEqual(specs.toggles_of({"toggles": {"t05": True}, "t05": False}), {"t05": True})


class RulesTemplateTest(unittest.TestCase):
    def test_templates_need_a_race_and_load(self):
        from scryer.modules.sim.rules import Rules, RulesError
        for name in ("horde", "alliance"):
            data = json.loads((paths.RULES_TEMPLATES_DIR / f"{name}.json").read_text(encoding="utf-8"))
            self.assertEqual(data["faction"], name)
            self.assertIn("exclude_enemy_patterns", data)
            with self.assertRaisesRegex(RulesError, "race is required"):
                Rules(name, data)
            self.assertEqual(Rules(name, {**data, "race": "RaceHuman"}).race, "RaceHuman")

    def test_faction_is_required(self):
        from scryer.modules.sim.rules import Rules, RulesError
        with self.assertRaisesRegex(RulesError, "faction"):
            Rules("x", {"race": "RaceOrc"})

    def test_one_enemy_pattern_key(self):
        from scryer.modules.sim.rules import Rules, RulesError
        old = Rules("x", {"faction": "horde", "race": "RaceOrc", "exclude_alliance_patterns": ["Marshal"]})
        self.assertTrue(old._enemy_name("Marshal's Plate Boots"))
        start = Rules("x", {"faction": "alliance", "race": "RaceHuman",
                            "exclude_enemy_patterns": ["^Champion's"]})
        self.assertTrue(start._enemy_name("Champion's Plate Helm"))
        self.assertFalse(start._enemy_name("Knight-Champion's Plate Boots"))
        with self.assertRaisesRegex(RulesError, "exclude_enemy_patterns only"):
            Rules("x", {"faction": "horde", "race": "RaceOrc", "exclude_alliance_patterns": [],
                        "exclude_enemy_patterns": []})


CAST_LOG = """[-1.00] [ (#1)] Casting {ItemID: 50} (Cost = 0.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s) APL: prepull 1
[0.00] [ (#1)] Gained 30.000 rage from {SpellID: 9} (10.000 --> 40.000) of 100 total.
[0.00] [ (#1) - Cat] Casting {SpellID: 3} (Cost = 25.000, Cast Time = 0s, GCD = 1s, Effective Time = 0s) APL: priority 1
[0.50] [Target 1] Casting {OtherID: 3, Tag: 14} (Cost = 0.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s)
[1.00] [ (#1)] Casting {SpellID: 1, Tag: 1} (Cost = 0.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s) APL: priority 7
[1.20] [ (#1)] Casting {SpellID: 2} (Cost = 20.000, Cast Time = 490ms, GCD = 1.5s, Effective Time = 490ms) APL: priority 2 > group 2.1
[1.20] [ (#1)] Casting {SpellID: 4} (Cost = 0.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s)
[1.69] [ (#1)] Spent 20.000 rage from {SpellID: 2} (40.000 --> 20.000) of 100 total.
[2.00] [ (#1)] Spent 50.000 health from {SpellID: 4} (900.000 --> 850.000) of 900 total.
[2.10] [ (#1)] Casting {SpellID: 1} (Cost = 15.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s) APL: priority 7
[2.10] [ (#1)] Spent 15.000 rage from {SpellID: 1} (21.000 --> 6.000) of 100 total.
"""


class CastsTest(unittest.TestCase):
    """What each ability did, and one fight's casts, from invented sim output."""

    def setUp(self):
        from scryer.modules.sim import casts
        self.casts = casts
        db = SimpleNamespace(spells={1: "Strike", 2: "Slam"}, consumables={50: {"name": "Potion"}},
                             name=lambda i: f"item {i}")
        p = mock.patch.object(casts, "db", lambda: db)
        p.start()
        self.addCleanup(p.stop)

    def client(self, spell):
        return {3: "Claw", 4: "Spark"}.get(spell)

    def test_durations(self):
        for text, want in (("0s", 0), ("1.5s", 1.5), ("490ms", 0.49), ("434.782608ms", 0.434782608), ("1m2.5s", 62.5)):
            self.assertAlmostEqual(self.casts.seconds(text), want)

    def test_the_casts_of_a_log(self):
        got, main = self.casts.read_log(CAST_LOG, self.client)
        self.assertEqual(main, "rage")
        self.assertEqual([(c.at, c.name, c.queued, c.cost, c.have, c.entry) for c in got], [
            (-1, "Potion", False, 0, None, "prepull 1"), (1, "Strike", True, 0, 40, "priority 7"),
            (1.2, "Slam", False, 20, 40, "priority 2 > group 2.1"), (2.1, "Strike", False, 15, 20, "priority 7")])
        self.assertAlmostEqual(got[2].done, 1.69)
        text = self.casts.order_table(CAST_LOG, 1.5, self.client)
        self.assertIn("| 1.00 | Strike (queued) | 40 | 0 | priority 7 |", text)
        self.assertNotIn("2.10", text)
        self.assertIn("No cast", self.casts.order_table("", 5, self.client))

    def test_what_each_ability_did(self):
        out = {"Seconds": 120.0, "Actions": [
            {"Spell": 1, "Pressed": True, "Casts": 10, "Damage": 12000, "Threat": 24000},
            {"Spell": 1, "Tag": 2, "Casts": 10, "Damage": 0, "Threat": 1200},    # a part of it
            {"Spell": 4, "Passive": True, "Casts": 0, "Damage": 1200, "Threat": 1200},
            {"Spell": 3, "Pet": "Cat", "Casts": 20, "Damage": 2400, "Threat": 2400},
            {"Other": 3, "Tag": 14, "Casts": 40, "Damage": 6000, "Threat": 6000},
            {"Item": 50, "Pressed": True, "Casts": 0.5, "Damage": 0, "Threat": 0},
            {"Spell": 2, "Casts": 0.02, "Damage": 0, "Threat": 0}]}     # too rare for the logged fights to show
        self.assertEqual({x.name for x in self.casts.abilities(out, self.client) if x.casts is None}, {"Spark"})
        text = self.casts.abilities_table(out, "Tps", self.client)
        rows = [r for r in text.splitlines() if r.startswith("|")][2:]
        self.assertEqual(rows, ["| Strike | 5.0 | 100.0 | 55.6 | 210.0 | 77.8 |",
                                "| White hits | 20.0 | 50.0 | 27.8 | 50.0 | 18.5 |",
                                "| Claw (Cat) | 10.0 | 20.0 | 11.1 | 20.0 | – |",
                                "| Spark | – | 10.0 | 5.6 | 10.0 | 3.7 |"])

    def test_an_older_sim(self):
        self.assertIn("scryer sim build", self.casts.abilities_table({"Dps": 1}, "Dps", self.client))


class ModuleTest(TempRoot):
    def test_registers_the_manifest_tools(self):
        spec = registry.discover({}, ()).modules["sim"].spec
        self.assertEqual(spec.status, "active")
        self.assertEqual(spec.requires, ("characters",))
        cfg = SimpleNamespace(data_root=self.root, client=None)
        host = registry.ToolHost("sim", SimpleNamespace(config=cfg))
        old = paths._current
        sim_mod.register(host)
        self.addCleanup(setattr, paths, "_current", old)
        self.assertEqual(sorted(t.name for t in host.tools), sorted(spec.tools))
        writes = {t.name for t in host.tools if not t.read_only}
        self.assertEqual(writes, {"sim_optimize", "sim_upgrades", "sim_results_save"})
        self.assertEqual(paths.current().data_root, self.root)

    def test_simulated_evidence(self):
        self.assertIn("simulated", EVIDENCE)

    def test_unbuilt_sim_is_an_error_envelope(self):
        from scryer.modules.sim import api
        out = sim_mod.call(api.sim_gear, "preset")
        self.assertEqual(out["verified"], "unverified")
        self.assertIn("scryer sim build", out["data"]["error"])
        self.assertIn("--setup-toolchains", out["next_step"])
        self.assertEqual(out["source"], "wowsims/forever (not built)")

    def test_no_rules_profile_says_what_to_do(self):
        from scryer.modules.sim import api
        (self.p.rules / "test_rules.json").unlink()
        self.p.bin.mkdir(parents=True)
        self.p.bisrun.write_bytes(b"")      # built, as far as the rules check goes
        out = sim_mod.call(api.sim_gear, "preset")
        self.assertIn("No rules profiles", out["data"]["error"])
        self.assertIn("scryer sim rules new", out["data"]["error"])
        self.assertIn("rules new", out["next_step"])

    def test_rules_new_from_a_template(self):
        from scryer.modules.sim import api, rules
        text = api.rules_new("mine", "alliance", "RaceDwarf")     # unbuilt: race checked later
        self.assertIn("mine.json", text)
        r = rules.Rules("mine")
        self.assertEqual((r.faction, r.race), ("alliance", "RaceDwarf"))
        with self.assertRaisesRegex(rules.RulesError, "exists"):
            api.rules_new("mine", "alliance", "RaceDwarf")
        with self.assertRaisesRegex(rules.RulesError, "no template"):
            api.rules_new("other", "neutral", "RaceDwarf")
        with self.assertRaisesRegex(rules.RulesError, "profile name"):
            api.rules_new("../x", "horde", "RaceOrc")

    def test_unbuilt_comes_before_no_rules(self):
        # A new install has neither: it is told to build first.
        from scryer.modules.sim import api
        (self.p.rules / "test_rules.json").unlink()
        out = sim_mod.call(api.sim_gear, "preset")
        self.assertIn("scryer sim build", out["data"]["error"])

    def test_results_start_empty(self):
        from scryer.modules.sim import api
        self.assertEqual(api.results_list(), "no saved sim results")


class BuildHealthTest(TempRoot):
    """doctor's sim check on a temporary data_root (no build runs)."""

    def _built(self, **info):
        from scryer.modules.sim import build, pins
        self.p.bin.mkdir(parents=True)
        self.p.bisrun.write_bytes(b"")
        base = {"sim_sha": pins.SIM_PIN, "db_json_sha256": "ab" * 32,
                "bisrun_src_sha256": build.source_sha256()}
        self.p.build_info.write_text(json.dumps({**base, **info}), encoding="utf-8")

    def test_unbuilt_names_the_build_command(self):
        from scryer.modules.sim import build
        status, detail, data = build.health(self.p)
        self.assertEqual(status, "warn")
        self.assertIn("not built: run scryer sim build", detail)
        self.assertFalse(data["built"])

    def test_built_from_the_pin_is_ok(self):
        from scryer.modules.sim import build
        self._built()
        status, detail, data = build.health(self.p)
        self.assertEqual(status, "ok", detail)
        self.assertIn("(the pin), sim item db abababab", detail)

    def test_other_sha_is_stale(self):
        from scryer.modules.sim import build
        self._built(sim_sha="0" * 40)
        status, detail, _ = build.health(self.p)
        self.assertEqual(status, "warn")
        self.assertIn("built from 0000000000, the pin is", detail)

    def test_changed_harness_source_is_stale(self):
        from scryer.modules.sim import build
        self._built(bisrun_src_sha256="1" * 64)
        status, detail, _ = build.health(self.p)
        self.assertEqual(status, "warn")
        self.assertIn("the shipped harness source changed", detail)

    def test_changed_item_db_is_stale(self):
        from scryer.modules.sim import build
        self._built()
        self.p.db_json.parent.mkdir(parents=True)
        self.p.db_json.write_text("{}", encoding="utf-8")
        status, detail, _ = build.health(self.p)
        self.assertEqual(status, "warn")
        self.assertIn("the sim item db changed", detail)


class RunnerTest(TempRoot):
    def test_runner_gets_the_data_root_and_records_failure(self):
        # The runner is a separate, detached process: it finds the job only
        # through the data_root on its command line.
        jid = jobs.start("nope", {"objective": "tps"})
        deadline = time.time() + 60
        while time.time() < deadline:
            st = jobs.status(jid)
            if st["status"] not in ("starting", "running"):
                break
            time.sleep(0.5)
        self.assertEqual(st["status"], "failed", st)
        self.assertIn("unknown job kind", st["error"])
        self.assertIn(st["spawned_by"], ("breakaway", "wmi"))
        self.assertTrue((self.p.jobs / jid / "log.txt").is_file())

    @unittest.skipUnless(os.name == "nt", "Windows priority classes")
    def test_a_job_and_its_sims_run_below_normal_priority(self):
        show = ("import ctypes; k = ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype = ctypes.c_void_p; "
                "k.GetPriorityClass.argtypes = [ctypes.c_void_p]; print(k.GetPriorityClass(k.GetCurrentProcess()))")
        code = ("import subprocess, sys; from scryer.modules.sim import runner; runner.lower_priority(); "
                "print(subprocess.run([sys.executable, '-c', sys.argv[1]], capture_output=True, text=True, "
                "creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip())")
        r = subprocess.run([sys.executable, "-c", code, show], capture_output=True, text=True,
                           cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(r.stdout.strip(), str(0x4000), r.stderr)

    def test_an_upgrades_job_reads_back(self):
        from scryer.modules.sim import api
        d = self.p.jobs / "20260101-000000-upgrades-abcd"
        d.mkdir(parents=True)
        (d / "args.json").write_text(json.dumps({"kind": "upgrades", "objective": "tps",
                                                 "spec": "prot_paladin"}), encoding="utf-8")
        (d / "state.json").write_text(json.dumps({"status": "done", "phase": "done",
                                                  "created": 1.0, "finished": 2.0}), encoding="utf-8")
        (d / "result.json").write_text(json.dumps({"kind": "upgrades", "elapsed_s": 1.0,
                                                   "text": "upgrade rows", "rows": []}),
                                       encoding="utf-8")
        self.assertIn("upgrades tps", api.job_status(d.name))
        self.assertTrue(api.job_result(d.name).endswith("upgrade rows"))


@unittest.skipUnless(HAVE_DB, "no built sim in the user's data_root")
class SimDBTest(TempRoot):
    real_sim = True

    def setUp(self):
        super().setUp()
        from scryer.modules.sim.simdb import db
        self.db = db()

    def test_enchant_named_by_slot(self):
        # One effectId, three slots, three names.
        self.assertIn("Bracer", self.db.enchant_name(929, 5))
        self.assertIn("Boots", self.db.enchant_name(929, 9))
        self.assertIn("Shield", self.db.enchant_name(929, 15))
        # An off hand can hold a weapon, and a one-hander takes no 2H enchant.
        self.assertEqual(self.db.enchant_name(2563, 15, FLURRY_AXE), "Enchant Weapon - Strength")
        self.assertEqual(self.db.enchant_name(1897, 14, FLURRY_AXE), "Enchant Weapon - Superior Striking")
        self.assertEqual(self.db.enchant_name(1897, 14, STAFF), "Enchant 2H Weapon - Lesser Impact")

    def test_faction_vendor(self):
        self.assertIn("Mokvar", self.db.sources(GREATHELM, "horde"))
        self.assertNotIn("Deliana", self.db.sources(GREATHELM, "horde"))
        self.assertIn("Deliana", self.db.sources(GREATHELM, "alliance"))

    def test_templates_split_rank_sets_by_faction(self):
        # The db marks no faction on Premier rank gear: the templates go by name, for every class.
        from scryer.modules.sim.rules import Rules
        prefix = {"horde": ("Champion's ", "Warlord's "),
                  "alliance": ("Lieutenant Commander's ", "Field Marshal's ")}
        rules = {f: Rules(f, {**json.loads((paths.RULES_TEMPLATES_DIR / f"{f}.json").read_text(
            encoding="utf-8")), "race": "RaceHuman"}) for f in prefix}
        seen = {f: 0 for f in prefix}
        for it in self.db.items.values():
            for f, pre in prefix.items():
                if it["name"].startswith("Premier ") and (it.get("setName") or "").startswith(pre):
                    seen[f] += 1
                    enemy = "alliance" if f == "horde" else "horde"
                    self.assertTrue(rules[enemy]._enemy_name(it["name"]), (enemy, it["name"]))
                    self.assertFalse(rules[f]._enemy_name(it["name"]), (f, it["name"]))
        self.assertTrue(all(n > 100 for n in seen.values()), seen)

    def test_set_size_counts_a_piece_once(self):
        self.assertEqual(len(self.db.sets[2101]), 10)      # Wildstalker: two versions of four pieces
        self.assertEqual(self.db.set_size(2101), 6)
        self.assertEqual(self.db.set_size(2085), len(self.db.sets[2085]))
        self.assertEqual(self.db.set_size(0), 0)

    def test_resolve(self):
        self.assertEqual(self.db.resolve("Heart of the Scale"), HOTS)
        self.assertEqual(self.db.resolve(str(HOTS)), HOTS)
        with self.assertRaises(ValueError):
            self.db.resolve("no such item zzz")


@unittest.skipUnless(HAVE_DB, "no built sim in the user's data_root")
class RulesTest(TempRoot):
    real_sim = True

    def setUp(self):
        super().setUp()
        from scryer.modules.sim.rules import Rules
        from scryer.modules.sim.simdb import db
        self.r = Rules("test_rules")
        self.db = db()

    def cand(self, iid, suffix=0):
        from scryer.modules.sim.consts import ITEM_TYPE_SLOTS
        it = self.db.item(iid)
        return {"id": iid, "name": it["name"], "suffix": suffix,
                "slots": ITEM_TYPE_SLOTS.get(it.get("type"), [14]), "q": it["quality"],
                "ilvl": self.db.ilvl(iid), "setId": it.get("setId"),
                "src": self.db.source_tags(it), "armorType": it.get("armorType")}

    def test_exclusions(self):
        self.assertEqual(self.r.excluded_reason(self.cand(BAND)), "item blocklist")
        self.assertEqual(self.r.excluded_reason(self.cand(ELEMENTAL_FOCUS)), "item blocklist")
        self.assertEqual(self.r.excluded_reason(self.cand(SIGNET)), "limit category 710")
        self.assertEqual(self.r.excluded_reason(self.cand(FURY_VISOR)), "quest blocklist")
        self.assertEqual(self.r.excluded_reason(self.cand(GREATHELM), off={1673: "T0.5"}),
                         "T0.5 off")
        self.assertEqual(self.r.excluded_reason(self.cand(HOTS, suffix=5)), "random suffix")

    def test_allowed(self):
        for iid in (HOTS, ACA, GREATHELM):
            self.assertIsNone(self.r.excluded_reason(self.cand(iid), off={}), iid)

    def test_hash_is_stable(self):
        from scryer.modules.sim.rules import Rules
        self.assertEqual(Rules("test_rules").sha256, self.r.sha256)


@unittest.skipUnless(HAVE_DB, "no built sim in the user's data_root")
class LimitsTest(TempRoot):
    real_sim = True

    def limits(self, **extra):
        from scryer.modules.sim.optimize import Limits
        from scryer.modules.sim.rules import Rules
        return Limits(Rules("t", data={**TEST_RULES, **extra}))

    def test_unique_and_one_per_category(self):
        lim = self.limits()
        self.assertIsNotNone(lim.over([ACA, ACA]))        # not unique, but limit category 707
        self.assertIsNotNone(lim.over([ACA, WEAKNESS]))   # same limit category
        self.assertIsNotNone(lim.over([HOTS, HOTS]))      # unique
        self.assertIsNone(lim.over([HOTS, ACA]))
        self.assertIsNone(lim.over([None, ACA]))

    def test_category_counted_over_every_slot(self):
        # Artisan's Tier (708) pieces sit in shoulder, hands, legs and feet, not a pair.
        items = [None] * 17
        items[2], items[6] = (ARTISAN[0], 0), (ARTISAN[1], 0)
        one, two = self.limits(limit_quantity={"708": 1}), self.limits(limit_quantity={"708": 2})
        self.assertIsNotNone(one.over([ARTISAN[0], ARTISAN[1]]))
        self.assertIsNone(two.over([ARTISAN[0], ARTISAN[1]]))
        self.assertIsNotNone(two.placing(items, 8, ARTISAN[2]))   # a third piece
        self.assertIsNone(two.placing(items, 6, ARTISAN[2]))      # replaces the hands piece
        trimmed = two.trim([*items[:8], (ARTISAN[2], 0), *items[9:]], first=[8])
        self.assertEqual([s for s, it in enumerate(trimmed) if it], [2, 8])

    def test_quantity_defaults_to_the_db(self):
        from scryer.modules.sim.simdb import db
        self.assertEqual(self.limits().quantity(ARTISAN[0]), db().limit_quantity(ARTISAN[0]))
        self.assertEqual(self.limits().quantity(HOTS), 1)

    def test_bad_limit_quantity(self):
        from scryer.modules.sim.rules import RulesError
        for bad in ({"708": 0}, {"x": 1}, [708]):
            with self.assertRaises(RulesError):
                self.limits(limit_quantity=bad)


# A T0.5 prot set as (id, suffix) per slot, and its enchants.
T05_GEAR = [[226976, 0], [22403, 0], [226969, 0], [272411, 0], [226973, 0], [12936, 0],
            [226975, 0], [226971, 0], [226972, 0], [287033, 0], [22339, 0], [272406, 0],
            [272437, 0], [13164, 0], [22332, 0], [13375, 0], [23203, 0]]
T05_ENCH = {0: 2544, 8: 2544, 3: 7667, 4: 1891, 5: 7665, 6: 2613, 9: 1887, 14: 2504, 15: 7603}
# The shipped prot preset's talents, which the preset's own sims use.
PROT_TALENTS = json.loads((paths.PRESETS_DIR / "prot_paladin.json").read_text(encoding="utf-8"))[
    "raid"]["parties"][0]["players"][0]["talentsString"]
RUNED_RING = 862                                   # random suffix options 13002, 13003, ...


BLIGHT = 7959          # a two-handed polearm
HOWLING_HIDE = 284262  # back; its attack power debuff stacks with Demoralizing Shout in the sim only
SHIELD = 13375         # off hand of T05_GEAR
LIBRAM = 23203         # ranged of T05_GEAR


@unittest.skipUnless(HAVE_SIM, "no built sim in the user's data_root")
class TablesTest(TempRoot):
    """What a spec can equip and be, from the sim's own tables (bisrun tables)."""

    real_sim = True

    def setUp(self):
        super().setUp()
        from scryer.modules.sim import tables
        from scryer.modules.sim.simdb import db
        self.t, self.db = tables, db()

    def test_presets_name_their_class_and_spec(self):
        p = self.t.player("prot_paladin")
        self.assertEqual((p["className"], p["spec"], p["dualWield"]),
                         ("ClassPaladin", "SpecProtectionPaladin", False))
        self.assertEqual(self.t.player("ret_paladin")["spec"], "SpecRetributionPaladin")
        p = self.t.player("sv_hunter")
        self.assertEqual((p["className"], p["spec"], p["dualWield"]), ("ClassHunter", "SpecHunter", True))

    def test_slots_follow_the_class_and_the_spec_hands(self):
        fits = lambda iid, spec: self.t.slots_for(self.db.item(iid), spec)  # noqa: E731
        self.assertEqual(fits(BLIGHT, "ret_paladin"), [14])    # paladins wield polearms
        self.assertEqual(fits(BLIGHT, "prot_paladin"), [])     # prot fills one hand + shield
        self.assertEqual(fits(SHIELD, "prot_paladin"), [15])
        self.assertEqual(fits(SHIELD, "ret_paladin"), [])
        self.assertEqual(fits(LIBRAM, "ret_paladin"), [16])
        self.assertEqual(fits(HOTS, "prot_paladin"), [12, 13])
        self.assertEqual(fits(BLIGHT, "sv_hunter"), [14])
        self.assertEqual(fits(BOW, "sv_hunter"), [16])
        self.assertEqual(fits(BOW, "ret_paladin"), [])
        self.assertEqual(fits(22332, "sv_hunter"), [])         # the weave build holds a two-hander
        self.assertEqual(fits(LIBRAM, "sv_hunter"), [])
        self.assertEqual(fits(PREMIER_CHAIN_HEAD, "sv_hunter"), [0])
        self.assertEqual(fits(226976, "sv_hunter"), [])        # plate
        self.assertEqual(fits(FLURRY_AXE, "fury_warrior"), [14, 15])
        self.assertEqual([fits(i, "fury_warrior") for i in DALREND], [[14], [15]])
        self.assertEqual(fits(BLIGHT, "fury_warrior"), [])     # two-handed
        self.assertEqual(fits(SHIELD, "fury_warrior"), [])
        self.assertEqual(fits(BLIGHT, "fury_2h_warrior"), [14])
        self.assertEqual([fits(i, "fury_2h_warrior") for i in (*DALREND, FLURRY_AXE, SHIELD)], [[], [], [], []])
        self.assertEqual([fits(i, "arms_warrior") for i in (BLIGHT, FLURRY_AXE, SHIELD)], [[14], [], []])
        # The class can dual wield; the tank spec holds a shield.
        self.assertEqual([fits(i, "prot_warrior") for i in (FLURRY_AXE, *DALREND, SHIELD, BLIGHT)],
                         [[14], [14], [], [15], []])
        self.assertEqual([fits(i, "sub_rogue") for i in DALREND], [[14], [15]])
        self.assertEqual(fits(BLIGHT, "sub_rogue"), [])        # two-handed
        self.assertEqual(fits(226976, "sub_rogue"), [])        # plate
        self.assertEqual([fits(i, "combat_rogue") for i in DALREND], [[14], [15]])
        self.assertEqual(fits(BLIGHT, "combat_rogue"), [])     # two-handed
        # Mutilate needs a dagger in each hand; the class can still hold a sword.
        self.assertEqual(fits(FELSTRIKER, "mutilate_rogue"), [14, 15])
        self.assertEqual([fits(i, "mutilate_rogue") for i in DALREND], [[], []])
        self.assertEqual([self.t.slots_for(self.db.item(i), "mutilate_rogue", any_hands=True) for i in DALREND],
                         [[14], [15]])
        self.assertEqual(fits(BOW, "mutilate_rogue"), [16])

    def test_enchants_are_of_the_pools_phase(self):
        from scryer.modules.sim.consts import SLOT_ENCHANT_TYPE, SLOTS
        later = {}
        for name, sd in harness.load_specs().items():
            for slot, ids in sd["enchant_options"].items():
                for e in ids:       # one effectId can be a later glove enchant and a weapon enchant of this phase
                    on_slot = [x for x in self.db.enchants[e]
                               if SLOT_ENCHANT_TYPE[slot] in [x["type"], *(x.get("extraTypes") or [])]]
                    if not any(x.get("phase", 1) <= sd["pool"]["phase"] for x in on_slot):
                        later.setdefault(name, []).append((SLOTS[slot], e))
        self.assertEqual(later, {})

    def test_tank_pools_leave_howling_hide_out(self):
        from scryer.modules.sim import pool
        has = {k: HOWLING_HIDE in {c["id"] for c in pool.candidates(k)}
               for k in ("prot_paladin", "prot_warrior", "ret_paladin")}
        self.assertEqual(has, {"prot_paladin": False, "prot_warrior": False, "ret_paladin": True})

    def test_default_rules_suit_the_class(self):
        from scryer.modules.sim import api
        from scryer.modules.sim.rules import RulesError

        def put(name, **keys):
            (self.p.rules / f"{name}.json").write_text(
                json.dumps({"faction": "horde", "race": "RaceOrc", **keys}), encoding="utf-8")

        self.assertEqual(api.default_rules("ret_paladin"), "test_rules")
        # An Undead profile fits no hunter, a plate-only one no class without plate.
        put("z_plate", armor_slots_plate_only=True)
        with self.assertRaisesRegex(RulesError, "no rules profile suits sv_hunter.*rules new hunter_v1"):
            api.default_rules("sv_hunter")
        self.assertIn("sv_hunter (rules none", api._spec_line("sv_hunter", harness.load_specs()["sv_hunter"]))
        put("a_orc")
        self.assertEqual(api.default_rules("sv_hunter"), "a_orc")
        put("hunter_v1")
        self.assertEqual(api.default_rules("sv_hunter"), "hunter_v1")

    def test_race_must_fit_the_class(self):
        self.t.check_race("prot_paladin", "RaceUndead")
        with self.assertRaisesRegex(ValueError, "RaceOrc cannot be a Paladin"):
            self.t.check_race("prot_paladin", "RaceOrc")
        with self.assertRaisesRegex(ValueError, "unknown race"):
            self.t.check_race("prot_paladin", "RaceMurloc")

    def test_new_pairs_carry_a_note(self):
        from scryer.modules.sim import api
        self.assertIn("Undead paladins are valid in WoW Forever", api.race_label("RaceUndead", "prot_paladin"))
        self.assertEqual(api.race_label("RaceHuman", "prot_paladin"), "RaceHuman")

    def test_no_off_hand_beside_a_two_hander(self):
        from scryer.modules.sim.optimize import Limits
        from scryer.modules.sim.rules import Rules
        lim = Limits(Rules("t", data=TEST_RULES))
        items = [None] * 17
        items[14] = (BLIGHT, 0)
        self.assertIn("two-handed", lim.placing(items, 15, SHIELD))
        items[14], items[15] = None, (SHIELD, 0)
        self.assertIn("no off hand", lim.placing(items, 14, BLIGHT))
        self.assertIsNone(lim.placing(items, 14, 22332))       # a one-hander
        # A weapon goes in the hand it is made for: the sim would drop the other one.
        items[15] = None
        self.assertIn("main-hand item", lim.placing(items, 15, DALREND[0]))
        self.assertIn("off-hand item", lim.placing(items, 14, DALREND[1]))
        self.assertIn("two-hand item", lim.placing(items, 15, BLIGHT))
        self.assertIsNone(lim.placing(items, 15, FLURRY_AXE))


@unittest.skipUnless(HAVE_SIM, "no built sim in the user's data_root")
class HarnessTest(TempRoot):
    real_sim = True

    def test_siml_round_trip_and_header(self):
        from scryer.modules.sim.gear import Gear
        base = harness.preset_path("prot_paladin")
        g = Gear.from_preset(base)
        text = g.siml(base, header="test | header")
        lines = text.splitlines()
        self.assertEqual(lines[0], "siml 1")
        self.assertEqual(lines[1], "// test | header")   # // on line 2 is accepted; # is not
        self.assertEqual(Gear.from_siml(text, base).items, g.items)

    def test_every_preset_loads_strictly(self):
        for spec in harness.load_specs():
            o = harness.one({"name": "x", "statsOnly": True}, harness.preset_path(spec))
            self.assertEqual(o["Err"], "", spec)

    def test_preset_with_an_outdated_field_is_refused(self):
        # judgementOfTheCrusader was a bool before the sim made it a TristateEffect.
        data = json.loads(harness.preset_path("prot_paladin").read_text(encoding="utf-8"))
        data["raid"]["debuffs"]["judgementOfTheCrusader"] = True
        old = self.root / "old_prot.json"
        old.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(harness.SimError, "regenerate it with scryer sim preset"):
            harness.one({"name": "x", "statsOnly": True}, old)

    def test_compare_with_nothing_to_sim(self):
        from scryer.modules.sim import analysis, api
        from scryer.modules.sim.gear import Gear
        ctx = api.context("prot_paladin", "test_rules")
        g = Gear.from_preset(harness.preset_path("prot_paladin"))
        r = analysis.compare(ctx, g, 1, [g.items[1]], parse("tps"), iterations=100)
        self.assertEqual(r["rows"], [])
        self.assertEqual([x["why"] for x in r["skipped"]], ["already worn in neck"])

    def test_a_stone_fits_the_weapon(self):
        # The hunter preset's sharpening stone becomes a weightstone on a staff.
        from scryer.modules.sim.gear import Gear
        base = harness.preset_path("sv_hunter")
        player = json.loads(base.read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]
        staff = Gear.from_preset(base).with_slot(14, (STAFF, 0))
        dps = {}
        for name, imbue in (("sharp", 12404), ("blunt", 12643), ("none", 0)):
            o = harness.one(staff.job("x", iterations=200, seed=77,
                                      consumables={**player["consumables"], "mhImbueId": imbue}), base)
            self.assertEqual(o["Err"], "")
            dps[name] = o["Dps"]
        self.assertEqual(dps["sharp"], dps["blunt"])
        self.assertGreater(dps["sharp"], dps["none"])

    def test_presets_match_their_sources(self):
        # Regenerated from copies of upstream's spec files laid out as in data_root.
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp) / "build" / "presets"
            shutil.copytree(paths.PRESETS_DIR, build)
            for cls in ("paladin", "hunter", "warlock", "priest", "shaman", "warrior", "rogue",
                        "druid", "mage"):
                part = Path("ui") / "specs" / cls
                shutil.copytree(REAL.checkout / part, Path(tmp) / "vendor" / "forever" / part)
            for spec, sd in harness.load_specs().items():
                src = [s if (build / s).is_file() else f"../../vendor/forever/{s}" for s in _sources(sd)]
                r = subprocess.run([str(REAL.bisrun), "preset", *src], cwd=build,
                                   capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(r.returncode, 0, r.stderr)
                shipped = (paths.PRESETS_DIR / sd["preset"]).read_text(encoding="utf-8")
                made = harness.set_rotation_vars(json.loads(r.stdout), sd["preset_vars"])
                self.assertEqual(made, json.loads(shipped), spec)

    def test_a_build_replaces_only_what_it_states(self):
        def player(spec):
            req = json.loads(harness.preset_path(spec).read_text(encoding="utf-8"))
            return req, req["raid"]["parties"][0]["players"][0]
        (sv, a), (mm, b) = player("sv_hunter"), player("mm_hunter")
        for k in ("race", "profession1", "profession2", "buffs", "channelClipDelayMaxMs"):
            self.assertEqual(a[k], b[k], k)
        self.assertEqual(sv["encounter"], mm["encounter"])
        self.assertEqual(sv["raid"]["debuffs"], mm["raid"]["debuffs"])
        opts = b["hunter"]["options"]["classOptions"]
        self.assertEqual(opts["petType"], "Raptor")
        self.assertNotIn("petAttackSpeed", opts)        # the setup's, which the build leaves out

    def test_a_gear_file_is_read_strictly(self):
        src = paths.PRESETS_DIR / "shadow_priest.json"
        gear = json.loads(src.read_text(encoding="utf-8"))["raid"]["parties"][0]["players"][0]["equipment"]
        bad = self.root / "x.gear.json"
        for extra, code in (({}, 0), ({"gems": 1}, 1)):
            bad.write_text(json.dumps({**gear, **extra}), encoding="utf-8")
            r = subprocess.run([str(REAL.bisrun), "preset", str(paths.PRESETS_DIR / "warlock.siml"), str(bad)],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, code, r.stderr)
            if code:
                self.assertIn("gems", r.stderr)
            else:
                got = json.loads(r.stdout)["raid"]["parties"][0]["players"][0]["equipment"]
                self.assertEqual(got["items"][14]["id"], gear["items"][14]["id"])

    def test_bad_job_reports_error(self):
        o = harness.one({"name": "x", "tschool": "Nope", "statsOnly": True},
                        harness.preset_path("prot_paladin"))
        self.assertIn("unknown spell school", o["Err"])

    def test_target_run_reports_its_count_and_error(self):
        o = harness.one({"name": "x", "seed": 77, "iterations": 40000, "targetErrorPct": 0.5,
                         "targetMetric": "PrecisionMetricTps"}, harness.preset_path("prot_paladin"))
        self.assertEqual(o["Err"], "")
        self.assertGreater(o["Iterations"], 0)
        self.assertLessEqual(o["ErrorPct"], 0.5)

    def test_abilities_and_casts_of_every_spec(self):
        """The breakdown changes no result, adds up to it, and the log's lines read."""
        from scryer.modules.sim import casts
        job = {"name": "x", "seed": 77, "iterations": 400, "concurrent": True}
        for spec in harness.load_specs():
            with self.subTest(spec):
                base = harness.preset_path(spec)
                plain, o = harness.one(job, base), harness.one({**job, "actions": True, "castLog": True}, base)
                self.assertEqual(o["Err"], "")
                self.assertEqual([plain[k] for k in ("Dps", "Tps", "Dtps", "Tmi")], [o[k] for k in ("Dps", "Tps", "Dtps", "Tmi")])
                self.assertNotIn("Actions", plain)
                found = casts.abilities(o, lambda spell: None)
                self.assertAlmostEqual(sum(x.damage for x in found) / 60 / o["Dps"], 1, delta=0.02)
                self.assertAlmostEqual(sum(x.threat for x in found if not x.pet) / 60 / o["Tps"], 1, delta=0.02)
                order, main = casts.read_log(o["Log"], lambda spell: None)
                self.assertIn(main, casts.RESOURCES)
                self.assertGreater(len(order), 40)
                self.assertGreater(order[-1].at, 100)
                # What the log shows the rotation casting is what the breakdown counts as cast.
                counted = {x.name for x in found if x.casts is not None}
                self.assertEqual({c.name for c in order} - counted, set())

    def test_the_rotations_casts_are_not_counted_twice(self):
        from scryer.modules.sim import casts
        for spec, name, most in (("arcane_mage", "Arcane Missiles", 7), ("prot_paladin", "Judgement", 9)):
            o = harness.one({"name": "x", "seed": 77, "iterations": 400, "actions": True}, harness.preset_path(spec))
            got = {x.name: x.casts for x in casts.abilities(o, lambda spell: None)}
            self.assertTrue(3 < got[name] < most, (name, got[name]))

    def test_sim_gear_text(self):
        from scryer.modules.sim import api
        text = api.sim_gear("preset", "prot_warrior", iterations=200, rules="test_rules", cast_order=5)
        self.assertRegex(text, r"\| Shield Slam \| \d+\.\d \|")
        self.assertIn("to second 5**", text)
        self.assertRegex(text, r"\| -6\.00 \| Bloodrage \|")
        self.assertNotIn("Rotation entry", api.sim_gear("preset", "prot_warrior", iterations=200, rules="test_rules"))
        with self.assertRaisesRegex(ValueError, "seconds"):
            api.sim_gear("preset", "prot_warrior", cast_order=-1, rules="test_rules")

    def _bulk(self, candidates, **kw):
        from scryer.modules.sim.gear import Gear
        base = harness.preset_path("prot_paladin")
        g = Gear.from_preset(base)
        req = {"baseline": g.job("base"), "candidates": [c(g) for c in candidates],
               "metric": "PrecisionMetricTps", "rankToBaseline": True, "seed": 77, **kw}
        return harness.bulk(req, base), base

    def test_bulk_lanes_match_fixed_sims_and_pair_every_metric(self):
        swap = lambda g: g.with_slot(13, (HOTS, 0)).job("hots")
        same = lambda g: g.job("same")
        r, base = self._bulk([swap, same], iterations=1000)
        rows = {x["Name"]: x for x in r["Rows"]}
        b = r["Baseline"]
        self.assertEqual(b["Iterations"], 1000)
        # Lane 0 is the fixed sim at the same seed and count.
        o = harness.one({"name": "f", "seed": 77, "iterations": 1000}, base)
        self.assertAlmostEqual(b["Metrics"]["Tps"]["Mean"], o["Tps"], places=6)
        self.assertAlmostEqual(b["Metrics"]["Tmi"]["Mean"], o["Tmi"], places=6)
        # A lane identical to the baseline differs by nothing.
        self.assertEqual(rows["same"]["Metrics"]["Tps"]["Diff"], 0)
        self.assertEqual(rows["same"]["Metrics"]["Tps"]["DiffSe"], 0)
        # Over the same iterations, Δ is the difference of the means, for the
        # ranked metric (upstream's) and the others (bisrun's) alike.
        h = rows["hots"]
        self.assertEqual(h["Iterations"], 1000)
        for m in ("Tps", "Dps", "Dtps", "Tmi"):
            self.assertAlmostEqual(h["Metrics"][m]["Diff"],
                                   h["Metrics"][m]["Mean"] - b["Metrics"][m]["Mean"], places=6)
            self.assertGreater(h["Metrics"][m]["DiffSe"], 0)

    def test_bulk_rows_with_the_same_values_share_a_run(self):
        # Neither trinket gives a stat or an effect in the sim.
        item = lambda iid: lambda g: g.with_slot(12, (iid, 0)).job(str(iid))  # noqa: E731
        kw = dict(targetErrorPct=0.8, metric="PrecisionMetricDtps", rankToBaseline=False)
        r, _ = self._bulk([item(TWISTING_NETHER), item(MASTER_ANGLER), item(HOTS)], **kw)
        rows = {x["Name"]: x for x in r["Rows"]}
        a, b = rows[str(TWISTING_NETHER)], rows[str(MASTER_ANGLER)]
        self.assertEqual((a.get("SameAs"), b.get("SameAs")), (None, str(TWISTING_NETHER)))
        self.assertNotIn("SameAs", rows[str(HOTS)])
        self.assertEqual((a["Metrics"], a["Iterations"]), (b["Metrics"], b["Iterations"]))
        self.assertGreater(a["Iterations"], 1000)
        # The shared row reads as when it runs alone.
        alone, _ = self._bulk([item(MASTER_ANGLER), item(HOTS)], **kw)
        c = next(x for x in alone["Rows"] if x["Name"] == str(MASTER_ANGLER))
        self.assertEqual(c["Iterations"], b["Iterations"])
        self.assertEqual(c["Metrics"], b["Metrics"])

    def test_bulk_skips_a_candidate_that_cannot_build(self):
        bad = lambda g: {**g.job("bad"), "race": "RaceNope"}
        swap = lambda g: g.with_slot(13, (HOTS, 0)).job("hots")
        r, _ = self._bulk([bad, swap], targetErrorPct=0.5)
        self.assertEqual([s["Name"] for s in r["Skipped"]], ["bad"])
        self.assertEqual([x["Name"] for x in r["Rows"]], ["hots"])
        self.assertEqual(r["TargetErrorPct"], 0.5)

    def _weights(self, **kw):
        base = harness.preset_path("prot_paladin")
        req = {"job": {"race": "RaceUndead"}, "stats": [0, 5, 17], "epReference": 5, "seed": 11,
               "baseMetric": "PrecisionMetricTps", **kw}
        return harness.weights(req, base), base

    def test_weights_fixed_count_steps_and_baseline(self):
        r, base = self._weights(iterations=1000)
        rows = {x["Stat"]: x for x in r["Rows"]}
        # Str and SP both sides at ±10, half the count each; hit above only.
        self.assertEqual((rows[0]["StepLow"], rows[0]["StepHigh"], rows[0]["Samples"]), (-10, 10, 1000))
        self.assertNotIn("StepLow", rows[17])
        self.assertEqual(rows[17]["Samples"], 500)
        self.assertGreater(rows[0]["Weight"]["Tps"], 0)
        self.assertGreater(rows[5]["Weight"]["Tps"], 0)
        for m in ("Dps", "Hps", "Tps", "Dtps", "Tmi"):
            self.assertIn(m, rows[0]["Stdev"])
        # The baseline is the job's sim at the same seed and count.
        o = harness.one({"name": "f", "seed": 11, "iterations": 1000, "concurrent": True,
                         "race": "RaceUndead"}, base)
        self.assertEqual(r["Base"]["Iterations"], 1000)
        self.assertAlmostEqual(r["Base"]["Tps"], o["Tps"], places=6)

    def test_weights_target_meets_the_ep_ci(self):
        r, _ = self._weights(stats=[0, 1, 5], target={"epCi": 0.3, "maxMultiplier": 80,
                                                      "metrics": ["StatWeightsTargetMetricTps"]},
                             baseTargetPct=0.5)
        rows = {x["Stat"]: x for x in r["Rows"]}
        sp = rows[5]["Weight"]["Tps"]
        for s, row in rows.items():
            ci = 1.645 * row["Stdev"]["Tps"] / row["Samples"] ** 0.5 / abs(sp)
            self.assertLessEqual(ci, 0.3 + 1e-9, s)
        self.assertLessEqual(r["Base"]["ErrorPct"], 0.5)

    def test_weights_of_the_worn_weapon(self):
        # Prot wears a one-hander, a shield and a libram: one weapon.
        r, _ = self._weights(stats=[], weapons=[14, 15, 16], iterations=2000, noBase=True)
        self.assertNotIn("Base", r)
        self.assertEqual([x["Stat"] for x in r["Rows"]], [5])       # the unit stat alone
        self.assertEqual([x["Slot"] for x in r["Weapons"]], [14])
        w = r["Weapons"][0]
        self.assertGreater(w["AtSpeed"]["Weight"]["Tps"], 0)
        self.assertGreater(w["Hit"]["Weight"]["Tps"], 0)
        self.assertNotEqual(w["OtherSpeed"], w["Speed"])
        for m in ("Tps", "Dps"):
            self.assertAlmostEqual(w["AtSpeed"]["Weight"][m],
                                   w["Dps"]["Weight"][m] + w["Speed"] * w["Hit"]["Weight"][m], places=6)
            self.assertLess(w["AtSpeed"]["Stdev"][m], w["Dps"]["Stdev"][m])
        with self.assertRaisesRegex(harness.SimError, "item slot 12 holds no weapon"):
            self._weights(weapons=[12], iterations=100)
        r, _ = self._weights(iterations=100)
        self.assertFalse(r["Weapons"])

    def test_weapon_weights_per_hand(self):
        from scryer.modules.sim import api
        from scryer.modules.sim import weights as W
        from scryer.modules.sim.gear import Gear
        ctx = api.context("sv_hunter", "test_rules", "RaceOrc")
        g = Gear.from_preset(ctx.base)
        r = W.weapons(g, ctx.base, ctx.race, [14, 15, 16], 1, target=0.5, target_metrics=["Dps"])
        self.assertEqual(r["none"], ["off_hand"])
        self.assertEqual((r["target"], r["cap"]), (1.5, 5000))
        self.assertEqual([x["slot"] for x in r["hands"]], [14, 16])
        self.assertEqual(len(r["w"]), 8)
        self.assertIn("MH speed (s)", r["w"])
        self.assertIn("Ranged attacks per s", r["w"])
        # A tighter target than the default lifts the cap, up to the caller's.
        with mock.patch.object(harness, "weights", return_value={"Seconds": 0}) as run:
            r = W.weapons(g, ctx.base, ctx.race, [14], 1, target=0.05, target_metrics=["Dps"])
            self.assertEqual(run.call_args[0][0]["target"]["maxMultiplier"], 40)
            self.assertTrue(r["missing"])           # a bisrun from before the weapon weights
            W.weapons(g, ctx.base, ctx.race, [14], 1, target=0.05, cap_mult=6)
            self.assertEqual(run.call_args[0][0]["target"]["maxMultiplier"], 6)

    def test_weights_refuses_an_unknown_stat(self):
        with self.assertRaisesRegex(harness.SimError, "unknown stat index 999"):
            self._weights(stats=[999], iterations=100)

    def test_stat_weights_text(self):
        from scryer.modules.sim import api
        text = api.stat_weights("preset", ["tps"], rules="test_rules", target=0.5)
        self.assertIn("Target EP ±0.5 (90 %, in SP) on TPS", text)
        self.assertRegex(text, r"\| Str \| ±10 \| \d+ \| 0\.\d{3} ±")
        self.assertRegex(text, r"\| Hit \| \+10 \| ")
        self.assertIn("Worn weapons (main_hand ", text)
        self.assertIn("run to EP ±1.5 or 5000 iterations per side", text)
        self.assertRegex(text, r"\| MH DPS at [\d.]+ s \| ±5 DPS \| \d+ \| \d+\.\d{3} ±")
        self.assertRegex(text, r"\| MH damage per hit \| [\d.]+ → [\d.]+ s \| ")
        text = api.stat_weights("preset", ["tps"], rules="test_rules", iterations=100, method="two-seed")
        self.assertNotIn("Worn weapons", text)
        self.assertIn("Weapon weights: method='upstream' only", text)

    def test_upgrade_candidates_follow_the_rules(self):
        from scryer.modules.sim import analysis, api
        from scryer.modules.sim.gear import Gear
        from scryer.modules.sim.simdb import db
        ctx = api.context("prot_paladin", "test_rules")
        g = Gear([tuple(x) for x in T05_GEAR], T05_ENCH)
        tog = ctx.toggles(None)
        sets, n = analysis.upgrade_candidates(ctx, g, tog)
        self.assertGreater(len(sets), 100)
        self.assertGreaterEqual(len(sets), n)
        worn = {tuple(x) for x in T05_GEAR}
        for x in sets:
            key, s, items = x["key"], x["slot"], x["gear"].items
            self.assertNotIn(key, worn)
            self.assertEqual(items[s], key)
            self.assertTrue(ctx.allowed(ctx.bykey[key], tog), key)
            self.assertIsNone(ctx.limits.over([it[0] for it in items if it]), key)
            self.assertNotIn(key[0], (BAND, ELEMENTAL_FOCUS))      # exclude_item_ids
            self.assertNotEqual(db().limcat(key[0]), 710)            # exclude_limit_categories
            self.assertEqual(x["gear"].ench, g.ench)                 # the slot keeps its enchant
        # ACA (707) is worn in trinket1: Weakness Analyzer (707) can only replace it.
        self.assertEqual({x["slot"] for x in sets if x["key"][0] == WEAKNESS}, {12})
        only = analysis.upgrade_candidates(ctx, g, tog, slots={16})[0]
        self.assertTrue(only and all(x["slot"] == 16 for x in only))
        scholo = analysis.upgrade_candidates(ctx, g, tog, source="scholomance")[0]
        self.assertTrue(scholo)
        for x in scholo:
            self.assertIn("Scholomance", db().sources(x["key"][0], "horde", limit=99))

    def test_upgrade_candidates_under_a_two_hander(self):
        from scryer.modules.sim import analysis, api
        from scryer.modules.sim.gear import Gear
        from scryer.modules.sim.optimize import _two_hand
        ctx = api.context("ret_paladin", "test_rules")
        g = Gear.from_preset(ctx.base)
        self.assertTrue(_two_hand(g.items[14][0]))
        sets, _ = analysis.upgrade_candidates(ctx, g, ctx.toggles(None))
        hands = [x for x in sets if x["slot"] in (14, 15)]
        self.assertTrue(hands)
        for x in hands:
            self.assertEqual(x["slot"], 14)
            self.assertTrue(_two_hand(x["key"][0]))
            self.assertIsNone(x["gear"].items[15])

    def test_enchants_fit_the_item_in_the_slot(self):
        from scryer.modules.sim.simdb import db
        fits = db().enchant_fits
        self.assertTrue(fits(7662, 14, CHARGE))         # 2H Spellblasting
        self.assertFalse(fits(7662, 14, DAGGER))
        self.assertTrue(fits(2504, 14, CHARGE))         # Spell Power, any weapon
        self.assertTrue(fits(2504, 14, DAGGER))
        self.assertFalse(fits(2504, 15, TOME))
        self.assertTrue(fits(7659, 15, TOME))           # Off-Hand Superior Intellect
        self.assertFalse(fits(7659, 15, SHIELD))
        self.assertTrue(fits(664, 16, BOW))             # Sniper Scope
        self.assertFalse(fits(664, 16, LIBRAM))

    def test_every_spec_enchant_fits_something(self):
        from scryer.modules.sim import pool
        from scryer.modules.sim.simdb import db
        for spec, sd in harness.load_specs().items():
            items = pool.candidates(spec)
            for s, opts in sd["enchant_options"].items():
                for e in opts:
                    self.assertTrue(any(db().enchant_fits(e, int(s), c["id"]) for c in items
                                        if int(s) in c["slots"]), (spec, s, e))

    def test_mixed_hands_swap_as_a_pair(self):
        from scryer.modules.sim import analysis, api
        from scryer.modules.sim.gear import Gear
        from scryer.modules.sim.optimize import Optimizer, _two_hand
        from scryer.modules.sim.simdb import db
        ctx = api.context("aff_warlock", "test_rules", log=lambda m: None)
        opt = Optimizer(ctx, parse("dps"), ctx.toggles(None), log=lambda m: None)
        vec = [0.0] * 39
        vec[5] = 1.0                                    # spell damage
        staff = Gear.from_preset(ctx.base)
        staff.items[14] = (CHARGE, 0)
        pairs = opt.hand_swaps(staff, vec)
        self.assertEqual(len(pairs), 9)
        for g in pairs:
            self.assertFalse(_two_hand(g.items[14][0]))
            self.assertIsNotNone(g.items[15])
            for s in (14, 15):
                self.assertTrue(db().enchant_fits(g.ench[s], s, g.items[s][0]))
            self.assertIsNone(ctx.limits.over([it[0] for it in g.items if it]))
        back = opt.hand_swaps(pairs[0], vec)
        self.assertTrue(back)
        for g in back:
            self.assertTrue(_two_hand(g.items[14][0]))
            self.assertIsNone(g.items[15])
            self.assertNotIn(15, g.ench)
            self.assertEqual(g.ench[14], 7662)          # not the pair's Spell Power, which also fits
        sets, _ = analysis.upgrade_candidates(ctx, pairs[0], ctx.toggles(None), slots=[14])
        two_handers = [x["gear"] for x in sets if _two_hand(x["key"][0])]
        self.assertTrue(two_handers)
        self.assertEqual({g.ench[14] for g in two_handers}, {7662})
        # EP-greedy takes the kind with more EP in all, not the best main hand.
        two, one = opt.hands(staff, vec, True), opt.hands(staff, vec, False)
        g = opt.epgreedy(vec)
        self.assertEqual(_two_hand(g.items[14][0]), two[1] >= one[1])
        # A spec with one kind of hands never swaps.
        ret = api.context("ret_paladin", "test_rules", log=lambda m: None)
        self.assertEqual(Optimizer(ret, parse("dps"), {}, log=lambda m: None)
                         .hand_swaps(Gear.from_preset(ret.base), vec), [])

    def test_a_worn_weapon_can_change_hands(self):
        from scryer.modules.sim import api
        from scryer.modules.sim.optimize import Optimizer
        ctx = api.context("fury_warrior", "test_rules", race="RaceOrc", log=lambda m: None)
        opt = Optimizer(ctx, parse("dps"), ctx.toggles(None), log=lambda m: None)
        vec = [0.0] * 39
        vec[14] = 1.0                                   # attack power
        g = opt.epgreedy(vec)
        g.items[14], g.items[15] = (FLURRY_AXE, 0), (PERSUADER, 0)
        g = ctx.fit_ench(g)
        self.assertEqual((g.ench[14], g.ench[15]), (1900, 1900))
        # Every item gets a made-up score, so only the bookkeeping runs.
        opt.sim = lambda named, iters, seed, **kw: {n: {"Err": "", "Dps": 1.0} for n in named}
        screen = opt.run_screen(g, vec)
        self.assertIn((FLURRY_AXE, 0), screen[15])              # not unique: one in each hand
        self.assertNotIn((PERSUADER, 0), screen[14])            # unique, worn in the off hand
        self.assertNotIn((PERSUADER, 0), opt.cands_for(14, g, vec, 4))
        # The two halves of a weapon set are always tried, each in its own hand.
        for s, iid in zip((14, 15), DALREND):
            self.assertIn((iid, 0), opt.cands_for(s, g, vec, 4))
        g.items[15] = (DALREND[1], 0)
        self.assertIn((PERSUADER, 0), opt.cands_for(14, g, vec, 4))

    def test_the_worn_trinket_can_change_slots(self):
        from scryer.modules.sim import api
        from scryer.modules.sim.optimize import Optimizer
        ctx = api.context("shadow_priest", "test_rules", log=lambda m: None)
        opt = Optimizer(ctx, parse("dps"), ctx.toggles(None), log=lambda m: None)
        vec = [0.0] * 39
        vec[5] = 1.0                                    # spell damage
        g = opt.epgreedy(vec)
        worn = g.items[13]
        self.assertIsNotNone(worn)
        self.assertFalse(ctx.fits(g.items, 12, worn[0]))
        # Every trinket gets a made-up score, so only the screen's bookkeeping runs.
        opt.sim = lambda named, iters, seed, **kw: {n: {"Err": "", "Dps": 1.0} for n in named}
        screen = opt.run_screen(g, vec)
        self.assertNotIn(worn, screen[12])
        self.assertIn(worn, opt.unscreened[12])
        self.assertNotIn(worn, opt.cands_for(12, g, vec, 4))
        g.items[13] = None                              # the climb gave the other slot another trinket
        self.assertIn(worn, opt.cands_for(12, g, vec, 4))

    def test_the_screen_reruns_the_best_of_each_kind(self):
        from scryer.modules.sim import api
        from scryer.modules.sim.gear import Gear
        from scryer.modules.sim.optimize import Optimizer, _two_hand
        ctx = api.context("shadow_priest", "test_rules", log=lambda m: None)
        opt = Optimizer(ctx, parse("dps"), ctx.toggles(None), log=lambda m: None)
        vec = [0.0] * 39
        vec[5] = 1.0                                    # spell damage
        ran = {}

        def sim(named, iters, seed, **kw):
            # Made-up scores: the item id, two-handers far below every one-hander.
            ran.setdefault(iters, []).extend(named)
            ids = {n: int(n.split("|")[1]) for n in named}
            return {n: {"Err": "", "Dps": i - (1e6 if _two_hand(i) else 0), "DpsSd": 0.0} for n, i in ids.items()}
        opt.sim = sim
        screen = opt.run_screen(opt.epgreedy(vec), vec)
        self.assertEqual(sorted(ran), [200, 1000])      # a fifth, then the budget's count
        self.assertLess(len(ran[1000]), len(ran[200]))
        for two in (True, False):
            kind = [k[0] for k in screen[14] if _two_hand(k[0]) == two]
            every = sorted((int(n.split("|")[1]) for n in ran[200]
                            if n.startswith("s14|") and _two_hand(int(n.split("|")[1])) == two), reverse=True)
            self.assertEqual(sorted(kind, reverse=True), every[:15])
        # An item within noise of the last one kept runs again too.
        named = {f"s12|{i}|0": Gear() for i in range(1, 41)}
        meta = {n: (12, (int(n.split("|")[1]), 0)) for n in named}
        opt.sim = lambda named, iters, seed, **kw: {
            n: {"Err": "", "Dps": float(n.split("|")[1]), "DpsSd": 20.0} for n in named}
        self.assertEqual(len(opt.first_cut(named, meta, 200)), 17)      # +-2 at 200 iterations

    def test_the_climb_tries_hit_below_the_cap(self):
        from scryer.modules.sim import api
        from scryer.modules.sim.optimize import Optimizer
        ctx = api.context("enh_shaman", "test_rules", race="RaceOrc", log=lambda m: None)
        opt = Optimizer(ctx, parse("dps"), ctx.toggles(None), log=lambda m: None)
        vec = [0.0] * 39
        vec[14] = 1.0                                   # attack power; hit measured at the cap
        g = opt.epgreedy(vec)
        before = opt.cands_for(2, g, vec, 4)
        opt.low_vec = [*vec]
        opt.low_vec[17] = 50.0
        after = opt.cands_for(2, g, vec, 4)
        hit = lambda keys: max((ctx.cand(k)["st"][17] for k in keys), default=0)
        self.assertTrue(set(before) <= set(after))
        self.assertGreater(hit(after), hit(before))

    def test_upgrades_text(self):
        from scryer.modules.sim import api
        text = api.upgrades("preset", "tps", slots=["finger1"], source="Scholomance", top_n=3,
                            rules="test_rules", target=0.5, background=False)
        self.assertIn("single-change upgrades on TPS", text)
        self.assertRegex(text, r"\| 1 \| .+ \| finger1 \| ")
        self.assertIn("Ranked by the sim's own Batch rule", text)

    def _saved_result(self, rules, gear=T05_GEAR):
        from scryer.modules.sim import results
        from scryer.modules.sim.gear import Gear
        g = Gear([tuple(x) for x in gear], T05_ENCH)
        r = {**g.to_json(), "objective": "tps", "toggles": {"t05": True}, "rules": rules.name,
             "rules_sha256": rules.sha256, "budget": "quick", "race": "RaceUndead",
             "eval": {"Dps": 1.0, "Tps": 2.0, "Dtps": 3.0, "Tmi": 4.0, "Cod": 0.0}, "final": []}
        common = {"spec": "prot_paladin", "sim_sha": harness.build_info().get("sim_sha"),
                  "db_json_sha256": None, "budget": "quick", "race": "RaceUndead",
                  "encounter": "boss", "rules_profile": rules.name, "rules_sha256": rules.sha256}
        return results.write("2026-01-01_test", "test", {"tps_t05": r},
                             harness.preset_path("prot_paladin"), common)

    def test_rebase_refuses_wider_rules(self):
        # An old profile stricter than the current one means the current one
        # widens: a saved optimum may no longer be optimal, so no re-stamp.
        from scryer.modules.sim import api, results
        from scryer.modules.sim.rules import Rules
        stricter = dict(TEST_RULES, exclude_item_ids=TEST_RULES["exclude_item_ids"] + [ACA])
        old = Rules("test_rules", stricter)
        fid = self._saved_result(old)
        ctx = api.context("prot_paladin", "test_rules")
        with self.assertRaisesRegex(results.ResultError, "allows items the old one did not"):
            results.rebase_rules(fid, ctx, stricter)
        self.assertEqual(results.load(fid)[0]["rules_sha256"], old.sha256)

    def test_rebase_refuses_a_raised_limit_quantity(self):
        # A higher count lets sets wear more of a category: a wider search space.
        from scryer.modules.sim import api, results
        from scryer.modules.sim.rules import Rules
        fid = self._saved_result(Rules("test_rules"))
        ctx = api.context("prot_paladin", "test_rules")
        wider = SimpleNamespace(rules=Rules("test_rules", dict(TEST_RULES, limit_quantity={"707": 2})),
                                pool=ctx.pool, cand=ctx.cand, sd=ctx.sd, toggles=ctx.toggles)
        with self.assertRaisesRegex(results.ResultError, "more items of limit categories 707"):
            results.rebase_rules(fid, wider, TEST_RULES)

    def test_rebase_refuses_a_set_over_a_lowered_limit_quantity(self):
        # Saved under a count of 2 with both 707 trinkets; the current profile allows 1.
        from scryer.modules.sim import api, results
        from scryer.modules.sim.rules import Rules
        two = dict(TEST_RULES, limit_quantity={"707": 2})
        gear = [list(x) for x in T05_GEAR]
        gear[12], gear[13] = [ACA, 0], [WEAKNESS, 0]
        fid = self._saved_result(Rules("test_rules", two), gear)
        ctx = api.context("prot_paladin", "test_rules")
        with self.assertRaisesRegex(results.ResultError, "limit category 707"):
            results.rebase_rules(fid, ctx, two)

    def test_staleness(self):
        from scryer.modules.sim import results
        meta = {"sim_sha": "0000000000", "db_json_sha256": "x", "rules_profile": "test_rules",
                "rules_sha256": "y"}
        self.assertEqual(len(results.staleness(meta)), 3)

    def test_saved_result_reads_back(self):
        from scryer.modules.sim import api
        from scryer.modules.sim.rules import Rules
        fid = self._saved_result(Rules("test_rules"))
        self.assertIn(fid, api.results_list())
        self.assertIn("Soulforge Greathelm", api.results_get(f"{fid}/tps_t05"))


@unittest.skipUnless(HAVE_SIM, "no built sim in the user's data_root")
class CompareTest(TempRoot):
    """What sim_compare and close-calls put against the worn gear."""

    real_sim = True
    _ctx = None     # made once: its pool takes a while

    def setUp(self):
        super().setUp()
        from scryer.modules.sim import analysis, api
        from scryer.modules.sim.gear import Gear
        self.a = analysis
        cls = CompareTest
        cls._ctx = cls._ctx or api.context("aff_warlock", "test_rules", log=lambda m: None)
        self.ctx = cls._ctx
        self.addCleanup(self.ctx.__dict__.pop, "run", None)
        self.staff = Gear.from_preset(self.ctx.base)
        self.staff.items[14] = (CHARGE, 0)

    def score_by_id(self, value):
        """Made-up sims: value(item ids of the job) is a set's DPS."""
        self.ctx.run = lambda jobs, **kw: {j["name"]: {"Err": "", "Dps": float(value({i["id"] for i in j["items"]}))}
                                           for j in jobs}

    def test_what_a_class_cannot_wear(self):
        from scryer.modules.sim.simdb import db
        from scryer.modules.sim.tables import cannot_wear
        why = lambda iid, spec, slot: cannot_wear(db().item(iid), spec, slot)
        self.assertEqual(why(GREATHELM, "aff_warlock", 0), "a Warlock cannot wear it")
        self.assertEqual(why(HOTS, "aff_warlock", 0), "it goes in trinket1 or trinket2")
        self.assertEqual(why(PREMIER_CHAIN_HEAD, "enh_shaman", 0), "a Shaman cannot wear it")
        self.assertIsNone(why(PREMIER_CHAIN_HEAD, "mm_hunter", 0))
        # The spec's pool holds two-handers only; the class can still try a shield.
        self.assertIsNone(why(SHIELD, "ret_paladin", 15))
        g, reason = self.a.placed(self.ctx, self.staff, 0, (GREATHELM, 0))
        self.assertEqual((g, reason), (None, "a Warlock cannot wear it"))

    def test_hands_change_as_a_whole(self):
        from scryer.modules.sim.simdb import db
        pair, why = self.a.placed(self.ctx, self.staff, 14, ((DAGGER, 0), (TOME, 0)))
        self.assertIsNone(why)
        self.assertEqual(pair.items[14:16], [(DAGGER, 0), (TOME, 0)])
        for s in (14, 15):
            self.assertTrue(db().enchant_fits(pair.ench[s], s, pair.items[s][0]))
        back, why = self.a.placed(self.ctx, pair, 14, (CHARGE, 0))
        self.assertIsNone(why)
        self.assertEqual((back.items[14:16], back.ench.get(15)), ([(CHARGE, 0), None], None))
        self.assertEqual(back.ench[14], self.ctx.default_ench(back)[14])
        for alt, slot, text in ((((CHARGE, 0), (TOME, 0)), 14, "no off hand goes with it"),
                                ((TOME, 0), 15, "compare in main_hand"),
                                (((DAGGER, 0), (SHIELD, 0)), 14, "a Warlock cannot wear it"),
                                ((TOME, 0), 14, "it goes in off_hand")):
            g, why = self.a.placed(self.ctx, self.staff, slot, alt)
            self.assertIsNone(g)
            self.assertIn(text, why)

    def test_new_hands_enchant_no_other_slot(self):
        from scryer.modules.sim.optimize import _two_hand
        pair, _ = self.a.placed(self.ctx, self.staff, 14, ((DAGGER, 0), (TOME, 0)))
        self.assertIn(0, pair.ench)
        del pair.ench[0]                                # a character with no head enchant
        sets, _ = self.a.upgrade_candidates(self.ctx, pair, self.ctx.toggles(None), slots=[14])
        two = [x["gear"] for x in sets if _two_hand(x["key"][0])]
        self.assertTrue(two)
        for g in [*two, self.a.placed(self.ctx, pair, 14, (CHARGE, 0))[0]]:
            self.assertNotIn(0, g.ench)
            self.assertIn(14, g.ench)
        del pair.ench[14], pair.ench[15]                # nor one on its weapons
        self.assertNotIn(14, self.a.placed(self.ctx, pair, 14, (CHARGE, 0))[0].ench)

    def test_a_one_hander_gets_an_off_hand(self):
        obj, tog = parse("dps"), self.ctx.toggles(None)
        other = next(c["id"] for c in self.ctx.pool if 15 in c["slots"] and c["id"] != TOME)
        self.score_by_id(lambda ids: 9 * (TOME in ids) + 5 * (other in ids))
        pair = lambda *a, **k: self.a.with_off_hands(self.ctx, self.staff, a, obj, tog, **k)
        staff, named = (STAFF, 0), ((DAGGER, 0), (other, 0))
        self.assertEqual(pair((DAGGER, 0), staff, named, offs=[(other, 0), (TOME, 0)]),
                         [((DAGGER, 0), (TOME, 0)), staff, named])
        self.assertEqual(pair((DAGGER, 0), offs=[]), [(DAGGER, 0)])
        # Beside a worn off hand a one-hander takes the main hand alone.
        worn, _ = self.a.placed(self.ctx, self.staff, 14, named)
        self.assertEqual(self.a.with_off_hands(self.ctx, worn, [(DAGGER, 0)], obj, tog), [(DAGGER, 0)])

    def test_the_best_weapons_of_both_kinds(self):
        from scryer.modules.sim.optimize import _two_hand
        self.score_by_id(lambda ids: sum(ids) % 1009)
        obj, tog = parse("dps"), self.ctx.toggles(None)
        pair, _ = self.a.placed(self.ctx, self.staff, 14, ((DAGGER, 0), (TOME, 0)))
        for g, offs in ((self.staff, 3), (pair, 0)):
            alts = self.a.top_candidates(self.ctx, g, 14, 3, obj, tog)
            self.assertEqual(sum(_two_hand(self.a.halves(x)[0][0]) for x in alts), 3)
            self.assertEqual((len(alts), sum(self.a.halves(x)[1] is not None for x in alts)), (6, offs))

    def test_a_hit_item_is_a_candidate_at_the_cap(self):
        obj, tog = parse("dps"), self.ctx.toggles(None)
        at_cap = [0.0] * 39
        at_cap[5] = 1.0                                 # spell damage; hit is worth nothing at the cap
        below = [*at_cap]
        below[17] = 50.0
        one, two = (self.a.top_candidates(self.ctx, self.staff, 1, 4, obj, tog, v)
                    for v in ([at_cap], [at_cap, below]))
        hit = lambda keys: max(self.ctx.cand(k)["st"][17] for k in keys)
        self.assertEqual(two[:4], one)
        self.assertGreater(hit(two), hit(one))
        self.assertLessEqual(len(two), 8)

    def test_compare_text(self):
        from scryer.modules.sim import api
        text = api.compare_items("preset", "main_hand", [f"{DAGGER} + {TOME}", str(STAFF), str(FLURRY_AXE)],
                                 iterations=100, spec="aff_warlock", rules="test_rules")
        self.assertRegex(text, rf"\| Witchblade \+ Book of the Dead \| {DAGGER} \+ {TOME} \| ")
        self.assertIn("Not simmed: Flurry Axe (a Warlock cannot wear it)", text)
        self.assertIn("simmed as a pair with an off hand", text)
        with self.assertRaisesRegex(ValueError, "for the slot main_hand"):
            api.compare_items("preset", "head", [f"{DAGGER} + {TOME}"], spec="aff_warlock", rules="test_rules")

    def test_only_the_best_rows_are_kept(self):
        alts = [(c["id"], c["suffix"]) for c in self.ctx.pool if 1 in c["slots"]][:4]
        r = self.a.compare(self.ctx, self.staff, 1, alts, parse("dps"), iterations=100, keep=2)
        self.assertEqual((len(r["rows"]), r["simmed"] + len(r["skipped"])), (2, 4))
        self.assertGreaterEqual(r["rows"][0]["delta"], r["rows"][1]["delta"])


@unittest.skipUnless(HAVE_SIM, "no built sim in the user's data_root")
class FinishTest(TempRoot):
    """The optimizer's finishing pass, on made-up scores: no fight is simmed."""

    real_sim = True
    ctx = None      # made once: its pool takes a while

    def _finisher(self, value, metric="dps"):
        """(optimizer, EP-greedy set, items simmed so far) with made-up results:
        value(item ids) is a set's mean, in the sims and in the Batch ranking."""
        from scryer.modules.sim import api
        from scryer.modules.sim.optimize import Optimizer
        ctx = FinishTest.ctx = FinishTest.ctx or api.context("arcane_mage", "test_rules", log=lambda m: None)
        opt = Optimizer(ctx, parse(metric), ctx.toggles(None), log=lambda m: None)
        vec = [0.0] * 39
        vec[5] = 1.0                                    # spell damage
        ran = []

        def score(job):
            ran.append(job["name"])
            return value({i["id"] for i in job["items"]})

        def run(jobs, **kw):
            return {j["name"]: {"Err": "", **dict.fromkeys(("Dps", "Tps", "Dtps", "Tmi"), score(j))} for j in jobs}

        def bulk(baseline, candidates, metric, **kw):
            base = score(baseline)
            rows = [{"Name": j["name"], "Metrics": {metric: {"Diff": score(j) - base, "DiffSe": 1.0}}}
                    for j in candidates]
            sign = 1 if metric in ("Dtps", "Tmi") else -1
            return {"Baseline": {"Metrics": {metric: {"Mean": base}}},
                    "Rows": sorted(rows, key=lambda r: sign * r["Metrics"][metric]["Diff"])[:1]}
        ctx.run, ctx.bulk = run, bulk
        return opt, opt.epgreedy(vec), vec, ran

    def test_the_finish_takes_two_swaps_that_only_gain_together(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        head, hands = (opt.cands_for(s, g, vec, 4)[1][0] for s in (0, 7))
        worn = {it[0] for it in g.items if it} | {head, hands}
        for metric, sign in (("dps", 1), ("dtps", -1)):
            def value(ids):
                both = {head, hands} <= ids
                return 1000 + sign * ((6 if both else -2 * len({head, hands} & ids)) - 5 * len(ids - worn))
            opt, g, vec, _ = self._finisher(value, metric)
            done = opt.finish(g, vec, "ep")
            self.assertEqual((done.items[0][0], done.items[7][0]), (head, hands), metric)
            self.assertEqual([s for s in range(17) if done.items[s] != g.items[s]], [0, 7], metric)
            self.assertIsNone(opt.ctx.limits.over([it[0] for it in done.items if it]))

    def test_the_finish_keeps_a_set_nothing_is_clearly_ahead_of(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        head = opt.cands_for(0, g, vec, 4)[1][0]
        worn = {it[0] for it in g.items if it} | {head}
        # +1.9 at a standard error of 1.0 is not clear; every other swap loses.
        opt, g, vec, _ = self._finisher(lambda ids: 1000 + 1.9 * (head in ids) - 5 * len(ids - worn))
        self.assertEqual(opt.finish(g, vec, "ep"), g)

    def test_the_finish_tells_items_with_one_name_apart(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        a, b = (opt.cands_for(0, g, vec, 4)[i] for i in (1, 2))
        worn = {it[0] for it in g.items if it} | {a[0], b[0]}
        from scryer.modules.sim.gear import Gear
        with mock.patch.object(Gear, "item_label", lambda g, s: "one name"):
            for best, other in ((a, b), (b, a)):
                opt, g, vec, _ = self._finisher(lambda ids: 1000 + 9 * (best[0] in ids) + 4 * (other[0] in ids)
                                                - 5 * len(ids - worn))
                self.assertEqual(opt.finish(g, vec, "ep").items[0], best)

    def test_the_finish_tries_the_other_sets_items(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        other = g.copy()
        rare = [c for c in opt.allowed_in(4) if (c["id"], c["suffix"]) not in opt.cands_for(4, g, vec, 8)
                and (c["id"], c["suffix"]) != g.items[4] and opt.ctx.fits(g.items, 4, c["id"])][-1]
        other.items[4] = (rare["id"], rare["suffix"])
        opt, g, vec, _ = self._finisher(lambda ids: 1000 + 9 * (rare["id"] in ids))
        self.assertEqual(opt.finish(g, vec, "ep"), g)
        self.assertEqual(opt.finish(g, vec, "ep", [other]).items[4], other.items[4])

    def _set_pair(self, opt, g, vec):
        """(set id, slots, piece ids) of a set with one bonus pair g wears none of."""
        for sid, by_slot in self._pieces(opt, vec).items():
            slots = [s for s in by_slot if s < 10]
            if len(slots) > 1 and all(not it or opt.ctx.cand(it).get("setId") != sid for it in g.items):
                return sid, slots[:2], [by_slot[s][0][0] for s in slots[:2]]
        self.fail("no set to try")

    def _pieces(self, opt, vec):
        out = {}
        for s in range(17):
            for _, c in opt.best_suffix_by_id(s, vec).values():
                if c.get("setId"):
                    out.setdefault(c["setId"], {}).setdefault(s, []).append((c["id"], c["suffix"]))
        return out

    def _bonus_finisher(self, value, counts, metric="dps"):
        """_finisher whose sim gives every set the bonuses `counts`, and whose
        ranking to a coarse target has too large an error for a small gain."""
        opt, g, vec, ran = self._finisher(value, metric)
        run, bulk, targets = opt.ctx.run, opt.ctx.bulk, []

        def with_sets(jobs, **kw):
            r = run(jobs)
            for j in jobs:
                if j.get("statsOnly"):
                    r[j["name"]]["Sets"] = [f"A Set ({n}pc)" for n in counts if n <= len(j["items"])]
            return r

        def ranked(baseline, candidates, metric, *, target, **kw):
            r = bulk(baseline, candidates, metric)
            targets.append(target)
            for row in r["Rows"]:
                row["Metrics"][metric]["DiffSe"] = 14.0 * target if metric == "Dps" else 1.0
            return r
        opt.ctx.run, opt.ctx.bulk = with_sets, ranked
        return opt, g, vec, targets

    def test_the_finish_takes_a_set_bonus_whose_pieces_lose_alone(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        sid, slots, pair = self._set_pair(opt, g, vec)
        worn = {it[0] for it in g.items if it}
        # +3.4 together, far below every other swap alone: never among the best single swaps.
        for metric, sign in (("dps", 1), ("dtps", -1)):
            def value(ids):
                return 1000 + sign * (3.4 if set(pair) <= ids else 0 if ids == worn else -20 - len(ids & set(pair)))
            opt, g, vec, targets = self._bonus_finisher(value, (2,), metric)
            done = opt.finish(g, vec, "ep")
            self.assertEqual({done.items[s][0] for s in slots}, set(pair), metric)
            self.assertEqual([s for s in range(17) if done.items[s] != g.items[s]], sorted(slots), metric)
            if metric == "dps":
                self.assertEqual(targets[:2], [0.2, 0.1])       # the bonus pairs run finer
        # No bonus at two pieces: the pair is not offered.
        for counts, offered in (((2,), True), ((3,), False)):
            opt, g, vec, _ = self._bonus_finisher(value, counts)
            self.assertEqual(any(set(pair) <= {it[0] for it in t.items if it}
                                 for _, t in opt.bonus_moves(g, vec)), offered, counts)

    def test_bonus_pairs_count_the_pieces_worn(self):
        opt, g, vec, _ = self._bonus_finisher(lambda ids: 0.0, (3,))
        sid, by_slot = next((i, p) for i, p in self._pieces(opt, vec).items()
                            if len([s for s in p if s < 10]) > 3 and i in opt.set_bonuses(vec))
        keys = opt.set_bonuses(vec)[sid][1]
        slots = [s for s in keys if s < 10]
        one = g.with_slot(slots[0], keys[slots[0]][0])
        pieces = lambda t: sum(opt.ctx.cand(it).get("setId") == sid for it in t.items if it)  # noqa: E731
        moves = [t for _, t in opt.bonus_moves(one, vec) if pieces(t) > 1]
        self.assertTrue(moves)
        for t in moves:
            self.assertEqual(pieces(t), 3)
            self.assertEqual(t.items[slots[0]], one.items[slots[0]])
            self.assertIsNone(opt.ctx.limits.over([it[0] for it in t.items if it]))

    def test_seeds_with_one_set_are_finished_once(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        low = g.copy()
        low.items[0] = opt.cands_for(0, g, vec, 4)[0]
        done, asked = g.with_slot(4, None), []
        opt.finish = lambda g, vec, label, others: asked.append((label, len(others))) or done
        opt.b = {**opt.b, "finish_seeds": 1}
        r = opt.finish_best({"a": (g, 5.0), "b": (low, 4.0), "c": (g, 5.0)}, vec)
        self.assertEqual(asked, [("a", 1)])
        self.assertEqual({n: x[0] for n, x in r.items()}, {"a": done, "b": low, "c": done})

    def test_a_set_with_its_rings_swapped_is_not_finished_again(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        g = g.with_slot(11, next(k for k in opt.cands_for(11, g, vec, 8) if k != g.items[10]))
        swapped = g.copy()
        swapped.items[10], swapped.items[11] = g.items[11], g.items[10]
        swapped.ench = {{10: 11, 11: 10}.get(s, s): e for s, e in g.ench.items()}
        self.assertNotEqual(swapped.key(), g.key())
        for keep, rounds in ((60, 1), (0, 2)):
            asked = []
            opt.b = {**opt.b, "finish_seeds": 2, "finish_keep": keep}
            opt.best_moves = lambda g, vec, others: asked.append(g) or []
            opt.best_bonus_moves = lambda g, vec: []
            opt.finish_best({"a": (g, 5.0), "b": (swapped, 4.0)}, vec)
            self.assertEqual(len(asked), rounds, keep)

    def test_later_rounds_try_the_kept_and_the_new_swaps(self):
        opt, g, vec, _ = self._finisher(lambda ids: 0.0)
        a, b, c, d = [({0}, g.with_slot(0, k)) for k in opt.cands_for(0, g, vec, 8)[:4]]
        good = {a[1].items[0][0]: 5.0, b[1].items[0][0]: 9.0}
        opt, g, vec, _ = self._finisher(lambda ids: sum(v for i, v in good.items() if i in ids))
        opt.b = {**opt.b, "finish_keep": 1}
        self.assertEqual(opt.shortlist("swap", [a, b]), [b])
        self.assertEqual(opt.shortlist("swap", [a, b, c]), [b])
        self.assertEqual(opt.shortlist("swap", [a, c, d]), [d])         # a and c were tried and not kept
        self.assertEqual(opt.shortlist("bonus", [a]), [a])              # counted by kind
        opt.b = {**opt.b, "finish_keep": 0}
        self.assertEqual(opt.shortlist("swap", [a, b, c]), [a, b, c])

    def test_damage_taken_runs_on_the_ranking_without_a_health_floor(self):
        for metric, budget, target in (("dtps", 60, 0.35), ("tmi", 60, 1.0), ("dtps", 0, None),
                                       ("dtps_min_hp:5000", 60, None)):
            opt, g, vec, _ = self._finisher(lambda ids: 1000.0 + 5 * len(ids), metric)
            bulk, targets = opt.ctx.bulk, []
            opt.ctx.bulk = lambda *a, target, **kw: targets.append(target) or bulk(*a)
            opt.b = {**opt.b, "finish_keep": budget}
            won = opt.best_ahead(g, {"less": g.with_slot(0, None)})
            self.assertEqual(targets, [target] if target else [], (metric, budget))
            if not opt.obj.min_hp:
                self.assertEqual(won[0], "less")

    def test_a_set_is_simmed_once_per_count_and_seed(self):
        opt, g, vec, ran = self._finisher(lambda ids: float(len(ids)))
        r = opt.sim({"x": g, "y": g.copy()}, 100, 1)
        self.assertEqual((ran, r["x"]), (["x"], r["y"]))
        opt.sim({"z": g}, 100, 1)
        self.assertEqual(len(ran), 1)
        opt.sim({"z": g}, 200, 1), opt.sim({"z": g}, 100, 2), opt.sim({"z": g.with_slot(0, None)}, 100, 1)
        self.assertEqual(len(ran), 4)


def _export(name, items, cls="paladin", spec="protection", talents="", race="Undead"):
    return {"class": cls, "flavor": "forever", "id": f"Player-1-{name}", "level": 60,
            "name": name, "realm": "Forever", "race": race, "spec": spec, "talents": talents,
            "professions": [], "gear": {"items": items}, "version": "test"}


def _t05_items():
    return [{"id": i, "enchant": T05_ENCH.get(s, 0), "random_suffix": sfx}
            for s, (i, sfx) in enumerate(T05_GEAR)]


@unittest.skipUnless(HAVE_DB, "no built sim in the user's data_root")
class CharacterTest(TempRoot):
    """gear='character:<name>': profiles in the temporary data_root."""

    real_sim = True

    def setUp(self):
        super().setUp()
        from scryer.modules import characters
        from scryer.modules.sim import characters as C
        self.C = C
        self.S = characters.store
        self.store = characters.store_for(self.root)

    def put(self, d, bags=None):
        p = self.S.profile_from_export(d, saved_at=1764600000, origin="test")
        self.store.put(p)
        if bags is not None:
            self.store.import_text(json.dumps({"items": bags}), d["name"])
        return self.store.find(d["name"])

    def test_gear_mapping_drops_what_the_sim_lacks(self):
        items = _t05_items()
        items[1] = {"id": 999999901}                                  # not in the sim's db
        items[3] = dict(items[3], enchant=999999)                     # unknown enchant
        items[10] = {"id": RUNED_RING, "random_suffix": -13002}       # suffix sign flipped
        items[11] = {"id": RUNED_RING, "random_suffix": 77}           # not an option
        g, notes = self.C.gear(self.put(_export("Ser Vale", items)))
        self.assertIsNone(g.items[1])
        self.assertNotIn(3, g.ench)
        self.assertEqual(g.items[10], (RUNED_RING, 13002))
        self.assertEqual(g.items[11], (RUNED_RING, 0))
        self.assertEqual(g.items[0], (226976, 0))
        self.assertEqual(g.ench[0], 2544)
        self.assertEqual(len(notes), 3, notes)

    def test_spec_race_and_talents(self):
        from scryer.modules.sim import api
        self.put(_export("Ser Vale", _t05_items(), talents=PROT_TALENTS))
        spec, race, talents, p = api.character_setup("character:ser vale")
        self.assertEqual((spec, race, talents), ("prot_paladin", "RaceUndead", PROT_TALENTS))
        # Another spec of the same class keeps the preset's talents.
        spec, _, talents, _ = api.character_setup("character:ser vale", spec="ret_paladin")
        self.assertEqual((spec, talents), ("ret_paladin", None))
        # A given race wins over the profile's.
        self.assertEqual(api.character_setup("character:ser vale", race="RaceHuman")[1], "RaceHuman")
        # Other gear arguments pass through.
        self.assertEqual(api.character_setup("preset", "ret_paladin"), ("ret_paladin", None, None, None))

    def test_spec_from_the_talents(self):
        from scryer.modules.sim import api
        self.put(_export("Ada Quill", [], cls="hunter", spec="survival", race="Orc"))
        self.assertEqual(api.character_setup("character:ada quill")[:2], ("sv_hunter", "RaceOrc"))
        self.put(_export("Cy Longshot", [], cls="hunter", spec="marksman", race="Orc"))
        self.assertEqual(api.character_setup("character:cy longshot")[:2], ("mm_hunter", "RaceOrc"))
        self.put(_export("Vex Ashen", [], cls="warlock", spec="affliction", race="Undead", talents=WRACK_TALENTS))
        self.assertEqual(api.character_setup("character:vex ashen")[:3],
                         ("aff_warlock", "RaceUndead", WRACK_TALENTS))
        self.put(_export("Mal Dusk", [], cls="warlock", spec="affliction", race="Undead",
                         talents="2550002013520105--0550205003"))
        with self.assertRaisesRegex(ValueError, "no local sim spec for affliction warlock.*with Wrack"):
            api.character_setup("character:mal dusk")
        # Named outright, the gear sims on the preset's talents.
        self.assertEqual(api.character_setup("character:mal dusk", spec="aff_warlock")[2], None)
        self.put(_export("Ko Stormhide", [], cls="shaman", spec="enhancement", race="Tauren"))
        self.assertEqual(api.character_setup("character:ko stormhide")[:2], ("enh_shaman", "RaceTauren"))
        self.put(_export("Io Wane", [], cls="priest", spec="shadow", race="Troll", talents=MIND_FLAY_TALENTS))
        self.assertEqual(api.character_setup("character:io wane")[:3],
                         ("shadow_priest", "RaceTroll", MIND_FLAY_TALENTS))
        self.put(_export("Una Steelgrip", [], cls="warrior", spec="fury", race="Orc", talents=FURY_TALENTS))
        self.assertEqual(api.character_setup("character:una steelgrip")[:3],
                         ("fury_warrior", "RaceOrc", FURY_TALENTS))
        self.put(_export("Bram Holt", [], cls="warrior", spec="fury", race="Human", talents=FURY_2H_TALENTS))
        self.assertEqual(api.character_setup("character:bram holt")[:3],
                         ("fury_2h_warrior", "RaceHuman", FURY_2H_TALENTS))
        # Neither weapon specialization.
        self.put(_export("Odo Marsh", [], cls="warrior", spec="fury", race="Human",
                         talents="30303213002-050500350122110231"))
        with self.assertRaisesRegex(ValueError, "no local sim spec for fury warrior.*Two-Handed Weapon Specialization"):
            api.character_setup("character:odo marsh")
        self.put(_export("Hale Brandt", [], cls="warrior", spec="arms", race="Orc", talents=ARMS_TALENTS))
        self.assertEqual(api.character_setup("character:hale brandt")[:3],
                         ("arms_warrior", "RaceOrc", ARMS_TALENTS))
        self.put(_export("Wyn Torrel", [], cls="warrior", spec="arms", race="Orc",
                         talents=ARMS_TALENTS.replace("5201-", "5200-")))
        with self.assertRaisesRegex(ValueError, "no local sim spec for arms warrior.*Mortal Strike"):
            api.character_setup("character:wyn torrel")
        for name, talents in (("Gerta Voss", SHIELD_SLAM_TALENTS), ("Tomas Reyk", SHIELD_SLAM_OFFENSIVE_TALENTS)):
            self.put(_export(name, [], cls="warrior", spec="protection", race="Orc", talents=talents))
            self.assertEqual(api.character_setup(f"character:{name.lower()}")[:3],
                             ("prot_warrior", "RaceOrc", talents))
        self.put(_export("Lene Harrow", [], cls="warrior", spec="protection", race="Orc",
                         talents=SHIELD_SLAM_TALENTS[:-1] + "0"))
        with self.assertRaisesRegex(ValueError, "no local sim spec for protection warrior.*Shield Slam"):
            api.character_setup("character:lene harrow")
        self.put(_export("Nix Shade", [], cls="rogue", spec="subtlety", race="Undead", talents=DEATH_MARK_TALENTS))
        self.assertEqual(api.character_setup("character:nix shade")[:3],
                         ("sub_rogue", "RaceUndead", DEATH_MARK_TALENTS))
        self.put(_export("Fen Cutter", [], cls="rogue", spec="subtlety", race="Human",
                         talents=DEATH_MARK_TALENTS[:-1] + "0"))
        with self.assertRaisesRegex(ValueError, "no local sim spec for subtlety rogue.*Death Mark"):
            api.character_setup("character:fen cutter")
        self.put(_export("Ada Quill", [], cls="rogue", spec="combat", race="Human", talents=VENOM_TALENTS))
        self.assertEqual(api.character_setup("character:ada quill")[:3],
                         ("combat_rogue", "RaceHuman", VENOM_TALENTS))
        self.put(_export("Rook Dane", [], cls="rogue", spec="combat", race="Human", talents=COMBAT_SS_TALENTS))
        with self.assertRaisesRegex(ValueError, "no local sim spec for combat rogue.*Venom"):
            api.character_setup("character:rook dane")
        self.put(_export("Mir Vane", [], cls="rogue", spec="assassination", race="Human", talents=MUTILATE_TALENTS))
        self.assertEqual(api.character_setup("character:mir vane")[:3],
                         ("mutilate_rogue", "RaceHuman", MUTILATE_TALENTS))
        self.put(_export("Tess Marlow", [], cls="rogue", spec="assassination", race="Human", talents=HEMO_SF_TALENTS))
        with self.assertRaisesRegex(ValueError, "no local sim spec for assassination rogue.*Mutilate"):
            api.character_setup("character:tess marlow")
        self.put(_export("Zul Ember", [], cls="shaman", spec="elemental", race="Troll", talents=ELEMENTAL_TALENTS))
        self.assertEqual(api.character_setup("character:zul ember")[:3],
                         ("ele_shaman", "RaceTroll", ELEMENTAL_TALENTS))
        self.put(_export("Fern Hollow", [], cls="druid", spec="balance", race="Tauren", talents=BALANCE_TALENTS))
        self.assertEqual(api.character_setup("character:fern hollow")[:3],
                         ("balance_druid", "RaceTauren", BALANCE_TALENTS))
        self.put(_export("Tuft Longpaw", [], cls="druid", spec="feral", race="Tauren", talents=CAT_TALENTS))
        self.assertEqual(api.character_setup("character:tuft longpaw")[:3],
                         ("feral_cat", "RaceTauren", CAT_TALENTS))
        self.put(_export("Gruff Ironhide", [], cls="druid", spec="feral", race="Tauren", talents=CAT_HYBRID_TALENTS))
        with self.assertRaisesRegex(ValueError, "no local sim spec for feral druid.*Blood Frenzy"):
            api.character_setup("character:gruff ironhide")
        self.put(_export("Lys Rune", [], cls="mage", spec="arcane", race="Undead", talents=ARCANE_TALENTS))
        self.assertEqual(api.character_setup("character:lys rune")[:3],
                         ("arcane_mage", "RaceUndead", ARCANE_TALENTS))
        self.put(_export("Cass Embry", [], cls="mage", spec="arcane", race="Undead", talents=ARCANE_FIRE_TALENTS))
        self.assertEqual(api.character_setup("character:cass embry")[:3],
                         ("arcane_fire_mage", "RaceUndead", ARCANE_FIRE_TALENTS))
        # Neither Heating Up nor Arcane Wrath.
        self.put(_export("Orin Pale", [], cls="mage", spec="arcane", race="Undead",
                         talents="050205223101301531-5500003-003"))
        with self.assertRaisesRegex(ValueError, "no local sim spec for arcane mage.*Heating Up"):
            api.character_setup("character:orin pale")
        self.put(_export("Bo Fletch", [], cls="hunter", spec="beast_mastery", race="Orc"))
        with self.assertRaisesRegex(ValueError, "no local sim spec for beast_mastery hunter"):
            api.character_setup("character:bo fletch")

    def test_unsupported_class_and_spec(self):
        from scryer.modules.sim import api
        self.put(_export("Ada Quill", [], cls="priest", spec="holy", race="Undead"))
        with self.assertRaisesRegex(ValueError, "no local sim spec for holy priest"):
            api.character_setup("character:ada quill")
        with self.assertRaisesRegex(ValueError, "is a priest; spec prot_paladin sims a paladin"):
            api.character_setup("character:ada quill", spec="prot_paladin")

    def test_owned_items_fit_the_slot(self):
        bags = [{"id": 13164}, {"id": 226976}, {"id": 999999901}, {"id": 13164}]
        p = self.put(_export("Ser Vale", _t05_items()), bags=bags)
        self.assertEqual(self.C.owned(p, 12, "prot_paladin"), ([(13164, 0)], [999999901]))  # trinket, once
        self.assertEqual(self.C.owned(p, 0, "prot_paladin")[0], [(226976, 0)])              # helm
        self.assertEqual(self.C.owned(p, 1, "prot_paladin")[0], [])

    def test_owned_items_include_the_bank(self):
        p = self.put(_export("Ser Vale", _t05_items()))
        self.store.put({"bank": {"items": [{"id": 13164, "enchant": 0, "random_suffix": 0}],
                                 "containers": [], "other": 0},
                        "sections": {"bank": {"saved_at": 1764600001, "origin": "test"}}},
                       key=p["key"])
        p = self.store.find("Ser Vale")
        self.assertEqual(self.C.owned(p, 12, "prot_paladin"), ([(13164, 0)], []))
        self.assertIn("bank", self.C.owned_source(p))

    @unittest.skipUnless(HAVE_SIM, "no built sim in the user's data_root")
    def test_character_sims_like_the_same_set(self):
        # The character wears the set with the preset's talents, so the same
        # seed gives the same numbers as the set given as .gear.siml.
        from scryer.modules.sim import api
        from scryer.modules.sim.gear import Gear
        self.put(_export("Ser Vale", _t05_items(), talents=PROT_TALENTS))
        siml = Gear([tuple(x) for x in T05_GEAR], T05_ENCH).siml(harness.preset_path("prot_paladin"))
        a = api.sim_gear("character:ser vale", iterations=300, rules="test_rules")
        b = api.sim_gear(siml, race="RaceUndead", iterations=300, rules="test_rules")
        line = lambda t: next(x for x in t.splitlines() if "TPS" in x)  # noqa: E731
        self.assertEqual(line(a), line(b))
        self.assertIn("talents " + PROT_TALENTS, a)
        self.assertIn("character Ser Vale", a)


if __name__ == "__main__":
    unittest.main()
