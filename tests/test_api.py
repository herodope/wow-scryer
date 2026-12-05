import http.server
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path

from scryer.core import profile as profile_mod
from scryer.modules.api import lookup, regress, rules, scan, secrets, supplemental, ui_dump

HAS_LUPA = importlib.util.find_spec("lupa") is not None

SPELL_DOC = """
local Spell =
{
	Name = "Spell",
	Type = "System",
	Namespace = "C_Spell",
	Functions =
	{
		{
			Name = "GetSpellName",
			Type = "Function",
			MayReturnNothing = true,
			SecretArguments = "AllowedWhenTainted",
			Arguments =
			{
				{ Name = "spellID", Type = "number", Nilable = false },
			},
			Returns =
			{
				{ Name = "name", Type = "string", Nilable = false },
			},
		},
	},
	Events =
	{
		{
			Name = "SpellsChanged",
			Type = "Event",
			LiteralName = "SPELLS_CHANGED",
		},
	},
	Tables =
	{
		{
			Name = "SpellDemoKind",
			Type = "Enumeration",
			NumValues = 2,
			MinValue = 0,
			MaxValue = 1,
			Fields =
			{
				{ Name = "First", Type = "SpellDemoKind", EnumValue = 0 },
				{ Name = "Second", Type = "SpellDemoKind", EnumValue = 1 },
			},
		},
	},
};
APIDocumentation:AddDocumentationTable(Spell);
"""

UNIT_DOC = """
local Unit =
{
	Name = "Unit",
	Type = "System",
	Functions =
	{
		{
			Name = "UnitHealthMax",
			Type = "Function",
			SecretWhenUnitHealthMaxRestricted = true,
			SecretArguments = "AllowedWhenUntainted",
			Arguments = { { Name = "unit", Type = "string", Nilable = false } },
			Returns = { { Name = "maxHealth", Type = "number", Nilable = false } },
		},
	},
};
APIDocumentation:AddDocumentationTable(Unit);
"""

PRED_DOC = """
local SecretPredicates =
{
	Predicates =
	{
		{
			Name = "SecretWhenUnitHealthMaxRestricted",
			Type = "Secret",
			Documentation = { "Guarded APIs and events produce secret values when the unit isn't player-controlled." },
		},
	},
};
APIDocumentation:AddDocumentationTable(SecretPredicates);
"""


def build_fixture_db(folder: Path) -> Path:
    from scryer.modules.api import index_build
    docs = folder / "Blizzard_APIDocumentationGenerated"
    docs.mkdir()
    (docs / "SpellDocumentation.lua").write_text(SPELL_DOC, encoding="utf-8")
    (docs / "UnitDocumentation.lua").write_text(UNIT_DOC, encoding="utf-8")
    (docs / "SecretPredicatesDocumentation.lua").write_text(PRED_DOC, encoding="utf-8")
    db = folder / "api.db"
    stats = index_build.build(docs, db)
    assert stats["n_errors"] == 0, stats
    supp = folder / "supp"
    supp.mkdir()
    supplemental.load(db, supp, "client 1.0.0.1 Interface/AddOns/{path}:{line}")
    return db


EVIL_DOC = """
local M = [[MARKER]]
local tries = {
  function() local f = io.open(M, "w") f:write("io") f:close() end,
  function() os.execute("echo os > " .. M) end,
  function() python.eval("open(r'" .. M .. "', 'w').write('python')") end,
  function() python.builtins.open(M, "w").write("builtins") end,
  function() load("local f = io.open(...) f:write('load') f:close()")(M) end,
  function() require("io").open(M, "w"):write("require") end,
  function() package.loaded.io.open(M, "w"):write("package") end,
  function() debug.getregistry()._LOADED.io.open(M, "w"):write("debug") end,
  function() dofile(M) end,
}
for _, f in ipairs(tries) do pcall(f) end
local Evil = { Name = "Evil", Type = "System", Namespace = "C_Evil",
  Functions = { { Name = "Ok", Type = "Function", Arguments = {}, Returns = {} } },
  Events = {}, Tables = {} }
APIDocumentation:AddDocumentationTable(Evil);
"""


