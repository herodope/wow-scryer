"""characters module: the SavedVariables parser, reading both addons' saved
data, the store (GUID keys, sections, sync, history, migration, lookup,
import), the ScryerSnapshot addon install, the tool envelopes and the module's
registration. Characters, GUIDs and talent trees are invented."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scryer.core import registry

_reg = registry.discover({}, ())
SPEC = _reg.modules["characters"].spec
mod = registry.import_module_code(SPEC)
S = mod.store

# Invented paladin talent trees in the sim's layout: three trees of
# TraitDefinition IDs, in the sim's talent order.
TREES = [[101, 102, 103], [201, 202], [301, 302, 303]]


def write_trees(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "paladin.json").write_text(json.dumps(
        [{"talents": [{"definitionId": d} for d in tree]} for tree in TREES]), encoding="utf-8")
    return folder

GUID = "Player-1-0001"
KEY = S.slug(GUID)   # player_1_0001


def export(name="Ser Vale", realm="", cls="paladin", spec="protection", level=60,
           items=None, talents="-05305-5", race="Undead", guid=GUID):
    if items is None:
        items = [{"id": 1001, "enchant": 1503}, None, {"id": 1003, "random_suffix": -15}]
    return {"class": cls, "flavor": "forever", "gear": {"items": items}, "id": guid,
            "level": level, "name": name, "professions": [{"level": 300, "name": "Mining"}],
            "race": race, "realm": realm, "spec": spec, "talents": talents, "unit": "player",
            "version": "v3.2.21"}


def lua_str(s: str) -> str:
    """A string as WoW writes it into SavedVariables."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def to_lua(v) -> str:
    """A value in WoW's SavedVariables layout ([key] = value, one per line)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return lua_str(v)
    if isinstance(v, list):
        return "{\n" + "".join(f"{to_lua(x)}, -- [{i}]\n" for i, x in enumerate(v, 1)) + "}"
    rows = []
    for k, x in v.items():
        key = f"[{k}]" if isinstance(k, int) else f"[{lua_str(k)}]"
        rows.append(f"{key} = {to_lua(x)},\n")
    return "{\n" + "".join(rows) + "}"


def saved_file(entries, profile="Default") -> str:
    """A WowSimsExporter.lua the way WoW writes it. entries: (entry name, timestamp, export)."""
    rows = []
    for i, (n, ts, d) in enumerate(entries, 1):
        # The exporter's JSON encoder escapes "/" as "\/".
        data = json.dumps(d, separators=(",", ":")).replace("/", "\\/")
        rows.append(f'{{\n["timestamp"] = {ts},\n["name"] = {lua_str(n)},\n'
                    f'["data"] = {lua_str(data)},\n["dateString"] = "2026-12-01 20:00:00",\n}}, -- [{i}]')
    return ('\nWSEDB = {\n["profileKeys"] = {\n["Ser Vale"] = "Default",\n},\n'
            f'["profiles"] = {{\n["{profile}"] = {{\n["savedCharacters"] = {{\n'
            + "\n".join(rows) + "\n},\n},\n},\n}\n")


def snapshot(guid=GUID, first="Ser", surname="Vale", t=1000, level=60, cls="PALADIN",
             race="Scourge", equipped=None, bags=None, bank=None, ranks=None, money=123456):
    """One ScryerSnapshot entry as the addon builds it."""
    snap = {"guid": guid, "first": first, "surname": surname, "realm": "", "class": cls,
            "race": race, "raceName": "Undead", "raceID": 5, "faction": "Horde",
            "level": level, "build": "1.60.1.71139", "addon": "0.1.0", "time": t,
            "equipped": {"time": t, "items": equipped if equipped is not None else {
                1: "item:2001:1503:::::::60", 3: "item:2003::::::-15::60",
                15: "item:2015:849:3001::::::60", 16: "item:2016:1900::::::60"}},
            "money": {"time": t, "copper": money},
            "professions": {"time": t, "list": [
                {"skillLine": 164, "name": "Schmiedekunst", "level": 250, "max": 300},
                {"skillLine": 185, "name": "Cooking", "level": 1, "max": 75}]}}
    snap["bags"] = {"time": t, "containers": bags if bags is not None else [
        {"bag": 0, "size": 16, "items": {1: "item:5001::::::::60", 4: "item:5002::::::::60",
                                         5: "battlepet:40:1:3:151:10:12:0000000000000000"},
         "counts": {4: 20}}]}
    if bank is not None:
        snap["bank"] = bank
    if ranks is not None:
        snap["talents"] = {"time": t, "ranks": ranks}
    return snap


def snapshot_file(snaps) -> str:
    return "\nScryerSnapshotDB = " + to_lua({"v": 1, "chars": {s["guid"]: s for s in snaps}}) + "\n"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.client = root / "client"
        self.sv = self.client / "WTF" / "Account" / "ACCT" / "SavedVariables"
        self.sv.mkdir(parents=True)
        self.data_root = root / "data"
        self.data_root.mkdir()
        self.cfg = SimpleNamespace(data_root=self.data_root, client=self.client, interface=16001)
        self.trees = write_trees(mod.trees_dir(self.data_root))
        self.store = mod.store_for(self.data_root)

    def _touch(self, p):
        # A distinct mtime per write, so the sync sees the change.
        self._n = getattr(self, "_n", 0) + 1
        t = time.time() + 10 * self._n
        os.utime(p, (t, t))
        return p

    def write(self, entries, name=S.SAVED_FILE):
        p = self.sv / name
        p.write_text(saved_file(entries), encoding="utf-8")
        return self._touch(p)

    def write_snap(self, snaps, name=S.SNAPSHOT_FILE):
        p = self.sv / name
        p.write_text(snapshot_file(snaps), encoding="utf-8")
        return self._touch(p)


class Parser(unittest.TestCase):
    def test_tables_strings_numbers(self):
        v = S.parse_saved_variables(
            'A = {\n["k"] = "a\\"b\\\\c\\n\\65",\n[3] = 1.5,\n["neg"] = -2,\n["t"] = true,\n'
            '["x"] = nil,\n{1, 2, -- [2]\n}, -- [1]\nname = \'q\',\n}\nB = { "x", "y", }\n'
            '--[[ block\ncomment ]]\nC = 0x10\n')
        self.assertEqual(v["A"]["k"], 'a"b\\c\nA')
        self.assertEqual(v["A"][3], 1.5)
        self.assertEqual(v["A"]["neg"], -2)
        self.assertIs(v["A"]["t"], True)
        self.assertEqual(v["A"][1], [1, 2])
        self.assertEqual(v["A"]["name"], "q")
        self.assertEqual(v["B"], ["x", "y"])
        self.assertEqual(v["C"], 16)

    def test_errors_name_the_line(self):
        with self.assertRaises(S.LuaError) as cm:
            S.parse_saved_variables('A = {\n["k"] = "open\n}')
        self.assertIn("line 2", str(cm.exception))

    def test_never_executes(self):
        with self.assertRaises(S.LuaError):
            S.parse_saved_variables('A = os.execute("x")')

    def test_lua_pairs_skips_nil_and_counts_lists_from_one(self):
        self.assertEqual(S.lua_pairs(["a", None, "c"]), [(1, "a"), (3, "c")])
        self.assertEqual(S.lua_pairs({4: "x"}), [(4, "x")])


class Interpret(unittest.TestCase):
    def test_item_strings(self):
        self.assertEqual(S.parse_item("item:2015:849:3001::::-15::60"),
                         {"id": 2015, "enchant": 849, "random_suffix": -15, "gems": [3001, 0, 0, 0],
                          "link": "item:2015:849:3001::::-15::60"})
        self.assertIsNone(S.parse_item("battlepet:40:1"))
        self.assertIsNone(S.parse_item(None))

    ELDER = {"id": 15, "enchant": 0, "random_suffix": 0, "link": "item:15::::::::60:1486::1:2:90:12:1:28:7033"}

    def test_bonus_lists(self):
        for it, want in ((self.ELDER, [90, 12]), ({**self.ELDER, "link": "item:15::::::::60:1486::1::1:28:7033"}, []),
                         ({"id": 15, "link": "item:15:0"}, []), ({"id": 15}, []), ({"id": 15, "bonuses": [3]}, [3]),
                         ({"id": 15, "link": "item:15::::::::60:1486::1:-1:4"}, [])):
            with self.subTest(it):
                self.assertEqual(S.item_bonuses(it), want)
        plain = {**self.ELDER, "link": "item:15"}
        self.assertNotEqual(S.content_hash({"gear": [self.ELDER]}), S.content_hash({"gear": [plain]}))

    def test_suffix_names(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE ItemBonus (ID, Value_0, ParentItemBonusListID, Type);
            CREATE TABLE ItemNameDescription (ID, Description_lang);
            INSERT INTO ItemBonus VALUES (1, 700, 12, 5), (2, 700, 90, 2);
            INSERT INTO ItemNameDescription VALUES (700, 'of the Elder');""")
        from scryer.modules.data import db as db_mod
        names = mod.Names(None)
        names.bonus_suffixes = names._bonus_names(db, db_mod, {90, 12, 0})
        self.assertEqual(names._bonus_names(db, db_mod, set()), {})
        self.assertEqual(mod._item_row(self.ELDER, names), {"id": 15, "random_suffix": 12, "suffix_name": "of the Elder",
                                                            "bonuses": [90]})
        names.build = "1.2.3"           # with client data, a bonus that is no suffix is not shown
        self.assertNotIn("bonuses", mod._item_row(self.ELDER, names))

    def test_suffix_in_the_sim(self):
        from scryer.modules.sim import characters as C
        cuffs, plain = {"name": "Cuffs", "randomSuffixOptions": [11, 12]}, {"name": "Hat"}
        for item, it, want in ((cuffs, self.ELDER, 12), (cuffs, {"id": 15, "random_suffix": -11}, 11),
                               (cuffs, {"id": 15, "bonuses": [11]}, 11), (plain, self.ELDER, 0)):
            with self.subTest(it):
                self.assertEqual(C._suffix(item, it), (want, None))
        for it, text in (({"id": 15}, "not known"), ({"id": 15, "random_suffix": 77}, "77")):
            sfx, why = C._suffix(cuffs, it)
            self.assertEqual((sfx, text in why), (0, True))

    def test_race_names(self):
        self.assertEqual(S.race_for_sim("Scourge", "Undead", "Horde"), "Undead")
        self.assertEqual(S.race_for_sim("Skyborne", "Skyborne", "Horde"), "WindshaperSkyborne")
        self.assertEqual(S.race_for_sim("Skyborne", "High Order Skyborne", "Horde"), "HighOrderSkyborne")
        self.assertEqual(S.race_for_sim("Human"), "Human")

    def test_spec_by_points(self):
        self.assertEqual(S.spec_for("paladin", "05025-503-05233101201301351"), "retribution")
        self.assertEqual(S.spec_for("paladin", ""), "holy")                 # tie: first tree
        self.assertEqual(S.spec_for("priest", "5-55"), "holy_disc")
        self.assertEqual(S.spec_for("druid", "-55", {S.THICK_HIDE: 3}), "feral_bear")
        self.assertEqual(S.spec_for("druid", "-55", {S.THICK_HIDE: 3, S.SHREDDING_ATTACKS: 2}),
                         "feral")

    def test_talent_string_from_the_sim_trees(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = write_trees(Path(tmp))
            ranks = {TREES[0][0]: 2, TREES[2][0]: 5, TREES[2][2]: 3, 999999: 1}
            self.assertEqual(S.talent_string("paladin", ranks, folder), ("2--503", 1))
            self.assertEqual(S.talent_string("paladin", ranks, None), (None, 0))
            self.assertIsNone(S.sim_trees("warrior", folder))

    def test_talent_points(self):
        self.assertEqual(S.talent_points("-05305-5"), [0, 13, 5])
        self.assertEqual(S.talent_points(""), [0, 0, 0])


class ExporterData(Fixture):
    def test_read_saved_decodes_the_json_strings(self):
        p = self.write([("Ser-", 1764600000, export())])
        entries, warns = S.read_saved(p)
        self.assertEqual(warns, [])
        self.assertEqual(entries[0]["data"]["class"], "paladin")
        self.assertEqual(entries[0]["profile"], "Default")

    def test_gear_keeps_slot_positions(self):
        u = S.profile_from_export(export(), saved_at=1, origin="t")
        self.assertEqual(u["key"], KEY)
        self.assertEqual(len(u["gear"]), 17)
        self.assertEqual(u["gear"][0], {"slot": "head", "id": 1001, "enchant": 1503,
                                        "random_suffix": 0})
        self.assertIsNone(u["gear"][1])           # null in the export
        self.assertEqual(u["gear"][2]["random_suffix"], -15)
        self.assertIsNone(u["gear"][16])          # trailing slots left out

    def test_invalid_json_entry_is_a_warning(self):
        p = self.sv / S.SAVED_FILE
        p.write_text('WSEDB = {["profiles"] = {["Default"] = {["savedCharacters"] = {'
                     '{["name"] = "X-R", ["data"] = "{nope", ["timestamp"] = 1}}}}}', encoding="utf-8")
        entries, warns = S.read_saved(p)
        self.assertEqual(entries, [])
        self.assertIn("invalid JSON", warns[0])


class SnapshotData(Fixture):
    def test_snapshot_profile(self):
        ranks = {TREES[2][0]: 5}
        bank = {"time": 900, "containers": [
            {"bag": 6, "size": 20, "items": {2: "item:7001::::::::60"}, "counts": {}}]}
        self.write_snap([snapshot(ranks=ranks, bank=bank)])
        rep = self.store.sync(self.client)
        self.assertEqual(rep["added"], [KEY])
        p = self.store.load(KEY)
        self.assertEqual((p["name"], p["race"], p["class"], p["realm"]), ("Ser Vale", "Undead", "paladin", ""))
        g = {x["slot"]: x for x in p["gear"] if x}
        self.assertEqual(g["head"]["enchant"], 1503)
        self.assertEqual(g["shoulder"]["random_suffix"], -15)
        self.assertEqual(g["back"]["gems"], [3001, 0, 0, 0])        # inventory slot 15
        self.assertEqual(g["main_hand"]["id"], 2016)                # inventory slot 16
        self.assertEqual(len(g), 4)
        self.assertEqual([(i["id"], i["count"]) for i in p["bags"]["items"]], [(5001, 1), (5002, 20)])
        self.assertEqual(p["bags"]["other"], 1)                     # the battle pet
        self.assertEqual([i["id"] for i in S.owned_items(p)], [5001, 5002, 7001])
        self.assertEqual(p["sections"]["bank"]["saved_at"], 900)
        self.assertEqual(p["money"], 123456)
        self.assertEqual(p["professions"][0], {"name": "Blacksmithing", "level": 250, "max": 300,
                                               "skill_line": 164})
        self.assertEqual((p["talents"], p["spec"]), ("--5", "retribution"))
        self.assertTrue(p["sections"]["gear"]["origin"].startswith("snapshot:ACCT/"))

    def test_a_snapshot_away_from_the_bank_keeps_the_stored_bank(self):
        bank = {"time": 900, "containers": [
            {"bag": 6, "size": 20, "items": {1: "item:7001::::::::60"}}]}
        self.write_snap([snapshot(t=1000, bank=bank)])
        self.store.sync(self.client)
        snap = snapshot(t=2000)          # no bank part: the addon was not at a bank
        self.write_snap([snap])
        self.store.sync(self.client)
        p = self.store.load(KEY)
        self.assertEqual(p["sections"]["gear"]["saved_at"], 2000)
        self.assertEqual([i["id"] for i in p["bank"]["items"]], [7001])

    def test_newest_source_wins_per_section(self):
        self.write_snap([snapshot(t=1000)])
        self.write([("Ser-", 2000, export(items=[{"id": 9001}]))])
        self.store.sync(self.client)
        p = self.store.load(KEY)
        self.assertEqual(p["gear"][0]["id"], 9001)                  # exporter, newer
        self.assertEqual(p["bags"]["items"][0]["id"], 5001)         # snapshot only
        self.assertEqual(p["sections"]["gear"]["origin"], "saved:ACCT/WowSimsExporter.lua")
        self.assertEqual(p["sections"]["bags"]["origin"], "snapshot:ACCT/ScryerSnapshot.lua")
        # An older exporter save changes nothing.
        p2 = self.write([("Ser-", 500, export(items=[{"id": 8001}]))])
        os.utime(p2, (time.time() + 99, time.time() + 99))
        self.store.sync(self.client)
        self.assertEqual(self.store.load(KEY)["gear"][0]["id"], 9001)

    def test_newer_snapshot_schema_warns(self):
        p = self.sv / S.SNAPSHOT_FILE
        p.write_text("ScryerSnapshotDB = {\n[\"v\"] = 9,\n[\"chars\"] = {\n},\n}\n", encoding="utf-8")
        rep = self.store.sync(self.client)
        self.assertTrue(any("newer than this module reads" in w for w in rep["warnings"]))


class Sync(Fixture):
    def test_added_then_unchanged_then_updated(self):
        self.write([("Ser-", 100, export())])
        rep = self.store.sync(self.client)
        self.assertEqual(rep["added"], [KEY])
        rep = self.store.sync(self.client)
        self.assertEqual(rep["skipped_files"], 1)
        p = self.write([("Ser-", 200, export(items=[{"id": 2001}]))])
        os.utime(p, (time.time() + 50, time.time() + 50))
        rep = self.store.sync(self.client)
        self.assertEqual(rep["updated"], [KEY])
        hist = self.store.history(KEY)
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[-1]["gear"][0]["id"], 2001)

    def test_same_content_newer_save_adds_no_history(self):
        self.write([("Ser-", 100, export())])
        self.store.sync(self.client)
        p = self.write([("Ser-", 300, export())])
        os.utime(p, (time.time() + 50, time.time() + 50))
        self.store.sync(self.client)
        self.assertEqual(len(self.store.history(KEY)), 1)
        self.assertEqual(self.store.load(KEY)["saved_at"], 300)

    def test_bak_with_an_older_save_does_not_win(self):
        self.write([("Ser-", 300, export(items=[{"id": 3001}]))])
        self.write([("Ser-", 100, export(items=[{"id": 1001}]))], S.SAVED_FILE + ".bak")
        self.store.sync(self.client)
        self.assertEqual(self.store.load(KEY)["gear"][0]["id"], 3001)

    def test_shared_first_name_keeps_both_characters(self):
        # The exporter keys its entry by first name and an empty realm, so a
        # second character with the same first name replaces the first in the file.
        self.write([("Ser-", 100, export(name="Ser Vale", guid="Player-1-1"))])
        self.store.sync(self.client)
        p = self.write([("Ser-", 200, export(name="Ser Morn", guid="Player-1-2"))])
        os.utime(p, (time.time() + 50, time.time() + 50))
        self.store.sync(self.client)
        self.assertEqual(sorted(x["key"] for x in self.store.all()), ["player_1_1", "player_1_2"])

    def test_no_saved_file_says_how_to_install(self):
        rep = self.store.sync(self.client)
        self.assertTrue(any("scryer characters addon install" in w for w in rep["warnings"]))

    def test_pasted_bags_survive_a_later_exporter_sync(self):
        self.write([("Ser-", 100, export())])
        self.store.sync(self.client)
        self.store.import_text(json.dumps({"items": [{"id": 5001}, {"id": 5002, "enchant": 7}]}),
                               "Ser Vale")
        p = self.write([("Ser-", 200, export(items=[{"id": 2001}]))])
        os.utime(p, (time.time() + 50, time.time() + 50))
        self.store.sync(self.client)
        prof = self.store.load(KEY)
        self.assertEqual(prof["gear"][0]["id"], 2001)
        self.assertEqual([b["id"] for b in prof["bags"]["items"]], [5001, 5002])


