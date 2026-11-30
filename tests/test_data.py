"""data module: WoWDBDefs parsing, SQL checks, read-only access, resolve,
history and retention, against a temp data_root (out/, vendor/) and a test
builds.json put in place of the repository's."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import textwrap
import unittest
from pathlib import Path

from scryer.core import config as config_mod
from scryer.core import datamine as dm_mod
from scryer.modules.data import builds, conventions, db, dbdefs, history, resolve, retention, sqlcheck
from scryer.modules.data.meta import Meta, header_to_db

LIGHT_DBD = """COLUMNS
int ID
int<Map::ID> ContinentID
int<LightParams::ID> LightParamsID
float GameCoords
int Field_1_60_1_69876_055? // raw only

BUILD 1.12.1.5875
$id$ID<32>
ContinentID<32>
LightParamsID<32>[5]

LAYOUT ABCD1234
BUILD 1.60.1.69876, 1.60.1.71139
$id$ID<32>
GameCoords[3]
ContinentID<32>
LightParamsID<32>[8]
Field_1_60_1_69876_055<32>
"""

MAP_DBD = """COLUMNS
int ID
locstring MapName_lang
int<map::ID> ParentMapID

BUILD 1.60.1.71139
$id$ID<32>
MapName_lang
ParentMapID<32>
"""

ITEM_DBD = """COLUMNS
int ID
int ClassID
int SubclassID
int Flags

BUILD 1.60.1.71139
$id$ID<32>
ClassID<8>
SubclassID<8>
Flags<32>
"""

DBDM = """ENUM Item::ClassID ItemClass
ENUM Item::SubclassID ItemSubclassWeapon Item::ClassID=2
ENUM Item::SubclassID ItemSubclassArmor Item::ClassID=4
FLAGS Item::Flags ItemFlags // the flags
COLOR Light::ContinentID
ENUM Map::ParentMapID MissingEnum
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def make_defs(root: Path) -> Path:
    d = root / "vendor" / "WoWDBDefs"
    write(d / "definitions" / "Light.dbd", LIGHT_DBD)
    write(d / "definitions" / "Map.dbd", MAP_DBD)
    write(d / "definitions" / "Item.dbd", ITEM_DBD)
    write(d / "meta" / "mapping.dbdm", DBDM)
    write(d / "meta" / "enums" / "ItemClass.dbde", "0 Consumable\n2 Weapon\n4 Armor\n")
    write(d / "meta" / "enums" / "ItemSubclassWeapon.dbde", "0 Axe\n7 Sword\n")
    write(d / "meta" / "enums" / "ItemSubclassArmor.dbde",
          "0 Miscellaneous\n(BUILD 11.0.0.54311-11.2.7.65299) 1 RetailCloth\n1 Cloth // classic\n")
    write(d / "meta" / "flags" / "ItemFlags.dbdf", "0x1 NoPickup\n0x4 Conjured?\n")
    return d