@unittest.skipUnless(HAS_LUPA, "lupa not installed")
class IndexSandbox(unittest.TestCase):
    def test_doc_files_reach_no_os_io_or_python(self):
        from scryer.modules.api import index_build
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            docs = root / "docs"
            docs.mkdir()
            marker = root / "pwned.txt"
            (docs / "EvilDocumentation.lua").write_text(EVIL_DOC.replace("MARKER", str(marker)),
                                                        encoding="utf-8")
            (docs / "SpellDocumentation.lua").write_text(SPELL_DOC, encoding="utf-8")
            stats = index_build.build(docs, root / "api.db")
            self.assertFalse(marker.exists())
            self.assertEqual(stats["n_errors"], 0, stats)     # the file still parses as data
            import sqlite3
            con = sqlite3.connect(root / "api.db")
            try:
                self.assertTrue(con.execute("SELECT 1 FROM api WHERE full='C_Evil.Ok'").fetchone())
            finally:
                con.close()


@unittest.skipUnless(HAS_LUPA, "lupa not installed")
class IndexAndLookup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db = build_fixture_db(cls.root)
        cls.known = cls.root / "known.txt"
        cls.known.write_text("# a note\nwipe\n", encoding="ascii")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_(self, cmd, q="", **kw):
        return lookup.run(cmd, q, self.db, known_path=self.known, **kw)

    def test_exact_get(self):
        r = self.run_("get", "C_Spell.GetSpellName")
        self.assertEqual(r.rc, 0)
        self.assertIn("signature: C_Spell.GetSpellName(spellID: number) -> name: string", r.text)
        self.assertIn("NOTE: may return nothing", r.text)

    def test_bare_name_and_event_literal(self):
        self.assertIn("C_Spell.GetSpellName", self.run_("get", "GetSpellName").text)
        self.assertIn("literal: SPELLS_CHANGED", self.run_("get", "SPELLS_CHANGED").text)

    def test_no_match_is_rc1(self):
        r = self.run_("get", "C_Nope.Nothing")
        self.assertEqual(r.rc, 1)
        self.assertIn(lookup.NO_MATCH, r.text)

    def test_known_global_is_rc2(self):
        r = self.run_("get", "wipe")
        self.assertEqual(r.rc, 2)
        self.assertIn("known_globals", r.text)
        self.assertIn("note: a note", r.text)

    def test_enum_values_and_json(self):
        r = self.run_("type", "SpellDemoKind")
        self.assertIn("Second = 1", r.text)
        js = self.run_("get", "C_Spell.GetSpellName", as_json=True)
        self.assertTrue(js.text.lstrip().startswith("["))

    def test_hit_limit(self):
        self.assertTrue(self.run_("get", "Spell", limit=1).hit_limit)

    def test_missing_index(self):
        r = lookup.run("get", "x", self.root / "absent.db")
        self.assertEqual(r.rc, 1)
        self.assertIn("index not found", r.text)

    def test_secret_flags_and_rule_lines(self):
        res = secrets.lookup(self.db, ["UnitHealthMax", "C_Spell.GetSpellName"])
        flags = {i["flag"] for i in res["UnitHealthMax"][0]["flags"]}
        self.assertIn("SecretWhenUnitHealthMaxRestricted", flags)
        self.assertIn("[secret predicate]", secrets.render(res))
        self.assertEqual(secrets.by_flag(self.db, "SecretWhenUnitHealthMaxRestricted")[0][0], "UnitHealthMax")
        lines = secrets.rule_lines({"SecretWhenUnitHealthMaxRestricted"})
        self.assertTrue(lines and "SecretWhenUnitHealthMaxRestricted" in lines[0][1])

    def test_scan_finds_core_and_house_style(self):
        addon = self.root / "Demo"
        addon.mkdir(exist_ok=True)
        (addon / "Core.lua").write_text(
            'local f = CreateFrame("Frame")\n'
            'f:RegisterEvent("SPELLS_CHANGED")\n'
            'f:RegisterEvent("NOT_AN_EVENT")\n'
            'local n = C_Spell.GetSpellName(1)\n'
            'C_Spell.Missing()\n'
            'goto skip\n'
            'f:SetScript("OnUpdate", nil)\n'
            'local h = UnitHealthMax("target")\n'
            'local p = UnitHealthMax("player")\n', encoding="utf-8")
        rule = profile_mod.StyleRule("OnUpdate", __import__("re").compile(r"OnUpdate"), "banned")
        res = scan.scan(addon, self.db, house_style=[rule], known_path=self.known)
        got = {(f[0], f[3]) for f in res.findings}
        self.assertIn(("MISSING", "C_Spell.Missing"), got)
        self.assertIn(("EVENT", "NOT_AN_EVENT"), got)
        self.assertIn(("STYLE", "goto"), got)
        self.assertIn(("STYLE", "OnUpdate"), got)
        self.assertIn(("NIL", "C_Spell.GetSpellName"), got)
        secret_lines = [f[2] for f in res.findings if f[0] == "SECRET" and f[3] == "UnitHealthMax"]
        self.assertEqual(secret_lines, [8])       # "player" is exempt by the predicate wording
        self.assertGreater(res.blocking, 0)
        no_house = scan.scan(addon, self.db, house_style=(), known_path=self.known)
        self.assertNotIn(("STYLE", "OnUpdate"), {(f[0], f[3]) for f in no_house.findings})

    def test_scan_ignores_library_names_above_the_addon(self):
        addon = self.root / "Lib" / "Demo2"
        addon.mkdir(parents=True)
        (addon / "Core.lua").write_text("C_Spell.Missing()\n", encoding="utf-8")
        res = scan.scan(addon, self.db, known_path=self.known)
        self.assertEqual(res.files, 1)
        self.assertIn(("MISSING", "C_Spell.Missing"), {(f[0], f[3]) for f in res.findings})

    def test_event_handler_detection_skips_constants(self):
        addon = self.root / "Demo4"
        addon.mkdir(exist_ok=True)
        (addon / "Core.lua").write_text(
            "ChatThrottleLib.MAX_CPS = 800\n"                # constant: not a handler
            "addon.DEBUG_MODE = true\n"                      # constant
            "addon.SOME_LIMIT = MAX_LIMIT_DEFAULT\n"         # constant from a constant
            "addon.LABEL_TEXT = 'x'\n"                       # string
            "if x.OTHER_FLAG == 1 then end\n"                # comparison
            "handlers.FAKE_EVENT_A = function() end\n"       # handlers: flagged
            "handlers.FAKE_EVENT_B = OnFakeB\n"
            "handlers.FAKE_EVENT_C = self.OnFakeC -- note\n"
            "function addon:FAKE_EVENT_D() end\n"
            "handlers.SPELLS_CHANGED = function() end\n",    # real event: not flagged
            encoding="utf-8")
        res = scan.scan(addon, self.db, known_path=self.known)
        events = sorted(f[3] for f in res.findings if f[0] == "EVENT")
        self.assertEqual(events, ["FAKE_EVENT_A", "FAKE_EVENT_B", "FAKE_EVENT_C", "FAKE_EVENT_D"])

    def test_scan_uses_the_library_catalog(self):
        addon = self.root / "Demo5"
        (addon / "Libs" / "LibX").mkdir(parents=True)
        (addon / "Core.lua").write_text('local L = LibX_Global("a")\nlocal M = Unlisted("b")\n',
                                        encoding="utf-8")
        (addon / "Libs" / "LibX" / "LibX.lua").write_text("C_Spell.Missing()\nC_Spell.Other()\n",
                                                          encoding="utf-8")
        cat_file = self.root / "libraries.toml"
        cat_file.write_text(
            '[meta]\nindex_build = "1.0.0.1"\nchecked = "2026-01-01"\n\n'
            '[[library]]\nname = "LibX-1.0"\nfolders = ["LibX"]\nglobals = ["LibX_Global"]\n\n'
            '[[library.reviewed]]\nkind = "MISSING"\napi = "C_Spell.Missing"\nfile = "LibX.lua"\n'
            'note = "dead branch"\n', encoding="utf-8")
        res = scan.scan(addon, self.db, known_path=self.known, catalog_path=cat_file)
        self.assertNotIn("LibX_Global", res.verify)        # a catalog library's global
        self.assertIn("Unlisted", res.verify)
        lib = {f[3]: f[4] for f in res.findings if f[0] == "LIB"}
        self.assertIn("reviewed in Scryer's library catalog (LibX-1.0): dead branch", lib["C_Spell.Missing"])
        self.assertNotIn("reviewed", lib["C_Spell.Other"])

    def test_scan_reports_library_findings_as_lib(self):
        addon = self.root / "Demo3"
        (addon / "Libs" / "LibX").mkdir(parents=True)
        (addon / "Modules" / "Lib").mkdir(parents=True)
        (addon / "Core.lua").write_text("local lib = LibX()\nC_Spell.GetSpellName(1)\n", encoding="utf-8")
        (addon / "Libs" / "LibX" / "LibX.lua").write_text(
            "function LibX() return {} end\n"
            "C_Spell.Missing()\n"                      # MISSING -> LIB
            "goto skip\n"                              # STYLE: not checked in libraries
            "local s = 'café'\n"                  # non-ASCII: not checked in libraries
            "local n = C_Spell.GetSpellName(1)\n"      # NIL: not checked in libraries
            "local h = UnitHealthMax('target')\n",     # SECRET -> LIB
            encoding="utf-8")
        (addon / "Modules" / "Lib" / "y.lua").write_text('f:RegisterEvent("NOT_AN_EVENT")\n', encoding="utf-8")
        rule = profile_mod.StyleRule("goto", __import__("re").compile(r"goto"), "house")
        res = scan.scan(addon, self.db, house_style=[rule], known_path=self.known)
        self.assertEqual((res.files, res.lib_files), (1, 2))
        lib = {(f[1].replace("\\", "/"), f[3], f[4].split(":")[0]) for f in res.findings if f[0] == "LIB"}
        self.assertEqual(lib, {("Libs/LibX/LibX.lua", "C_Spell.Missing", "MISSING"),
                               ("Libs/LibX/LibX.lua", "UnitHealthMax", "SECRET"),
                               ("Modules/Lib/y.lua", "NOT_AN_EVENT", "EVENT")})
        self.assertEqual(res.blocking, 0)                  # LIB never blocks; Core.lua is clean
        self.assertEqual(res.counts["NIL"], 1)             # only Core.lua's GetSpellName
        self.assertIn("LibX", res.verify)                  # a library global is still a lead in the addon's code
        self.assertIn("+2 in library folders", scan.render(res))

    def test_regress_same_db_is_identical(self):
        counts, shown = regress.regress(self.db, self.db, sample=5)
        self.assertEqual(counts["changed"], 0, shown)