class Keys(Fixture):
    def test_schema_1_profiles_are_rekeyed_by_guid(self):
        root = self.store.root
        root.mkdir(parents=True)
        old = {"schema": 1, "key": "ser_vale", "guid": GUID, "name": "Ser Vale", "realm": "",
               "class": "paladin", "race": "Undead", "level": 60, "spec": "protection",
               "talents": "-5", "professions": [], "gear": [None] * 17, "saved_at": 100,
               "saved_at_text": "x", "origin": "saved:ACCT/WowSimsExporter.lua",
               "bags": {"items": [{"id": 5}], "imported_at": 50, "imported_at_text": "y"}}
        (root / "ser_vale.json").write_text(json.dumps(old), encoding="utf-8")
        (root / "ser_vale.history.jsonl").write_text('{"saved_at": 100}\n', encoding="utf-8")
        st = mod.store_for(self.data_root)
        self.assertEqual([p["key"] for p in st.all()], [KEY])
        p = st.load(KEY)
        self.assertEqual(p["sections"]["gear"]["saved_at"], 100)
        self.assertEqual(p["sections"]["bags"], {"saved_at": 50, "origin": "import"})
        self.assertFalse((root / "ser_vale.json").exists())
        self.assertEqual(len(st.history(KEY)), 1)

    def test_a_changed_guid_takes_over_the_profile(self):
        self.write_snap([snapshot(guid="Player-1234-0001", t=1000)])
        self.store.sync(self.client)
        # The same character later saves under another GUID (both stay in the file).
        self.write_snap([snapshot(guid="Player-1234-0001", t=1000),
                         snapshot(guid="Player-0001", t=2000, equipped={1: "item:4444::::::::60"})])
        self.store.sync(self.client)
        allp = self.store.all()
        self.assertEqual([p["key"] for p in allp], ["player_0001"])
        p = allp[0]
        self.assertEqual(p["previous_guids"], ["Player-1234-0001"])
        self.assertEqual(p["gear"][0]["id"], 4444)
        self.assertEqual(self.store.find("Player-1234-0001")["key"], "player_0001")
        # A forced re-read of the old GUID's entry neither splits nor reverts it.
        self.store.sync(self.client, force=True)
        self.assertEqual([x["key"] for x in self.store.all()], ["player_0001"])
        self.assertEqual(self.store.load("player_0001")["gear"][0]["id"], 4444)

    def test_a_higher_level_namesake_is_not_taken_over_by_a_new_level_1(self):
        self.write_snap([snapshot(guid="P-old", level=60, t=1000)])
        self.store.sync(self.client)
        self.write_snap([snapshot(guid="P-old", level=60, t=1000),
                         snapshot(guid="P-new", level=1, t=2000)])
        self.store.sync(self.client)
        self.assertEqual(sorted(p["key"] for p in self.store.all()), ["p_new", "p_old"])