def make_db(path: Path, rows: dict[str, tuple[list[str], list[tuple]]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    for t, (cols, data) in rows.items():
        conn.execute(f'CREATE TABLE "{t}" ({", ".join(chr(34) + c + chr(34) for c in cols)})')
        conn.executemany(f'INSERT INTO "{t}" VALUES ({",".join("?" * len(cols))})', data)
    conn.commit()
    conn.close()
    return path


SPELL_DB = {
    "SpellName": (["ID", "Name_lang"], [(6343, "Thunder Clap"), (8198, "Thunder Clap"),
                                        (1300001, "Thunder Clapper"), (77, "Hotfix Spell")]),
    "plain_SpellName": (["ID", "Name_lang"], [(6343, "Thunder Clap"), (8198, "Thunder Clap"),
                                              (1300001, "Thunder Clapper")]),
    "Spell": (["ID", "NameSubtext_lang", "Description_lang", "AuraDescription_lang"],
              [(6343, "Rank 1", "Blasts nearby enemies.", "")]),
    "sod_tags": (["spell_id", "tier", "live_in_forever", "live_source"], [(1300001, "sod_rune", 0, None)]),
    "spell_reach": (["spell_id", "reachable", "root_kind", "root_id"],
                    [(6343, 1, "skill_line", 26), (8198, 1, "item", 19019), (1300001, 0, None, None)]),
    "SkillLine": (["ID", "DisplayName_lang"], [(26, "Arms")]),
    "Item": (["ID", "ClassID", "SubclassID", "Flags"], [(19019, 2, 7, 5), (720, 4, 1, 0)]),
    "ItemSparse": (["ID", "Display_lang", "ItemLevel"], [(19019, "Thunderfury", 80), (720, "Brawler Gloves", 28)]),
    "plain_ItemSparse": (["ID", "Display_lang", "ItemLevel"], [(19019, "Thunderfury", 80)]),
    "Light": (["ID", "ContinentID"] + [f"LightParamsID_{i}" for i in range(8)],
              [(1, 0, 453, 0, 0, 0, 0, 0, 0, 0)] + [(i, 0, 0, 0, 0, 0, 0, 0, 0, 0) for i in range(2, 12050)]),
}


def data_cfg(root: Path, data: Path, **extra):
    """A config whose data_root is `data` and whose client is absent."""
    return config_mod.from_dict({"data_root": str(data), "client": str(root / "no-client"),
                                 "wtl_url": "http://127.0.0.1:9", **extra}, env={})


class PipelineFixture(unittest.TestCase):
    """The pipeline config pointed at a temp data_root, with the shipped
    builds.json swapped for a test file and restored afterwards. The user's
    builds.json is <temp data_root>/builds.json, as configure() sets it."""

    def use(self, cfg, builds_json: Path | None):
        dm = dm_mod.load_config(cfg)
        saved = dm.SHIPPED_BUILDS_JSON
        self.addCleanup(setattr, dm, "SHIPPED_BUILDS_JSON", saved)
        if builds_json is not None:
            dm.SHIPPED_BUILDS_JSON = builds_json
        return dm


class Fixture(PipelineFixture):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data = self.root / "data"
        self.defs = make_defs(self.data)
        self.out = self.data / "out"
        builds_json = write(self.root / "builds.json", json.dumps({
            "70500": {"version": "1.60.1.70500", "buildId": 70500},
            "71139": {"version": "1.60.1.71139", "buildId": 71139},
            "71200": {"version": "1.60.1.71200", "buildId": 71200},
            "wow_classic_beta:70100": {"version": "1.60.1.70100", "buildId": 70100,
                                       "product": "wow_classic_beta"},
        }))
        self.cfg = data_cfg(self.root, self.data)
        self.use(self.cfg, builds_json)

    def tearDown(self):
        self._tmp.cleanup()


class DbDefsTest(Fixture):
    def test_columns_versions_and_header(self):
        d = dbdefs.read_dbd(self.defs / "definitions" / "Light.dbd")
        self.assertEqual(d.columns["ContinentID"].foreign, "Map::ID")
        self.assertFalse(d.columns["Field_1_60_1_69876_055"].verified)
        self.assertEqual(d.columns["Field_1_60_1_69876_055"].comment, "raw only")
        defs = dbdefs.DBDefs(self.defs)
        h = defs.header("Light", dbdefs.parse_build("1.60.1.71139"))
        self.assertEqual(h["headers"][:4], ["ID", "GameCoords[0]", "GameCoords[1]", "GameCoords[2]"])
        self.assertEqual(h["fks"]["LightParamsID[7]"], "LightParams::ID")
        self.assertEqual(h["unverifieds"], ["Field_1_60_1_69876_055"])
        # empty table: WTL lists bare names (HeaderController.cs)
        e = defs.header("Light", dbdefs.parse_build("1.60.1.71139"), empty=True)
        self.assertIn("LightParamsID", e["headers"])
        # layout hash wins over build
        lay = defs.header("light", None, "abcd1234")
        self.assertEqual(lay["headers"][-1], "Field_1_60_1_69876_055")
        old = defs.header("Light", dbdefs.parse_build("1.12.1.5875"))
        self.assertEqual(len([x for x in old["headers"] if x.startswith("LightParamsID")]), 5)
        self.assertTrue(defs.header("Light", dbdefs.parse_build("9.9.9.1"))["error"])

    def test_relations_keep_written_case(self):
        defs = dbdefs.DBDefs(self.defs)
        rel = defs.relations()
        self.assertEqual(rel["Map::ID"], ["Light::ContinentID"])
        self.assertEqual(rel["map::ID"], ["Map::ParentMapID"])
        # fixCase rewrites the table part to the file's spelling
        self.assertEqual(defs.relations_to("map::ID"), ["Light::ContinentID"])
        self.assertEqual(defs.relations_to("LightParams::ID"), ["Light::LightParamsID"])

    def test_range_contains_skips_minor(self):
        self.assertTrue(dbdefs.range_contains((1, 60, 0, 1), (1, 60, 0, 99999), (1, 60, 1, 500)))
        self.assertFalse(dbdefs.range_contains(*dbdefs.PRESETS["Vanilla"], (1, 60, 1, 71139)))

    def test_mappings_like_getmappings(self):
        defs = dbdefs.DBDefs(self.defs)
        b = dbdefs.parse_build("1.60.1.71139")
        maps = {(m["columnName"], m["conditionalValue"]): m for m in defs.get_mappings("item", b)}
        armor = maps[("SubclassID", "4")]
        self.assertEqual([(e["value"], e["name"]) for e in armor["entries"]],
                         [(0, "Miscellaneous"), (1, "Cloth")])        # retail-tagged entry dropped
        self.assertEqual(armor["entries"][1]["comment"], "classic")
        unfiltered = {(m["columnName"], m["conditionalValue"]): m for m in defs.get_mappings("Item")}
        self.assertEqual(len(unfiltered[("SubclassID", "4")]["entries"]), 3)
        flags = maps[("Flags", None)]
        self.assertEqual(flags["meta"], 0)
        self.assertEqual(flags["entries"][1], {"value": 4, "name": "Conjured?", "comment": None})
        light = defs.get_mappings("Light", b)
        self.assertEqual(light[0]["meta"], 2)
        self.assertIsNone(light[0]["entries"])
        self.assertIsNone(defs.get_mappings("Map", b)[0]["entries"])   # enum file missing


class MetaTest(Fixture):
    def meta(self):
        return Meta("http://127.0.0.1:9", self.defs, "1.60.1.71139", prefer="wowdbdefs")

    def test_decode(self):
        m = self.meta()
        self.assertEqual(m.decode("Item", "ClassID", 2)["name"], "Weapon")
        gated = m.decode("Item", "SubclassID", 0)
        self.assertTrue(gated["unresolved"])
        self.assertEqual(gated["needs_context"], "Item::ClassID")
        self.assertEqual(m.decode("Item", "SubclassID", 0, {"ClassID": 4})["name"], "Miscellaneous")
        self.assertEqual(m.decode("Item", "SubclassID", 0, {"ClassID": "2"})["name"], "Axe")
        f = m.decode("Item", "Flags", 0x13)
        self.assertEqual(f["names"], ["NoPickup"])
        self.assertEqual(f["unknown_bits"], 0x12)
        c = m.decode("Light", "ContinentID", 0x00FF8040)
        self.assertEqual(c["byte_order"], "unasserted")
        self.assertIsNone(m.decode("Item", "ID", 5))

    def test_header_names(self):
        self.assertEqual(header_to_db("LightParamsID[7]"), "LightParamsID_7")
        self.assertEqual(header_to_db("Field_1_60_1_69876_055"), "Field_1_60_1_69876_055")

    def test_wtl_down_falls_back(self):
        m = Meta("http://127.0.0.1:9", self.defs, "1.60.1.71139")
        self.assertFalse(m.wtl_up)
        self.assertEqual(m.header("Light")["source"], "WoWDBDefs")
        self.assertTrue(any("WoWDBDefs" in n for n in m.notes()))


class SqlCheckTest(unittest.TestCase):
    def test_shape(self):
        self.assertIsNotNone(sqlcheck.check("DELETE FROM x")[1])
        self.assertIsNotNone(sqlcheck.check("SELECT 1; SELECT 2")[1])
        self.assertIsNone(sqlcheck.check("SELECT ';' AS a")[1])
        big = {"SpellName": 32000}
        self.assertIn("unbounded", sqlcheck.check("SELECT * FROM SpellName", big)[1])
        self.assertIsNone(sqlcheck.check("SELECT * FROM SpellName WHERE ID = 1", big)[1])
        self.assertIsNone(sqlcheck.check("SELECT COUNT(*) FROM SpellName", big)[1])
        self.assertIsNotNone(sqlcheck.check("SELECT COUNT(*) FROM SpellName GROUP BY Name_lang", big)[1])
        self.assertIsNone(sqlcheck.check("-- note\nSELECT * FROM SpellName LIMIT 5;", big)[1])

    def test_triggers(self):
        cols = {"Light": ["ID"] + [f"LightParamsID_{i}" for i in range(8)]}
        t = dict(sqlcheck.triggers("SELECT ID FROM Light WHERE LightParamsID_0 = 4", ["Light"],
                                   columns_of=lambda x: cols.get(x, [])))
        self.assertIn("rule2", t)
        t = dict(sqlcheck.triggers("SELECT * FROM Light WHERE LightParamsID = 4", ["Light"],
                                   error="no such column: LightParamsID", columns_of=lambda x: cols.get(x, [])))
        self.assertIn("LightParamsID_7", t["rule2"])
        t = dict(sqlcheck.triggers("SELECT * FROM Nope", [], error="no such table: Nope"))
        self.assertIn("rule7", t)
        t = dict(sqlcheck.triggers("SELECT n.ID FROM SpellName n", ["SpellName"]))
        self.assertIn("rule9", t)
        t = dict(sqlcheck.triggers("SELECT n.ID FROM SpellName n JOIN sod_tags s ON 1", ["SpellName", "sod_tags"]))
        self.assertNotIn("rule9", t)
        t = dict(sqlcheck.triggers("SELECT h.ID FROM ItemSparse h LEFT JOIN plain_ItemSparse p USING (ID) "
                                   "WHERE p.ID IS NULL", ["ItemSparse", "plain_ItemSparse"]))
        self.assertIn("rule6", t)
        self.assertIn("prefixes", t)


class ReadOnlyTest(Fixture):
    def test_writes_and_attach_fail_and_no_handle_kept(self):
        path = make_db(self.root / "w.db", {"T": (["ID"], [(1,)])})
        with db.connect(path) as conn:
            with self.assertRaises(sqlite3.Error):
                conn.execute("INSERT INTO T VALUES (2)")
            with self.assertRaises(sqlite3.Error):
                conn.execute(f"ATTACH DATABASE '{self.root / 'x.db'}' AS x")
            self.assertEqual(db.row_count(path, conn, "T"), 1)
        # build_db.py replaces wow.db during scryer sync: nothing may hold it open
        os.replace(make_db(self.root / "w2.db", {"T": (["ID"], [(1,), (2,)])}), path)
        with db.connect(path) as conn:
            self.assertEqual(db.row_count(path, conn, "T"), 2)

    def test_query_limits(self):
        import time
        path = make_db(self.root / "l.db", {"T": (["ID"], [(1,)])})
        with db.connect(path) as conn:
            db.limit_query(conn, 0.3)
            t = time.monotonic()
            with self.assertRaises(sqlite3.OperationalError) as cm:
                conn.execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
                             "SELECT count(*) FROM c").fetchall()
            self.assertEqual(str(cm.exception), "interrupted")
            self.assertLess(time.monotonic() - t, 5)
        with db.connect(path) as conn:
            db.limit_query(conn)
            with self.assertRaises(sqlite3.Error):
                conn.execute(f"SELECT zeroblob({db.MAX_VALUE_BYTES + 1})").fetchall()
            self.assertEqual(conn.execute("SELECT length(zeroblob(1000))").fetchone()[0], 1000)


class DataFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.new = make_db(self.out / "1.60.1.71139" / "wow.db", SPELL_DB)
        write(self.out / "1.60.1.71139" / "manifest.json",
              json.dumps({"tables": {"Light": {"layouthash": "ABCD1234", "rows": {"plain": 1}}}}))
        # older build, CSVs only (retention plan)
        write(self.out / "1.60.1.70500" / "db2_hotfixed" / "SpellName.csv",
              "ID,Name_lang\n6343,Thunderclap\n")
        write(self.out / "1.60.1.70500" / "db2_hotfixed" / "Light.csv",
              "ID,ContinentID," + ",".join(f"LightParamsID[{i}]" for i in range(8)) + "\n1,0,9,0,0,0,0,0,0,0\n")
        (self.out / "wow_classic_beta-1.60.1.70100" / "db2").mkdir(parents=True)
        (self.out / "1.15.9.69722" / "db2").mkdir(parents=True)


class BuildsTest(DataFixture):
    def test_pick_and_not_retained(self):
        src = builds.source(self.cfg)
        self.assertEqual(builds.pick(src).version, "1.60.1.71139")
        with self.assertRaises(builds.BuildError) as cm:
            builds.pick(src, "1.60.1.70500")
        self.assertIn("no wow.db", str(cm.exception))
        with self.assertRaises(builds.BuildError) as cm:
            builds.pick(src, "1.60.1.71200")
        self.assertIn("NOT RETAINED", str(cm.exception))
        self.assertEqual(dm_mod.not_retained(src.dm), ["1.60.1.71200"])   # beta entry not listed
        kinds = {b.version: b.kind for b in dm_mod.build_dirs(src.dm)}
        self.assertEqual(kinds["wow_classic_beta-1.60.1.70100"], "beta")
        self.assertEqual(kinds["1.15.9.69722"], "sod_reference")

    def test_retention_plan(self):
        src = builds.source(self.cfg)
        items = {i.build: i for i in retention.plan(src.dm, keep=1)}
        self.assertEqual(items["1.60.1.71139"].action, "keep")
        self.assertEqual(items["1.60.1.70500"].action, "keep")          # already CSVs only
        self.assertEqual(items["wow_classic_beta-1.60.1.70100"].action, "drop folder")
        self.assertEqual(items["1.15.9.69722"].action, "keep")
        self.assertTrue(self.new.is_file())                              # plan removes nothing
        with self.assertRaises(ValueError):
            retention.plan(src.dm, keep=0)


class ResolveTest(DataFixture):
    def resolve(self, kind, q):
        meta = Meta("http://127.0.0.1:9", self.defs, "1.60.1.71139", prefer="wowdbdefs")
        with db.connect(self.new) as conn:
            return resolve.resolve(conn, meta, kind, q)

    def test_spell(self):
        r = self.resolve("spell", "thunder clap")
        self.assertEqual([m["id"] for m in r["matches"]], [6343, 8198])    # exact before substring
        m = r["matches"][0]
        self.assertEqual(m["fields"]["rank"], "Rank 1")
        self.assertEqual(m["fields"]["reachable"]["reachable"], 1)
        self.assertEqual(m["fields"]["reachable"]["root_name"], "Arms")
        self.assertEqual(r["matches"][1]["fields"]["reachable"]["root_name"], "Thunderfury")
        self.assertIsNone(m["fields"]["sod_tag"])
        r = self.resolve("spell", "Clapper")
        self.assertEqual(r["matches"][0]["fields"]["sod_tag"]["tier"], "sod_rune")
        r = self.resolve("spell", "77")
        self.assertTrue(r["matches"][0]["hotfix_only"])
        self.assertIn("error", self.resolve("spell", "999"))

    def test_item_and_quest(self):
        r = self.resolve("item", 19019)
        f = r["matches"][0]["fields"]
        self.assertEqual(f["ClassID"], "Weapon (2)")
        self.assertEqual(f["SubclassID"], "Sword (7)")
        r = self.resolve("item", "720")
        self.assertTrue(r["matches"][0]["hotfix_only"])
        self.assertEqual(r["matches"][0]["fields"]["SubclassID"], "Cloth (1)")
        self.assertIn("error", self.resolve("quest", "Some Quest"))
        with self.assertRaises(ValueError):
            self.resolve("pet", 1)


class HistoryTest(DataFixture):
    def test_across_db_and_csv(self):
        src = builds.source(self.cfg)
        h = history.history(src, "spell", 6343)
        self.assertEqual([b["source"] for b in h["builds"]], ["CSV", "wow.db"])
        ch = [c for c in h["changes"] if c["table"] == "SpellName"]
        self.assertEqual(ch[0]["fields"], {"Name_lang": ["Thunderclap", "Thunder Clap"]})
        self.assertIn({"table": "Spell", "row": 6343, "build": "1.60.1.71139"}, h["first_seen"])
        self.assertEqual(h["not_retained"], ["1.60.1.71200"])
        h = history.history(src, None, 453, table="Light", column="LightParamsID_0")
        self.assertEqual([c["change"] for c in h["changes"]], ["added"])

    def test_table_and_column_must_be_names(self):
        from scryer.modules import data
        write(self.root / "leak.csv", "ID,Secret\n1,x\n")
        for table, column in (("../../../../leak", "ID"), (str(self.root / "leak"), "ID"),
                              ('Light" --', "ID"), ("Light", 'ID" OR 1=1 --')):
            out = data.history_tool(self.cfg, "", 1, table, column)
            self.assertIn("error", out["data"], (table, column))
            self.assertNotIn("builds", out["data"])                 # nothing was read


class ConventionsTest(unittest.TestCase):
    def test_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = write(Path(tmp) / "SKILL.md", """\
                # Q
                ## The three prefixes
                prefix text
                ## Join paths
                ### Spells
                spell joins
                ### Creatures, quests, zones
                quests
                ## Rules
                ### 1. Resolve foreign keys
                rule one
                ### 2. Arrays
                rule two
                ---
                ## Before answering
                - check
                """)
            secs = conventions.load(p)
            self.assertEqual(secs["rule2"].text, "rule two")
            self.assertEqual(secs["rule1"].title, "Resolve foreign keys")
            self.assertEqual(secs["join:creatures"].text, "quests")
            self.assertEqual(secs["prefixes"].text, "prefix text")
            self.assertTrue(conventions.rules_text(p).startswith("## Rules"))


class ToolTest(DataFixture):
    def test_query_tool(self):
        from scryer.modules import data
        out = data.query_tool(self.cfg, "SELECT ID FROM Light WHERE LightParamsID_0 = 453")
        self.assertEqual(out["data"]["rows"], [[1]])
        self.assertEqual(out["verified"], "measured")
        self.assertEqual(out["data"]["rules"][0]["id"], "rule2")
        self.assertIn("Array columns are flattened", out["data"]["rules"][0]["text"])
        out = data.query_tool(self.cfg, "SELECT * FROM Light")
        self.assertIn("unbounded", out["data"]["refused"])
        out = data.query_tool(self.cfg, "SELECT * FROM Missing")
        self.assertIn("rule7", [r["id"] for r in out["data"]["rules"]])
        real = db.QUERY_SECONDS
        db.QUERY_SECONDS = 0.3
        try:
            out = data.query_tool(self.cfg, "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 "
                                            "FROM c) SELECT count(*) FROM c")
        finally:
            db.QUERY_SECONDS = real
        self.assertIn("interrupted", out["data"]["sql_error"])
        out = data.schema_tool(self.cfg, "light")
        self.assertIn("LightParamsID_0..7: ? fk LightParams::ID", out["data"]["columns"])
        self.assertEqual(out["data"]["referenced_by"], [])


class LiteralIdsTest(unittest.TestCase):
    def test_extraction(self):
        from scryer.modules.api import scan
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp) / "a.lua", """\
                local a = C_Spell.GetSpellInfo(6343)
                local b = GetItemCount(19019, true)
                local c = C_Container.GetContainerItemInfo(0, 1)
                local d = GetSpellBookItemInfo(3, "spell")
                -- GetSpellInfo(1)
                """)
            got = [(k, i, ln) for k, i, _f, ln, _c in scan.literal_ids(Path(tmp))]
            self.assertEqual(got, [("spell", 6343, 1), ("item", 19019, 2)])


if __name__ == "__main__":
    unittest.main()