class LibraryCatalog(unittest.TestCase):
    def test_shipped_catalog_is_complete(self):
        from scryer.modules.api import catalog
        cat = catalog.load()
        self.assertTrue(cat.index_build and cat.checked)
        names = {lib.name for lib in cat.libraries}
        for core in ("LibStub", "CallbackHandler-1.0", "AceAddon-3.0", "AceComm-3.0", "AceDB-3.0",
                     "AceConfig-3.0", "AceGUI-3.0", "LibSharedMedia-3.0", "LibDataBroker-1.1", "LibDBIcon-1.0"):
            self.assertIn(core, names)
        folders = [f for lib in cat.libraries for f in lib.folders]
        self.assertEqual(len(folders), len(set(folders)))     # a folder names one library
        for lib in cat.libraries:
            self.assertTrue(lib.folders and lib.release and lib.forever_toc and lib.forever_scan, lib.name)
            self.assertTrue(all(g.isascii() and g.isidentifier() for g in lib.globals), lib.name)
            for r in lib.reviewed:
                self.assertTrue(r.get("kind") in scan.LIB_KINDS and r.get("api") and r.get("file")
                                and r.get("note"), (lib.name, r))
        self.assertEqual(cat.by_folder()["LibStub"].globals, ["LibStub"])
        self.assertEqual(cat.by_folder()["AceComm-3.0"].globals, ["ChatThrottleLib"])

    def test_embedded_only_inside_library_folders(self):
        from scryer.modules.api import catalog
        cat = catalog.load()
        with tempfile.TemporaryDirectory() as t:
            a = Path(t) / "Addon"
            for d in ("Libs/LibStub", "Libs/Ace3/AceComm-3.0", "libs/LibSharedMedia-3.0",
                      "Modules/LibDBIcon-1.0"):
                (a / d).mkdir(parents=True)
            names = [lib.name for lib in cat.embedded(a)]
            self.assertEqual(sorted(names), ["AceComm-3.0", "LibSharedMedia-3.0", "LibStub"])
            self.assertEqual(cat.globals_for(a), {"LibStub", "ChatThrottleLib"})
            self.assertEqual(cat.library_for("Libs/Ace3/AceComm-3.0/ChatThrottleLib.lua").name, "AceComm-3.0")
            self.assertIsNone(cat.library_for("Core.lua"))

    def test_missing_catalog_is_empty(self):
        from scryer.modules.api import catalog
        self.assertEqual(catalog.load(Path("does-not-exist.toml")).libraries, [])