class Lookup(Fixture):
    def setUp(self):
        super().setUp()
        for n, g in (("Ser Vale", "P-1"), ("Ser Morn", "P-2"), ("Ada Quill", "P-3")):
            self.store.put(S.profile_from_export(export(name=n, guid=g), saved_at=1, origin="t"))

    def test_by_name_key_guid_and_substring(self):
        self.assertEqual(self.store.find("ser vale")["guid"], "P-1")
        self.assertEqual(self.store.find("p_2")["guid"], "P-2")
        self.assertEqual(self.store.find("P-3")["name"], "Ada Quill")
        self.assertEqual(self.store.find("quill")["name"], "Ada Quill")

    def test_ambiguous_and_unknown(self):
        with self.assertRaisesRegex(S.CharacterError, "several"):
            self.store.find("ser")
        with self.assertRaisesRegex(S.CharacterError, "no character matches"):
            self.store.find("zzz")
        with self.assertRaisesRegex(S.CharacterError, "name a character"):
            self.store.find("")


class Import(Fixture):
    def test_character_export_below_max_level(self):
        p, kind, res = self.store.import_text(json.dumps(export(level=42)))
        self.assertEqual((kind, res, p["level"], p["origin"]), ("character", "added", 42, "import"))

    def test_bag_export_needs_a_known_character(self):
        with self.assertRaises(S.CharacterError):
            self.store.import_text(json.dumps({"items": [{"id": 1}]}), "nobody")

    def test_rejects_other_json(self):
        with self.assertRaisesRegex(S.CharacterError, "not a WowSimsExporter export"):
            self.store.import_text('{"foo": 1}')
        with self.assertRaisesRegex(S.CharacterError, "not JSON"):
            self.store.import_text("nope")


