"""kb module: store (record, dedup, supersede, retire, search, export),
the tool envelopes and the CLI, in a temp data_root with a fake client."""
from __future__ import annotations

import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scryer.core import cli
from scryer.core import config as config_mod
from scryer.core import context as context_mod
from scryer.core import doctor
from scryer.core import registry as registry_mod
from scryer.modules import kb as kb_mod
from scryer.modules.kb import store

CLIENT = "1.60.1.71139"


class Env:
    def __init__(self, client_version: str | None = CLIENT):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        lines = []
        if client_version:
            flavor = self.root / "install" / "_forever_"
            flavor.mkdir(parents=True)
            (flavor.parent / ".build.info").write_text(
                "Branch!STRING:0|Version!STRING:0|Product!STRING:0\n"
                f"us|{client_version}|wowf\n", encoding="utf-8")
            lines.append(f"client = '{str(flavor).replace(chr(92), '/')}'")
        else:
            lines.append(f"client = '{str(self.root / 'none').replace(chr(92), '/')}'")
        self.cfg_file = self.data / "scryer.toml"
        self.cfg_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.ctx = context_mod.load(self.cfg_file)

    def close(self):
        self.tmp.cleanup()


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def rec(self, claim, **kw):
        args = dict(source="api_lookup C_Timer.After", evidence="measured", build=CLIENT)
        args.update(kw)
        return store.record(self.root, claim, **args)

    def test_readers_never_create_the_file(self):
        self.assertIsNone(store.search(self.root, "x"))
        self.assertIsNone(store.stats(self.root))
        self.assertIsNone(store.get(self.root, 1))
        self.assertFalse(store.path(self.root).exists())

    def test_record_creates_schema_and_returns_the_fact(self):
        f, created, old = self.rec("C_Timer.After runs its callback once", topic="Timers")
        self.assertTrue(created)
        self.assertIsNone(old)
        self.assertEqual((f.id, f.topic, f.build, f.evidence), (1, "timers", CLIENT, "measured"))
        self.assertTrue(f.recorded.endswith("Z"))
        con = sqlite3.connect(store.path(self.root))
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], store.SCHEMA_VERSION)
        con.close()

    def test_same_claim_and_build_is_not_recorded_twice(self):
        a, _, _ = self.rec("Frames are never garbage collected.")
        b, created, _ = self.rec("  frames are NEVER   garbage collected ", source="other source")
        self.assertFalse(created)
        self.assertEqual(a.id, b.id)
        c, created, _ = self.rec("Frames are never garbage collected.", build="1.60.1.70959")
        self.assertTrue(created)
        self.assertNotEqual(c.id, a.id)

    def test_validation(self):
        bad = [
            dict(claim=""),
            dict(claim="x" * (store.MAX_CLAIM + 1)),
            dict(source="memory"),
            dict(source="from my memory of retail"),
            dict(source="I remember this"),
            dict(source="ab"),
            dict(evidence="unverified"),
            dict(build="71139"),
            dict(topic="Bad;topic"),
        ]
        for kw in bad:
            args = dict(claim="A claim", source="api_lookup X", evidence="measured", build=CLIENT)
            args.update(kw)
            with self.subTest(kw=kw), self.assertRaises(store.KbError):
                store.record(self.root, **args)

    def test_supersede(self):
        a, _, _ = self.rec("Old claim about frames")
        b, created, old = self.rec("New claim about frames", supersedes=a.id)
        self.assertTrue(created)
        self.assertEqual(old.superseded_by, b.id)
        self.assertFalse(store.get(self.root, a.id).current)
        facts, total = store.search(self.root, "frames")
        self.assertEqual([f.id for f in facts], [b.id])
        facts, _ = store.search(self.root, "frames", history=True)
        self.assertEqual({f.id for f in facts}, {a.id, b.id})
        with self.assertRaises(store.KbError):      # already superseded
            self.rec("Third claim", supersedes=a.id)
        with self.assertRaises(store.KbError):      # unknown id
            self.rec("Fourth claim", supersedes=99)
        self.assertEqual(store.stats(self.root)["current"], 1)  # failed records wrote nothing

    def test_retire(self):
        a, _, _ = self.rec("A wrong claim")
        with self.assertRaises(store.KbError):
            store.retire(self.root, a.id, "  ")
        f = store.retire(self.root, a.id, "wrong after an in-game test")
        self.assertEqual(f.retired, "wrong after an in-game test")
        self.assertEqual(store.search(self.root, "wrong")[0], [])
        with self.assertRaises(store.KbError):
            store.retire(self.root, a.id, "again")
        with self.assertRaises(store.KbError):
            store.retire(self.root, 42, "no such fact")

    def test_search_ranking_prefix_filters_and_operators(self):
        self.rec("CreateFrame frames are never garbage collected", topic="frames",
                 source="Blizzard_SharedXML/Pools.lua:12")
        self.rec("C_Timer.After callbacks run once", topic="timers")
        self.rec("UnitHealth can return a secret value in combat", topic="secret values",
                 evidence="source-read", source="secret_check UnitHealth")
        facts, total = store.search(self.root, "frame")         # prefix: frame -> frames
        self.assertEqual([f.topic for f in facts], ["frames"])
        facts, _ = store.search(self.root, "C_Timer")            # tokenizer splits on _
        self.assertEqual([f.topic for f in facts], ["timers"])
        facts, _ = store.search(self.root, "timer secret")      # no fact has both: any word
        self.assertEqual({f.topic for f in facts}, {"timers", "secret values"})
        facts, _ = store.search(self.root, "", topic="Secret  Values")
        self.assertEqual(len(facts), 1)
        facts, _ = store.search(self.root, 'run" OR "x* NEAR(')  # FTS syntax is quoted away
        self.assertEqual([f.topic for f in facts], ["timers"])
        facts, total = store.search(self.root, "", limit=2)
        self.assertEqual((len(facts), total), (2, 3))
        self.assertEqual(facts[0].topic, "secret values")       # newest first without a query
        self.assertEqual(store.search(self.root, "", build="1.60.1.70959")[1], 0)

    def test_export(self):
        a, _, _ = self.rec("Claim one", topic="frames")
        self.rec("Claim two")
        self.rec("Claim three", topic="frames", supersedes=a.id)
        md = store.export_markdown(self.root)
        self.assertIn("## frames", md)
        self.assertIn("## (no topic)", md)
        self.assertIn("**#3** Claim three", md)
        self.assertNotIn("Claim one", md)
        self.assertLess(md.index("## frames"), md.index("## (no topic)"))
        md = store.export_markdown(self.root, history=True)
        self.assertIn("## Superseded and retired", md)
        self.assertIn("superseded by 3", md)

    def test_schema_version_mismatch_is_refused(self):
        self.rec("Claim")
        con = sqlite3.connect(store.path(self.root))
        con.execute("PRAGMA user_version = 99")
        con.commit()
        con.close()
        with self.assertRaises(store.KbError):
            store.search(self.root, "claim")
        with self.assertRaises(store.KbError):
            self.rec("Another")