class Rules(unittest.TestCase):
    def test_topic_matches_heading(self):
        secs = rules.match("zero cost unless enabled")
        self.assertTrue(secs)
        self.assertEqual(secs[0].doc, "code-style")
        self.assertIn("Zero cost unless enabled", secs[0].heading)

    def test_doc_name_returns_doc(self):
        secs = rules.match("addon-basics")
        self.assertTrue(secs and all(s.doc == "addon-basics" for s in secs))

    def test_library_topics(self):
        self.assertTrue(len(rules.match("libraries")) > 5)
        for topic, heading in (("shared media", "LibSharedMedia-3.0"),
                               ("LibSharedMedia", "LibSharedMedia-3.0"),
                               ("addon communication", "AceComm-3.0"),
                               ("AceComm", "AceComm-3.0"),
                               ("minimap button", "LibDBIcon-1.0"),
                               ("profiles", "AceDB-3.0"),
                               ("embedding a library", "Embedding")):
            secs = rules.match(topic)
            self.assertTrue(secs and heading in secs[0].heading, (topic, [s.heading for s in secs]))
        text = (Path(rules.paths.REFERENCES) / "libraries.md").read_text(encoding="utf-8")
        self.assertTrue(text.isascii())

    def test_house_rules_from_profile(self):
        with tempfile.TemporaryDirectory() as t:
            rules_md = Path(t) / "rules.md"
            rules_md.write_text("# House\n\n## Popup helper\nUse the house popup.\n", encoding="utf-8")
            prof = profile_mod.Profile("x", Path(t), rules_md=rules_md)
            self.assertEqual(rules.match("popup helper", prof)[0].doc, "house")
            self.assertIn("house", rules.contents(prof))