class Addon(Fixture):
    """The copy install. The shipped folder is a temporary copy, so a bug can
    never write into the repo's addon; the test also checks the real one is
    unchanged."""

    def setUp(self):
        super().setUp()
        (self.client / "Interface" / "AddOns").mkdir(parents=True)
        self.dest = self.client / "Interface" / "AddOns" / S.SNAPSHOT
        self.real = {p.name: p.read_bytes() for p in S.ADDON_DIR.iterdir() if p.is_file()}
        self.shipped = Path(self.tmp.name) / "shipped" / S.SNAPSHOT
        shutil.copytree(S.ADDON_DIR, self.shipped)
        patcher = mock.patch.object(S, "ADDON_DIR", self.shipped)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: self.assertEqual(
            {p.name: p.read_bytes() for p in mod.store.MODULE_DIR.joinpath(
                "addon", S.SNAPSHOT).iterdir() if p.is_file()}, self.real))
        self.cfg.interface = 16099          # differs from the shipped .toc

    def toc(self, folder):
        return (folder / f"{S.SNAPSHOT}.toc").read_text(encoding="utf-8")

    def test_install_copies_with_the_interface_and_a_marker(self):
        st = mod.addon_status(self.cfg)
        self.assertEqual((st["kind"], st["installed"]), (None, False))
        out = mod.addon_install(self.cfg)
        self.assertEqual(out["result"], "installed")
        self.assertTrue(self.dest.is_dir())
        self.assertFalse(os.path.isjunction(self.dest))
        self.assertIn("## Interface: 16099", self.toc(self.dest))
        self.assertNotIn("16099", self.toc(self.shipped))            # the source is never written
        lua = f"{S.SNAPSHOT}.lua"
        self.assertEqual((self.dest / lua).read_bytes(), (self.shipped / lua).read_bytes())
        marker = json.loads((self.dest / mod.addon_files.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(sorted(marker["files"]), sorted([lua, f"{S.SNAPSHOT}.toc"]))
        st = mod.addon_status(self.cfg)
        self.assertEqual((st["kind"], st["installed"], st["problems"]), ("copy", True, []))
        self.assertEqual(mod.addon_install(self.cfg)["result"], "already installed")

    def test_status_and_install_follow_the_interface_and_the_shipped_files(self):
        mod.addon_install(self.cfg)
        self.cfg.interface = 16100
        st = mod.addon_status(self.cfg)
        self.assertTrue(st["outdated"])
        self.assertTrue(any("## Interface 16099, the client's is 16100" in p for p in st["problems"]))
        self.assertEqual(mod.addon_install(self.cfg)["result"], "updated")
        self.assertIn("## Interface: 16100", self.toc(self.dest))
        # A new shipped version: status names both versions; install updates.
        toc = self.shipped / f"{S.SNAPSHOT}.toc"
        toc.write_text(self.toc(self.shipped).replace("## Version: 0.1.0", "## Version: 0.2.0"),
                       encoding="utf-8")
        st = mod.addon_status(self.cfg)
        self.assertTrue(any("installed version 0.1.0, shipped 0.2.0" in p for p in st["problems"]))
        mod.addon_install(self.cfg)
        self.assertEqual(mod.addon_status(self.cfg)["installed_version"], "0.2.0")

    def test_a_file_the_shipped_set_drops_is_deleted_on_update(self):
        (self.shipped / "Old.lua").write_text("-- old\n", encoding="utf-8")
        mod.addon_install(self.cfg)
        self.assertTrue((self.dest / "Old.lua").is_file())
        (self.shipped / "Old.lua").unlink()
        self.assertEqual(mod.addon_install(self.cfg)["result"], "updated")
        self.assertFalse((self.dest / "Old.lua").exists())

    def test_hand_edits_need_force(self):
        mod.addon_install(self.cfg)
        lua = self.dest / f"{S.SNAPSHOT}.lua"
        lua.write_text("-- edited\n", encoding="utf-8")
        st = mod.addon_status(self.cfg)
        self.assertEqual(st["modified"], [f"{S.SNAPSHOT}.lua"])
        self.cfg.interface = 16100
        with self.assertRaisesRegex(S.CharacterError, "--force"):
            mod.addon_install(self.cfg)
        with self.assertRaisesRegex(S.CharacterError, "--force"):
            mod.addon_remove(self.cfg)
        self.assertEqual(lua.read_text(encoding="utf-8"), "-- edited\n")
        self.assertEqual(mod.addon_install(self.cfg, force=True)["result"], "updated")
        self.assertEqual(lua.read_bytes(), (self.shipped / lua.name).read_bytes())

    def test_remove_deletes_only_what_it_installed(self):
        mod.addon_install(self.cfg)
        (self.dest / "mine.txt").write_text("keep", encoding="utf-8")
        out = mod.addon_remove(self.cfg)
        self.assertEqual(out["result"], "removed")
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), ["mine.txt"])
        self.assertTrue(any("mine.txt" in n for n in out["notes"]))
        (self.dest / "mine.txt").unlink()
        self.dest.rmdir()
        mod.addon_install(self.cfg)
        mod.addon_remove(self.cfg)
        self.assertFalse(self.dest.exists())
        with self.assertRaisesRegex(S.CharacterError, "nothing removed"):
            mod.addon_remove(self.cfg)

    def test_a_marker_path_outside_the_folder_is_never_deleted(self):
        mod.addon_install(self.cfg)
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        m = self.dest / mod.addon_files.MARKER
        marker = json.loads(m.read_text(encoding="utf-8"))
        marker["files"]["../../../../outside.txt"] = mod.addon_files._sha(b"x")
        m.write_text(json.dumps(marker), encoding="utf-8")
        mod.addon_remove(self.cfg, force=True)
        self.assertTrue(outside.is_file())

    def test_a_folder_scryer_did_not_install_is_never_replaced(self):
        self.dest.mkdir()
        (self.dest / f"{S.SNAPSHOT}.toc").write_text("## Version: 9\n", encoding="utf-8")
        st = mod.addon_status(self.cfg)
        self.assertEqual((st["kind"], st["installed_version"]), ("foreign", "9"))
        with self.assertRaisesRegex(S.CharacterError, "did not install"):
            mod.addon_install(self.cfg, force=True)
        with self.assertRaisesRegex(S.CharacterError, "did not install"):
            mod.addon_remove(self.cfg, force=True)
        self.assertEqual(self.toc(self.dest), "## Version: 9\n")

    def test_an_earlier_link_install_is_replaced_by_a_copy(self):
        old = Path(self.tmp.name) / "old" / S.SNAPSHOT
        shutil.copytree(self.shipped, old)
        mod.addon_files._common().make_junction(self.dest, old)
        st = mod.addon_status(self.cfg)
        self.assertEqual((st["kind"], st["installed"]), ("link", True))
        self.assertTrue(any("replace the link with a copy" in p for p in st["problems"]))
        out = mod.addon_install(self.cfg)
        self.assertEqual(out["result"], "installed")
        self.assertFalse(os.path.isjunction(self.dest))
        self.assertEqual(mod.addon_status(self.cfg)["kind"], "copy")
        self.assertEqual(sorted(p.name for p in old.iterdir()), sorted(p.name for p in
                                                                         self.shipped.iterdir()))
        self.assertNotIn("16099", self.toc(old))                  # the old folder is untouched

    def test_removing_a_link_keeps_its_folder(self):
        old = Path(self.tmp.name) / "old" / S.SNAPSHOT
        shutil.copytree(self.shipped, old)
        mod.addon_files._common().make_junction(self.dest, old)
        mod.addon_remove(self.cfg)
        self.assertFalse(self.dest.exists())
        self.assertTrue((old / f"{S.SNAPSHOT}.lua").is_file())