class Tools(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.ctx = self.env.ctx

    def tearDown(self):
        self.env.close()

    def test_module_registers_its_tools(self):
        st = self.ctx.registry.modules["kb"]
        self.assertEqual(st.state, "active")
        names = {t.name: t for t in registry_mod.collect_tools(self.ctx.registry, self.ctx)}
        self.assertTrue(names["kb_search"].read_only)
        self.assertFalse(names["kb_record"].read_only)

    def test_search_without_kb(self):
        out = kb_mod.search_envelope(self.ctx, "anything")
        self.assertEqual(out["data"], {"facts": [], "total": 0})
        self.assertIn(kb_mod.NO_KB, out["notes"])
        self.assertFalse(store.path(self.env.data).exists())

    def test_record_defaults_build_to_client_and_shows_related(self):
        out = kb_mod.record_envelope(self.ctx, "CreateFrame frames are never collected",
                                     "Pools.lua:12", "source-read", topic="frames")
        self.assertEqual(out["build"], CLIENT)
        self.assertEqual(out["verified"], "source-read")
        self.assertTrue(out["data"]["created"])
        self.assertNotIn("related", out["data"])
        out = kb_mod.record_envelope(self.ctx, "Hidden frames still receive events",
                                     "in-game test /run", "measured", topic="frames")
        self.assertEqual([r["id"] for r in out["data"]["related"]], [1])
        self.assertIn("supersedes=", out["next_step"])
        out = kb_mod.record_envelope(self.ctx, "Hidden frames still receive events",
                                     "in-game test /run", "measured")
        self.assertFalse(out["data"]["created"])

    def test_record_errors_are_envelopes(self):
        out = kb_mod.record_envelope(self.ctx, "claim", "memory", "measured")
        self.assertEqual(out["verified"], "unverified")
        self.assertIn("memory", out["data"]["error"])

    def test_search_envelope_flags_older_builds_and_caps(self):
        kb_mod.record_envelope(self.ctx, "Old fact about auras", "api_lookup C_UnitAuras",
                               "measured", build="1.60.1.70959")
        kb_mod.record_envelope(self.ctx, "New fact about auras", "api_lookup C_UnitAuras",
                               "source-read")
        out = kb_mod.search_envelope(self.ctx, "auras")
        self.assertEqual(out["data"]["total"], 2)
        self.assertIsNone(out["build"])                        # two builds
        self.assertEqual(out["verified"], "source-read")       # the weakest evidence
        self.assertTrue(any("older than the client" in n for n in out["notes"]))
        for i in range(kb_mod.SEARCH_ROWS + 5):
            kb_mod.record_envelope(self.ctx, f"Filler fact {i}", "api_lookup X", "measured")
        out = kb_mod.search_envelope(self.ctx, "")
        self.assertTrue(out["truncated"])
        self.assertEqual(len(out["data"]["facts"]), kb_mod.SEARCH_ROWS)
        self.assertIn("topics", out["data"])
        out = kb_mod.search_envelope(self.ctx, "", full=True)
        self.assertNotIn("truncated", out)

    def test_record_without_client_needs_build(self):
        env = Env(client_version=None)
        try:
            out = kb_mod.record_envelope(env.ctx, "claim", "api_lookup X", "measured")
            self.assertIn("build=", out["data"]["error"])
            out = kb_mod.record_envelope(env.ctx, "claim", "api_lookup X", "measured", build=CLIENT)
            self.assertTrue(out["data"]["created"])
        finally:
            env.close()

    def test_doctor_check(self):
        r = doctor.Report()
        doctor.check_kb(r, self.ctx, None)
        self.assertEqual(r.checks[-1].status, "ok")
        self.assertIn("no facts yet", r.checks[-1].detail)
        kb_mod.record_envelope(self.ctx, "Old fact", "api_lookup X", "measured", build="1.60.1.70959")
        from scryer.core import winpaths
        client = winpaths.client_build(self.ctx.config.client)
        r = doctor.Report()
        doctor.check_kb(r, self.ctx, client)
        self.assertIn("1 current fact(s)", r.checks[-1].detail)
        self.assertEqual(r.checks[-1].data["older"], 1)

    def test_cli(self):
        def run(*argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["--config", str(self.env.cfg_file), "kb", *argv])
            return code, buf.getvalue()

        self.assertEqual(run("record", "A CLI fact", "--source", "api_lookup X",
                             "--evidence", "measured", "--topic", "cli")[0], 0)
        self.assertEqual(run("record", "x", "--source", "memory", "--evidence", "measured")[0], 1)
        code, out = run("show", "1")
        self.assertIn("#1 [cli] A CLI fact", out)
        self.assertEqual(run("retire", "1", "--reason", "test")[0], 0)
        md = self.env.root / "out" / "kb.md"
        self.assertEqual(run("export", "--history", "-o", str(md))[0], 0)
        self.assertIn("retired: test", md.read_text(encoding="utf-8"))
        self.assertEqual(run("show", "7")[0], 1)


if __name__ == "__main__":
    unittest.main()