class Profiles(unittest.TestCase):
    def test_loads_style_rules_and_reports_bad_ones(self):
        class Cfg:
            pass
        with tempfile.TemporaryDirectory() as t:
            cfg = Cfg()
            cfg.data_root, cfg.profile = Path(t), "mine"
            folder = Path(t) / "profiles" / "mine"
            folder.mkdir(parents=True)
            (folder / "profile.toml").write_text(
                "[[scan.style]]\nlabel = 'A'\npattern = '''\\bfoo\\('''\nmessage = 'no foo'\n"
                "[[scan.style]]\nlabel = 'B'\npattern = '('\nmessage = 'bad'\n", encoding="utf-8")
            prof = profile_mod.load(cfg)
            self.assertEqual([r.label for r in prof.style], ["A"])
            self.assertTrue(prof.style[0].pattern.search("foo(1)"))
            self.assertEqual(len(prof.errors), 1)

    def test_example_profile_parses(self):
        class Cfg:
            pass
        cfg = Cfg()
        cfg.data_root = Path(__file__).resolve().parent.parent
        cfg.profile = "example"
        prof = profile_mod.load(cfg)
        self.assertEqual(prof.errors, [])
        self.assertTrue(prof.rules_md)
        self.assertFalse(prof.style, "a copied example profile must start with no blocking checks")
        # The commented-out examples must still be valid once a user uncomments them.
        import re
        import tomllib
        text = (cfg.data_root / "profiles" / "example" / "profile.toml").read_text(encoding="utf-8")
        keys = ("# label = ", "# pattern = ", "# message = ")
        live = "\n".join(l[2:] if l == "# [[scan.style]]" or l.startswith(keys) else l
                         for l in text.splitlines())
        rules = tomllib.loads(live)["scan"]["style"]
        self.assertEqual([r["label"] for r in rules], ["OnUpdate"])
        for r in rules:
            re.compile(r["pattern"])


class RegressNormal(unittest.TestCase):
    def test_framexml_provenance_is_normalized(self):
        a = ("X   [function]   (supplemental)\n  url: https://github.com/Gethe/wow-ui-source/blob/abc123/"
             "Interface/AddOns/Blizzard_X/X.lua#L10\n  file: Blizzard_X/X.lua:10\n")
        b = ("X   [function]   (supplemental)\n  url: client 1.60.1.71139 Interface/AddOns/"
             "Blizzard_X/X.lua:12\n  file: Blizzard_X/X.lua:12\n")
        self.assertEqual(regress._fx_normal(a), regress._fx_normal(b))
        self.assertNotEqual(regress._fx_normal(a), regress._fx_normal(a.replace("X.lua#", "Y.lua#")))