class FreshDataRoot(Fixture):
    def test_no_profile_until_a_sync_reads_saved_data(self):
        self.assertEqual(self.store.all(), [])
        self.assertTrue(str(self.store.root).startswith(str(self.data_root)))
        out = mod.list_tool(self.cfg)
        self.assertEqual(out["data"]["characters"], [])
        self.assertIn("addon install", out["next_step"])
        self.write_snap([snapshot()])
        out = mod.list_tool(self.cfg)
        self.assertEqual([r["name"] for r in out["data"]["characters"]], ["Ser Vale"])


class Tools(Fixture):
    def test_registers_the_manifest_tools(self):
        host = registry.ToolHost("characters", SimpleNamespace(config=self.cfg))
        mod.register(host)
        self.assertEqual(sorted(t.name for t in host.tools), sorted(SPEC.tools))
        ro = {t.name: t.read_only for t in host.tools}
        self.assertEqual(ro, {"character_list": True, "character_get": True,
                              "character_import": False})

    def test_list_and_get_envelopes(self):
        self.write([("Ser-", 100, export())])
        out = mod.list_tool(self.cfg)
        self.assertEqual(out["verified"], "measured")
        self.assertEqual(out["data"]["characters"][0]["gear_slots"], "2/17")
        self.assertIn("addon install", out["next_step"])            # addon not linked here
        out = mod.get_tool(self.cfg, "ser vale")
        d = out["data"]
        self.assertEqual(d["sim_gear_arg"], f"character:{KEY}")
        self.assertEqual(d["talents"]["points_per_tree"], [0, 13, 5])
        self.assertTrue(d["gear"][1]["empty"])
        self.assertEqual(d["gear"][0]["enchant"]["id"], 1503)
        self.assertTrue(d["sim_page"].endswith("/paladin/protection"))
        self.assertIsNone(d["bank"])
        self.assertTrue(any("open the bank and type /snapshot" in n for n in out["notes"]))

    def test_get_shows_snapshot_parts(self):
        bank = {"time": 900, "containers": [{"bag": 6, "size": 20, "items": {1: "item:7001::::::::60"}}]}
        self.write_snap([snapshot(bank=bank)])
        d = mod.get_tool(self.cfg, "ser vale")["data"]
        self.assertEqual(d["bank"]["count"], 1)
        self.assertEqual(d["bags"]["items"][1]["count"], 20)
        self.assertEqual(d["gold"], "12g 34s 56c")
        self.assertEqual(set(d["sections"]),
                         {"identity", "gear", "bags", "bank", "money", "professions"})

    def test_get_reports_changes(self):
        self.write([("Ser-", 100, export())])
        mod.list_tool(self.cfg)
        p = self.write([("Ser-", 200, export(items=[{"id": 2001, "enchant": 1503}]))])
        os.utime(p, (time.time() + 50, time.time() + 50))
        d = mod.get_tool(self.cfg, "ser vale")["data"]
        self.assertIn("head: 1001 -> 2001", d["changes"][0]["changes"])

    def test_import_errors_are_envelopes(self):
        out = mod.import_tool(self.cfg, "{}")
        self.assertIn("error", out["data"])


if __name__ == "__main__":
    unittest.main()