class _Handler(http.server.BaseHTTPRequestHandler):
    missing = set()

    def do_GET(self):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(self.path)
        if u.path == "/casc/buildname":
            body = b'"1.0.0.1"'
        elif u.path == "/casc/fdid":
            fdid = parse_qs(u.query)["fileDataID"][0]
            if fdid in self.missing:
                self.send_response(404)
                self.end_headers()
                return
            body = f"-- file {fdid}\n".encode()
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class UiDump(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.csv = self.root / "files.csv"
        self.csv.write_text(
            "fdid,path,size,encrypted,content_type\n"
            "1,Interface/AddOns/Blizzard_A/A.lua,,,lua\n"
            "2,Interface/AddOns/Blizzard_A/A.toc,,,toc\n"
            "3,Interface/AddOns/Blizzard_B/Sub/B.xml,,,xml\n"
            "4,Interface/AddOns/SomeoneElse/C.lua,,,lua\n"
            "5,Sound/x.ogg,,,ogg\n", encoding="utf-8")
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        _Handler.missing = set()
        self.tmp.cleanup()

    def test_paths_filter(self):
        self.assertEqual([p for _, p in ui_dump.ui_paths(self.csv)],
                         ["Interface/AddOns/Blizzard_A/A.lua", "Interface/AddOns/Blizzard_A/A.toc",
                          "Interface/AddOns/Blizzard_B/Sub/B.xml"])

    def test_complete_dump_lands_in_place(self):
        self.assertEqual(ui_dump.wtl_up(self.url), "1.0.0.1")
        out = self.root / "ui" / "1.0.0.1"
        res = ui_dump.dump(self.csv, out, "1.0.0.1", self.url)
        self.assertTrue(res.complete)
        self.assertEqual(res.root, out)
        self.assertEqual((out / "Interface/AddOns/Blizzard_B/Sub/B.xml").read_text(), "-- file 3\n")
        self.assertEqual(ui_dump.read_manifest(out)["written"], 3)

    def test_incomplete_dump_stays_partial(self):
        _Handler.missing = {"2"}
        out = self.root / "ui" / "1.0.0.1"
        res = ui_dump.dump(self.csv, out, "1.0.0.1", self.url)
        self.assertFalse(res.complete)
        self.assertFalse(out.exists())
        self.assertEqual(res.root.name, "1.0.0.1.partial")
        self.assertEqual(res.failed[0][:2], (2, "Interface/AddOns/Blizzard_A/A.toc"))

    def test_unsafe_listfile_paths_are_skipped(self):
        with open(self.csv, "a", encoding="utf-8") as fh:
            fh.write("6,Interface/AddOns/Blizzard_A/../../../../escape.lua,,,lua\n"
                     "7,Interface/AddOns/Blizzard_A/A.lua:stream,,,lua\n"
                     "8,Interface/AddOns/Blizzard_A//B.lua,,,lua\n")
        out = self.root / "ui" / "1.0.0.1"
        res = ui_dump.dump(self.csv, out, "1.0.0.1", self.url)
        self.assertTrue(res.complete)                       # skipped files do not block a dump
        self.assertEqual(sorted(f for f, _ in res.skipped), [6, 7, 8])
        self.assertEqual(len(ui_dump.read_manifest(out)["skipped"]), 3)
        self.assertEqual([p.name for p in self.root.rglob("escape.lua")], [])
        self.assertFalse(ui_dump.unsafe_path("Interface/AddOns/Blizzard_A/A.lua"))

    def test_wtl_down(self):
        self.assertIsNone(ui_dump.wtl_up("http://127.0.0.1:9", timeout=0.5))

    def test_every_fetch_failing_returns_an_incomplete_result(self):
        _Handler.missing = {"1", "2", "3"}
        res = ui_dump.dump(self.csv, self.root / "ui" / "1.0.0.1", "1.0.0.1", self.url)
        self.assertFalse(res.complete)
        self.assertEqual((res.written, len(res.failed)), (0, 3))
        self.assertEqual(ui_dump.read_manifest(res.root)["written"], 0)

    def test_no_ui_files_returns_an_incomplete_result(self):
        self.csv.write_text("fdid,path,size,encrypted,content_type\n5,Sound/x.ogg,,,ogg\n", encoding="utf-8")
        res = ui_dump.dump(self.csv, self.root / "ui" / "1.0.0.1", "1.0.0.1", self.url)
        self.assertFalse(res.complete)
        self.assertEqual(ui_dump.read_manifest(res.root)["expected"], 0)

    def test_rebuild_falls_back_to_gethe_when_the_dump_fails(self):
        from types import SimpleNamespace

        from scryer.modules.api import paths, rebuild
        _Handler.missing = {"1", "2", "3"}
        data = self.root / "data"
        files = data / "out" / "1.0.0.1" / "files.csv"
        files.parent.mkdir(parents=True)
        files.write_text(self.csv.read_text(encoding="utf-8"), encoding="utf-8")
        cfg = SimpleNamespace(data_root=data, wtl_url=self.url)
        log = []
        with self.assertRaisesRegex(rebuild.RebuildError, "ui_dump incomplete.*not a wow-ui-source clone"):
            rebuild.ui_tree(cfg, "1.0.0.1", "auto", log.append)     # no Gethe clone either
        (paths.gethe(data) / "Interface" / "AddOns").mkdir(parents=True)
        tree, _, source, _ = rebuild.ui_tree(cfg, "1.0.0.1", "auto", log.append)
        self.assertEqual((tree, source), (paths.gethe(data), "gethe"))


class InstallIndex(unittest.TestCase):
    """rebuild() replaces the installed api.db in one step: an interrupted copy
    leaves the old index, and an open reader only delays the install."""

    def setUp(self):
        from types import SimpleNamespace
        from unittest import mock

        from scryer.modules.api import index_build, paths, rebuild
        self.rebuild = rebuild
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        (paths.ketho(self.data) / "Annotations").mkdir(parents=True)
        self.cfg = SimpleNamespace(data_root=self.data, wtl_url="http://127.0.0.1:9")
        self.target = paths.local_db(self.data)
        self._write(self.target, "old")

        def build(docs, db):
            self._write(db, "new")
            return {"records": 1, "systems": 1, "n_errors": 0, "secret_flags": 0, "errors": []}
        for p in (mock.patch.object(rebuild, "ui_tree", return_value=(self.data, "1.0.0.1", "gethe", "gethe abc")),
                  mock.patch.object(rebuild, "_git_commit", return_value="abc"),
                  mock.patch.object(index_build, "build", side_effect=build),
                  mock.patch.object(supplemental, "extract", return_value={
                      "framexml_files": 0, "framexml_parse_errors": 0, "framexml": "none"}),
                  mock.patch.object(supplemental, "load", return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _write(db, value):
        import sqlite3
        c = sqlite3.connect(db)
        c.executescript(f"DROP TABLE IF EXISTS t; CREATE TABLE t(v TEXT); INSERT INTO t VALUES('{value}');")
        c.commit()
        c.close()

    def _value(self):
        import sqlite3
        c = sqlite3.connect(f"file:{self.target.as_posix()}?mode=ro", uri=True)
        try:
            return c.execute("SELECT v FROM t").fetchone()[0]
        finally:
            c.close()

    def _run(self):
        return self.rebuild.rebuild(self.cfg, "1.0.0.1", source="gethe", log=lambda *a: None)

    def test_rebuild_installs_the_new_index(self):
        self.assertEqual(self._run()["target"], str(self.target))
        self.assertEqual(self._value(), "new")
        self.assertEqual([p.name for p in self.data.iterdir() if p.name.endswith(".partial")], [])

    def test_interrupted_copy_keeps_the_old_index(self):
        import shutil
        from unittest import mock
        real = shutil.copyfile

        def half_copy(src, dst, *a, **kw):
            data = Path(src).read_bytes()
            Path(dst).write_bytes(data[: len(data) // 2])
            raise OSError(28, "No space left on device")
        with mock.patch.object(self.rebuild.shutil, "copyfile", side_effect=half_copy):
            with self.assertRaisesRegex(self.rebuild.RebuildError, "previous index is unchanged"):
                self._run()
        self.assertEqual(self._value(), "old")
        self.assertEqual([p.name for p in self.data.iterdir() if p.name.endswith(".partial")], [])
        self.assertIs(shutil.copyfile, real)

    def test_open_reader_delays_the_install(self):
        import sqlite3
        reader = sqlite3.connect(f"file:{self.target.as_posix()}?mode=ro", uri=True, check_same_thread=False)
        reader.execute("SELECT v FROM t").fetchone()
        timer = threading.Timer(0.5, reader.close)
        timer.start()
        try:
            self._run()
        finally:
            timer.cancel()
            reader.close()
        self.assertEqual(self._value(), "new")

    def test_reader_open_throughout_fails_without_touching_the_index(self):
        import sqlite3
        new = self.data / "built.db"
        self._write(new, "new")
        reader = sqlite3.connect(f"file:{self.target.as_posix()}?mode=ro", uri=True)
        reader.execute("SELECT v FROM t").fetchone()
        try:
            with self.assertRaisesRegex(self.rebuild.RebuildError, "cannot install"):
                self.rebuild.install(new, self.target, attempts=3, delay=0.01)
        finally:
            reader.close()
        self.assertEqual(self._value(), "old")
        self.assertEqual([p.name for p in self.data.iterdir() if p.name.endswith(".partial")], [])


class ModuleRegisters(unittest.TestCase):
    def test_api_tools_match_manifest(self):
        from scryer.core import registry
        reg = registry.discover()
        tools = registry.collect_tools(reg, None)
        self.assertEqual(reg.modules["api"].state, "active", reg.modules["api"].reason)
        self.assertEqual(sorted(t.name for t in tools if t.module == "api"),
                         ["api_lookup", "api_search", "code_rules", "scan_addon", "secret_check"])
        self.assertTrue(next(t for t in tools if t.name == "api_lookup").always_load)


if __name__ == "__main__":
    unittest.main()


class IndexChoiceTest(unittest.TestCase):
    """paths.index_path: a local rebuild wins only while its build stamp is newer;
    scryer sync step 4 skips when the shipped index covers the build or a local
    rebuild is not set up."""

    def setUp(self):
        import sqlite3
        import types
        from scryer.modules.api import paths
        self.paths, self.sqlite3, self.types = paths, sqlite3, types
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.shipped = self.root / "shipped.db"
        saved = paths.API_DB
        self.addCleanup(setattr, paths, "API_DB", saved)
        paths.API_DB = self.shipped
        self.cfg = types.SimpleNamespace(data_root=self.data)

    def stamp(self, db, build):
        con = self.sqlite3.connect(db)
        con.execute("CREATE TABLE scryer_meta(key TEXT PRIMARY KEY, value TEXT)")
        if build:
            con.execute("INSERT INTO scryer_meta VALUES('index_build', ?)", (build,))
        con.commit()
        con.close()

    def test_newer_stamp_wins(self):
        p, local = self.paths, self.data / "api.db"
        self.assertEqual(p.index_path(self.cfg), self.shipped)          # neither: the shipped path
        self.stamp(local, "1.60.1.71200")
        self.assertEqual(p.index_path(self.cfg), local)                 # no shipped index
        self.stamp(self.shipped, "1.60.1.71139")
        self.assertEqual(p.index_path(self.cfg), local)                 # local newer
        local.unlink()
        self.stamp(local, "1.60.1.71139")
        self.assertEqual(p.index_path(self.cfg), self.shipped)          # as new: shipped
        local.unlink()
        self.stamp(local, None)
        self.assertEqual(p.index_path(self.cfg), self.shipped)          # unstamped local

    def test_sync_step4_skips(self):
        import contextlib
        import io
        from scryer.modules.extract import sync
        self.stamp(self.shipped, "1.60.1.71139")
        ctx = self.types.SimpleNamespace(
            config=self.cfg,
            registry=self.types.SimpleNamespace(modules={"api": self.types.SimpleNamespace(state="active")}))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sync.step_api(ctx, "1.60.1.71139", dry=False, ship=False)
            sync.step_api(ctx, "1.60.1.71300", dry=False, ship=False)
        text = buf.getvalue()
        self.assertIn("skipped: the shipped API index already covers 1.60.1.71139", text)
        self.assertIn("A local rebuild needs a Ketho/vscode-wow-api clone", text)
        self.assertFalse((self.data / "api.db").exists())
