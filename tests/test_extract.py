"""extract module: pipeline loading, build pairs, caches, attribution and the
hotfix-wave window, the pipeline runner and the scryer sync plan, with the real
pipeline scripts over a temp data_root of small CSV builds.

The diff results on real extractions are checked against the datamine's
original scripts by tests/eval/check_extract.py."""
from __future__ import annotations

import contextlib
import dataclasses
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timezone
from unittest import mock
from pathlib import Path

from scryer.core import config as config_mod
from scryer.core import datamine as dm_mod
from scryer.core import registry as registry_mod
from scryer.modules import extract as ex
from scryer.modules.data import builds as builds_mod
from scryer.modules.extract import diff as diff_mod
from scryer.modules.extract import pipeline, sync
from tests.test_data import PipelineFixture, write


def csvfile(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(",".join(map(str, r)) + "\n" for r in rows), encoding="utf-8")


def local(text: str) -> datetime:
    """A naive local time, as WTL writes firstDetected."""
    return datetime.fromisoformat(text).astimezone()


def set_mtime(p: Path, when: datetime) -> None:
    t = when.timestamp()
    os.utime(p, (t, t))


class Fixture(PipelineFixture):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        builds_json = write(self.root / "builds.json", json.dumps({
            "70500": {"version": "1.60.1.70500", "buildId": 70500},
            "70600": {"version": "1.60.1.70600", "buildId": 70600},
            "70700": {"version": "1.60.1.70700", "buildId": 70700},
            "wow_classic_beta:70100": {"version": "1.60.1.70100", "buildId": 70100,
                                       "product": "wow_classic_beta"},
        }))
        self.data_root = self.root / "data"
        out = self.out = self.data_root / "out"
        hdr = ["ID", "Name"]
        csvfile(out / "1.60.1.70500" / "db2" / "Spell.csv", [hdr, [1, "a"], [2, "b"]])
        csvfile(out / "1.60.1.70500" / "db2" / "Same.csv", [hdr, [1, "x"]])
        csvfile(out / "1.60.1.70700" / "db2" / "Spell.csv", [hdr, [1, "A"], [3, "c"]])
        csvfile(out / "1.60.1.70700" / "db2" / "Same.csv", [hdr, [1, "x"]])
        snap = out / "1.60.1.70700" / "db2_hotfixed.snapshot-20260101"
        csvfile(snap / "Spell.csv", [hdr, [1, "A"], [3, "c"]])
        csvfile(snap / "Same.csv", [hdr, [1, "x"]])
        hot = out / "1.60.1.70700" / "db2_hotfixed"
        csvfile(hot / "Spell.csv", [hdr, [1, "A2"], [3, "c"], [4, "d"]])
        csvfile(hot / "Same.csv", [hdr, [1, "x"]])
        write(out / "1.60.1.70700" / "manifest.json", json.dumps(
            {"tables": {"Spell": {"hotfix_delta": True}, "Same": {"hotfix_delta": False}}}))
        # Two records first seen inside the wave window, one after the overlay
        # was extracted (must be left out), local time as WTL writes it.
        csvfile(out / "1.60.1.70700" / "hotfixes.csv",
                [["pushID", "tableName", "recordID", "build", "status", "firstDetected"],
                 [112001, "Spell", 1, "1.60.1.70700", 1, "2026-01-02 10:00:00"],
                 [(1 << 24) + 4, "Spell", 4, "1.60.1.70700", 1, "2026-01-02 10:00:00"],
                 [112999, "Spell", 3, "1.60.1.70700", 1, "2026-02-01 10:00:00"]])
        set_mtime(snap, local("2026-01-01 12:00:00"))
        set_mtime(hot, local("2026-01-03 12:00:00"))
        (out / "wow_classic_beta-1.60.1.70100" / "db2").mkdir(parents=True)
        cfg_file = write(self.data_root / "scryer.toml",
                         f"client = '{self.root / 'no-client'}'\nwtl_url = 'http://127.0.0.1:9'\n"
                         f"python = '{sys.executable}'\n")
        self.cfg = config_mod.load(cfg_file, env={})
        self.use(self.cfg, builds_json)
        self.src = builds_mod.source(self.cfg)


class LoadTest(Fixture):
    def test_load_configures_and_reloads(self):
        ns = dm_mod.load(self.cfg)
        self.assertEqual(Path(ns.diff_builds.__file__).parent, dm_mod.PIPELINE_DIR.resolve())
        self.assertEqual(Path(ns.config.OUT_DIR), self.out)
        self.assertEqual(Path(ns.config.WOWDBDEFS_DIR), self.data_root / "vendor" / "WoWDBDefs")
        self.assertIs(dm_mod.load(self.cfg), ns)
        other = config_mod.from_dict({"data_root": str(self.root / "other"),
                                      "client": str(self.root / "no-client")}, env={})
        self.assertIs(dm_mod.load(other), ns)              # same modules, re-pointed
        self.assertEqual(Path(ns.config.OUT_DIR), self.root / "other" / "out")
        dm_mod.load(self.cfg)
        self.assertEqual(Path(ns.config.OUT_DIR), self.out)

    def test_foreign_bare_name_is_refused(self):
        saved = {n: sys.modules.pop(n) for n in dm_mod.NAMES if n in sys.modules}
        state = dict(dm_mod._state)
        dm_mod._state.update(mtimes=None, ns=None, cfg=None)
        fake = types.ModuleType("config")
        fake.__file__ = str(self.root / "elsewhere" / "config.py")
        sys.modules["config"] = fake
        try:
            with self.assertRaises(dm_mod.ScriptsError):
                dm_mod.load(self.cfg)
        finally:
            sys.modules.pop("config", None)
            sys.modules.update(saved)
            dm_mod._state.update(state)

    def test_child_reads_the_same_config(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import config; "
                "print(config.OUT_DIR); print(config.FINDINGS_DOC)")
        res = subprocess.run([sys.executable, "-c", code, str(dm_mod.PIPELINE_DIR)],
                             env=pipeline.child_env(self.cfg), capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.split(), [str(self.out), "None"])

    def test_child_ignores_an_inherited_data_root(self):
        # SCRYER_DATA_ROOT wins over the file, so an inherited one that differs
        # from this cfg must not reach the script.
        code = "import sys; sys.path.insert(0, sys.argv[1]); import config; print(config.OUT_DIR)"
        elsewhere = str(self.root / "elsewhere")
        with mock.patch.dict(os.environ, {"SCRYER_DATA_ROOT": elsewhere, "SCRYER_CLIENT": elsewhere}):
            env = pipeline.child_env(self.cfg)
        self.assertEqual(env["SCRYER_DATA_ROOT"], str(self.cfg.data_root))
        self.assertEqual(env["SCRYER_CLIENT"], str(self.cfg.client))
        res = subprocess.run([sys.executable, "-c", code, str(dm_mod.PIPELINE_DIR)],
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.split(), [str(self.out)])


class PairTest(Fixture):
    def test_defaults_and_errors(self):
        frm, to = diff_mod.pick_pair(self.src)
        self.assertEqual((frm.version, to.version), ("1.60.1.70500", "1.60.1.70700"))
        self.assertEqual(diff_mod.between_not_retained(self.src, frm.version, to.version), ["1.60.1.70600"])
        for args, word in ((("", "1.60.1.70600"), "NOT RETAINED"), (("1.60.1.70700", "1.60.1.70500"), "older"),
                           (("wow_classic_beta-1.60.1.70100", ""), "beta"), (("", "1.60.1.79999"), "no extracted")):
            with self.assertRaises(diff_mod.DiffError) as cm:
                diff_mod.pick_pair(self.src, *args)
            self.assertIn(word, str(cm.exception))

    def test_summary_cache_and_detail(self):
        out = ex.patch_diff_tool(self.cfg)
        d = out["data"]
        self.assertEqual(out["build"], "1.60.1.70500..1.60.1.70700")
        self.assertEqual(d["cache"], "computed")
        self.assertEqual(d["totals"]["tables_changed"], 1)
        self.assertEqual(d["totals"]["tables_unchanged"], 1)
        self.assertEqual(d["changed_tables"][0][:4], ["Spell", 1, 1, 1])
        t = ex.patch_diff_tool(self.cfg, section="tables")["data"]
        self.assertEqual(t["changed_tables_columns"], list(ex.TABLE_COLUMNS))
        row = dict(zip(t["changed_tables_columns"], t["changed_tables"][0]))
        self.assertEqual([row[c] for c in ("table", "added", "removed", "changed", "schema")],
                         ["Spell", 1, 1, 1, ""])
        self.assertEqual(d["not_retained_between"], ["1.60.1.70600"])
        self.assertEqual(d["contents"]["status"], "NOT MEASURED")
        self.assertEqual(d["spells"]["status"], "NOT MEASURED")
        self.assertEqual(d["files"]["status"], "NOT MEASURED")
        self.assertTrue(any("NOT RETAINED" in n for n in out["notes"]))
        self.assertEqual(ex.patch_diff_tool(self.cfg)["data"]["cache"], "hit")
        # a re-extraction (new manifest) invalidates the cache
        write(self.out / "1.60.1.70700" / "manifest.json", json.dumps({"tables": {}}))
        self.assertEqual(ex.patch_diff_tool(self.cfg)["data"]["cache"], "computed")
        det = ex.patch_diff_tool(self.cfg, table="Spell")["data"]
        self.assertEqual([r["id"] for r in det["added_rows"]], ["3"])
        self.assertEqual(det["changed_rows"], [{"id": "1", "deltas": [["Name", "a", "A"]]}])
        self.assertEqual(ex.patch_diff_tool(self.cfg, table="Same")["data"]["status"], "unchanged")
        self.assertEqual(ex.patch_diff_tool(self.cfg, table="Nope")["data"]["status"], "absent")
        k = ex.patch_diff_tool(self.cfg, kind="item")["data"]["tables"]
        self.assertEqual({t["status"] for t in k.values()}, {"unchanged"})
        self.assertIn("error", ex.patch_diff_tool(self.cfg, section="bogus")["data"])

    def test_table_row_schema_details_only_when_present(self):
        t = {"table": "X", "only_in": None, "key_column": "ID", "rows_old": 2, "rows_new": 3, "added": 1,
             "removed": 0, "changed": 0, "schema_changed": True, "schema_reasons": ["layout hash"],
             "data_identical": False, "fields_comparable": False, "rows_comparable": True,
             "columns_added": ["Foo"], "columns_removed": []}
        row = dict(zip(ex.TABLE_COLUMNS, ex._table_row(t)))
        self.assertEqual(row["schema"], {"reasons": ["layout hash"], "columns_added": ["Foo"]})
        self.assertEqual(row["flags"], "schema: field diffs suppressed")

    def test_contents_read_only(self):
        ns = dm_mod.load(self.cfg)
        path = self.out / "1.60.1.70700" / "content_diff_1.60.1.70500.json"
        path.write_text("{broken", encoding="utf-8")
        self.assertEqual(diff_mod.contents(ns, "1.60.1.70500", "1.60.1.70700")["status"], "NOT MEASURED")
        path.write_text(json.dumps({"modified": [{"fdid": 1, "type": "lua", "filename": "a.lua"}],
                                    "added": [], "removed": [], "text_diffs": {"1": {"diff": "+x"}}}),
                        encoding="utf-8")
        c = ex.patch_diff_tool(self.cfg, section="contents")["data"]
        self.assertEqual((c["status"], c["modified"]), ("cached", 1))
        self.assertEqual(c["text_diffs"], {"a.lua": "+x"})


class HotfixTest(Fixture):
    def test_index_from_csv(self):
        b = diff_mod._find_hot(self.src, "")
        index, n = diff_mod.hotfix_index(b)
        self.assertEqual(n, 3)
        self.assertEqual(index[("spell", 1)], [(112001, 1, diff_mod.utc_detected("2026-01-02 10:00:00"))])
        want = local("2026-01-02 10:00:00").astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(diff_mod.utc_detected("2026-01-02 10:00:00"), want)
        self.assertEqual(diff_mod.utc_detected("not a date"), "not a date")

    def test_overlay(self):
        out = ex.hotfix_diff_tool(self.cfg)
        d = out["data"]
        self.assertEqual((d["build"], d["mode"]), ("1.60.1.70700", "overlay"))
        self.assertIn("hotfixes.csv", d["attribution_source"])
        self.assertEqual(d["tables"][0][:4], ["Spell", 1, 0, 1])
        self.assertEqual(d["totals"]["distinct_real_pushes"], 1)
        self.assertEqual(d["totals"]["records_with_only_a_synthetic_push"], 1)
        rows = ex.hotfix_diff_tool(self.cfg, table="Spell")["data"]
        self.assertEqual(rows["added_rows"][0]["push"], "*bulk*")
        self.assertEqual(rows["changed_rows"][0]["push"], "112001 (valid)")
        prev = ex.hotfix_diff_tool(self.cfg, build="1.60.1.70500")["data"]
        self.assertIn("db2_hotfixed", prev["error"])

    def test_wave_window(self):
        w = ex.hotfix_diff_tool(self.cfg, since="20260101")
        self.assertEqual(w["data"]["mode"], "wave")
        wave = w["data"]["wave"]
        # (snapshot mtime, overlay mtime]: the Feb record is outside it.
        self.assertEqual([p["push"] for p in wave["pushes"]], [112001])
        self.assertEqual(wave["records"], 2)
        self.assertEqual(wave["synthetic_total"], 1)
        self.assertEqual(wave["unexplained"], [])
        bad = ex.hotfix_diff_tool(self.cfg, since="20250101")["data"]
        self.assertIn("20260101", bad["error"])

    def test_names_and_since_stay_inside_the_build(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "Spell.csv").write_text("ID,Secret\n1,leak\n", encoding="utf-8")
        for since in (str(outside), "../../outside", "..", "db2"):
            err = ex.hotfix_diff_tool(self.cfg, since=since)["data"]
            self.assertIn("error", err, since)
        for table in ("../../outside/Spell", str(outside / "Spell"), "Spell;x"):
            d = ex.hotfix_diff_tool(self.cfg, table=table)["data"]
            self.assertEqual(d["status"], "invalid name", table)
            d = ex.patch_diff_tool(self.cfg, table=table)["data"]
            self.assertEqual(d["status"], "invalid name", table)
        b = diff_mod._find_hot(self.src, "")
        self.assertTrue(diff_mod.snapshot_dir(b, "20260101").name.endswith("20260101"))

    def test_wave_attribution_bounds(self):
        ns = dm_mod.load(self.cfg)
        b = diff_mod._find_hot(self.src, "")
        index, n = diff_mod.hotfix_index(b)
        snap = diff_mod.snapshot_dir(b, "20260101")
        until = datetime(2026, 3, 1, tzinfo=timezone.utc)
        w = diff_mod.wave_attribution(ns, snap, until, {}, index, n)
        self.assertEqual([p["push"] for p in w["pushes"]], [112001, 112999])
        self.assertIsNone(diff_mod.wave_attribution(ns, snap, until, {}, {}, 0))
        self.assertEqual(diff_mod.client_tables_moved(snap, b), 0)


class PipelineTest(Fixture):
    def test_wtl_check_and_command(self):
        (Path(self.cfg.data_root) / "vendor" / "wow.tools.local" / "wwwroot").mkdir(parents=True)
        with self.assertRaises(pipeline.PipelineError) as cm:
            pipeline.check_wtl(self.cfg, "loaded", "1.60.1.70700")
        self.assertIn("run-wtl.ps1", str(cm.exception))
        step = pipeline.STEPS["build_db"]
        cmd = pipeline.command(self.cfg, step, "1.60.1.70700", ["--vacuum"])
        self.assertEqual(cmd[1:], [str(dm_mod.PIPELINE_DIR / "build_db.py"), "--build", "1.60.1.70700",
                                   "--vacuum"])
        with self.assertRaises(pipeline.PipelineError):
            pipeline.command(self.cfg, pipeline.STEPS["content-diff"], None, [])
        env = pipeline.child_env(self.cfg)
        self.assertEqual(env["SCRYER_CONFIG"], str(self.cfg.path))

    def test_run_step(self):
        seen = []

        def fake_run(cmd, cwd=None, env=None):
            seen.append((cmd, cwd, env.get("SCRYER_CONFIG")))
            return subprocess.CompletedProcess(cmd, 0)

        real = pipeline.subprocess.run
        pipeline.subprocess.run = fake_run
        try:
            rc = pipeline.run_step(self.cfg, "build_db", "1.60.1.70700", log=lambda m: None)
        finally:
            pipeline.subprocess.run = real
        self.assertEqual(rc, 0)
        cmd, cwd, cfg_env = seen[0]
        self.assertEqual(cmd[1:], [str(dm_mod.PIPELINE_DIR / "build_db.py"), "--build", "1.60.1.70700"])
        self.assertEqual(Path(cwd), dm_mod.REPO)
        self.assertEqual(cfg_env, str(self.cfg.path))
        self.assertEqual(pipeline.run_step(self.cfg, "extract_db2", "1.60.1.70700", dry=True,
                                           log=lambda m: None), 0)


class SyncTest(Fixture):
    def test_helpers(self):
        dm = self.src.dm
        self.assertEqual(sync.live_versions(dm, sync.load_builds(dm)),
                         ["1.60.1.70500", "1.60.1.70600", "1.60.1.70700"])
        self.assertEqual(sync.previous_retained(dm, "1.60.1.70800"), "1.60.1.70700")
        self.assertEqual(sync.previous_retained(dm, "1.60.1.70700"), "1.60.1.70500")
        b = diff_mod._find_hot(self.src, "")
        stamp = time.strftime("%Y%m%d")
        snap = b.path / f"db2_hotfixed.snapshot-{stamp}"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sync.step_snapshot(b, dry=True, resume=False), stamp)
            self.assertFalse(snap.exists())
            sync.step_snapshot(b, dry=False, resume=False)
            self.assertTrue((snap / "Spell.csv").is_file())
            with self.assertRaises(sync.Stop):
                sync.step_snapshot(b, dry=False, resume=False)
            self.assertEqual(sync.step_snapshot(b, dry=False, resume=True), stamp)

    def test_snapshot_interrupted_copy_is_redone_on_resume(self):
        b = diff_mod._find_hot(self.src, "")
        stamp = time.strftime("%Y%m%d")
        snap = b.path / f"db2_hotfixed.snapshot-{stamp}"
        src = b.path / "db2_hotfixed"

        def sizes(d):
            return {p.name: p.stat().st_size for p in d.glob("*.csv")}

        def interrupted(s, d):                          # Ctrl+C after the first file
            Path(d).mkdir()
            first = sorted(Path(s).glob("*.csv"))[0]
            (Path(d) / first.name).write_bytes(first.read_bytes())
            raise KeyboardInterrupt

        real = sync.shutil.copytree
        sync.shutil.copytree = interrupted
        try:
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
                sync.step_snapshot(b, dry=False, resume=False)
        finally:
            sync.shutil.copytree = real
        listed = next(x for x in dm_mod.forever_builds(self.src.dm) if x.path == b.path).snapshots
        self.assertEqual(listed, ["db2_hotfixed.snapshot-20260101"])    # a partial copy is never a snapshot
        with contextlib.redirect_stdout(io.StringIO()):                  # scryer sync --build B --hotfixes
            self.assertEqual(sync.step_snapshot(b, dry=False, resume=True), stamp)
        self.assertEqual(sizes(snap), sizes(src))
        self.assertEqual(len(sizes(snap)), 2)
        self.assertEqual([p.name for p in b.path.iterdir() if p.name.endswith(".partial")], [])
        self.assertEqual(snap.stat().st_mtime, src.stat().st_mtime)   # the wave cutoff survives the rename

    def test_snapshot_failed_or_short_copy_leaves_no_snapshot(self):
        b = diff_mod._find_hot(self.src, "")
        snap = b.path / f"db2_hotfixed.snapshot-{time.strftime('%Y%m%d')}"
        real = sync.shutil.copytree

        def fails(src, dst):
            real(src, dst)
            raise OSError(28, "No space left on device")

        def short(src, dst):
            real(src, dst)
            (Path(dst) / "Spell.csv").write_text("ID\n", encoding="utf-8")

        for fake in (fails, short):
            sync.shutil.copytree = fake
            try:
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(sync.Stop):
                    sync.step_snapshot(b, dry=False, resume=True)
            finally:
                sync.shutil.copytree = real
            self.assertFalse(snap.exists(), fake.__name__)
            self.assertFalse((b.path / f".{snap.name}.partial").exists(), fake.__name__)
        self.assertEqual(len(list((b.path / "db2_hotfixed").glob("*.csv"))), 2)

    def test_dry_run_changes_nothing(self):
        ran = []

        def fake_run(cmd, cwd=None, env=None):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        def tree():
            return sorted(str(p) for p in self.data_root.rglob("*") if "__pycache__" not in p.parts)

        before = tree()
        builds_before = (dm_mod.REPO / "builds.json").read_bytes()
        ctx = types.SimpleNamespace(config=self.cfg, registry=registry_mod.discover(self.cfg.modules))
        args = types.SimpleNamespace(dry_run=True, hotfixes=False, build=None, ship_api=False)
        buf = io.StringIO()
        real = pipeline.subprocess.run
        pipeline.subprocess.run = fake_run
        try:
            with contextlib.redirect_stdout(buf):
                rc = sync.main(args, ctx)
        finally:
            pipeline.subprocess.run = real
        text = buf.getvalue()
        self.assertEqual(rc, 0, text)
        for want in ("STEP 1", "[dry-run] would run", "extract_db2.py",
                     "skipped: no findings record configured", "WTL is not installed", "PLAN SHOWN"):
            self.assertIn(want, text)
        # The one real run in a dry run is fetch_builds --dry-run (stubbed here).
        self.assertTrue(all(c[1].endswith("fetch_builds.py") and "--dry-run" in c for c in ran), ran)
        self.assertEqual(tree(), before)
        self.assertEqual((dm_mod.REPO / "builds.json").read_bytes(), builds_before)

    def test_findings_step_runs_only_when_configured(self):
        calls = []
        real = sync.run
        sync.run = lambda cfg, name, build, **kw: calls.append((name, build))
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                sync.step_findings(self.cfg, "1.60.1.70700", dry=False)
            self.assertEqual(calls, [])
            self.assertIn("skipped: no findings record configured", buf.getvalue())
            cfg = dataclasses.replace(self.cfg, findings=self.root / "state-log.md")
            with contextlib.redirect_stdout(io.StringIO()):
                sync.step_findings(cfg, "1.60.1.70700", dry=True)
            self.assertEqual(calls, [("check_findings", "1.60.1.70700")])
        finally:
            sync.run = real

    def test_fetch_builds_writes_the_data_folder_copy_and_ship_merges(self):
        dm = self.src.dm
        spec = importlib.util.spec_from_file_location("fetch_builds_under_test",
                                                      dm_mod.PIPELINE_DIR / "fetch_builds.py")
        fb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fb)
        body = write(self.root / "versions.txt",
                     "Region!STRING:0|BuildConfig!HEX:16|CDNConfig!HEX:16|BuildId!DEC:4|VersionsName!String:0\n"
                     "## seqn = 1\nus|aa|bb|70800|1.60.1.70800\nus|cc|dd|70700|1.60.1.70700\n")
        shipped = Path(dm.SHIPPED_BUILDS_JSON)
        shipped_before = shipped.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fb.main(["--from-file", str(body)]), 0)
            self.assertEqual(shipped.read_bytes(), shipped_before)      # the clone is not touched
            self.assertEqual(list(json.loads(Path(dm.BUILDS_JSON).read_text(encoding="utf-8"))), ["70800"])
            self.assertTrue({"70500", "70700", "70800"} <= set(dm.load_builds()))
            self.assertEqual(fb.main(["--ship", "--dry-run"]), 0)
            self.assertEqual(shipped.read_bytes(), shipped_before)
            self.assertEqual(fb.main(["--ship"]), 0)
        self.assertIn("70800", json.loads(shipped.read_text(encoding="utf-8")))
        self.assertIn("70500", json.loads(shipped.read_text(encoding="utf-8")))

    def test_start_hint_says_when_wtl_is_not_installed(self):
        self.assertIn("WTL is not installed", pipeline.start_hint(self.cfg))
        (Path(self.cfg.data_root) / "vendor" / "wow.tools.local" / "wwwroot").mkdir(parents=True)
        hint = pipeline.start_hint(self.cfg)
        self.assertIn("Start WTL", hint)
        self.assertIn("run-wtl.ps1", hint)


class WaitForWtlTest(unittest.TestCase):
    """sync.wait_for_wtl with WTL answering after some probes and various stdins."""

    def wait(self, states, stdin, clock=None):
        probes = iter(states)
        ticks = iter(clock or range(0, 10_000, 5))
        out = io.StringIO()
        with mock.patch.object(sync.pipeline, "wtl_state", lambda cfg: next(probes)), \
                mock.patch.object(sync.pipeline, "start_hint", lambda cfg: "Start WTL."), \
                mock.patch.object(sync.time, "sleep", lambda s: None), \
                mock.patch.object(sync.time, "monotonic", lambda: next(ticks)), \
                mock.patch.object(sys, "stdin", stdin), \
                contextlib.redirect_stdout(out):
            sync.wait_for_wtl(None, "1.60.1.71542", dry=False)
        return out.getvalue()

    @staticmethod
    def stdin(tty: bool, text: str = ""):
        s = io.StringIO(text)
        s.isatty = lambda: tty
        return s

    DOWN, UP = (None, "not reachable"), ("1.60.1.71542", "ok")

    def test_no_terminal_waits_without_prompting(self):
        out = self.wait([self.DOWN, self.DOWN, self.UP], self.stdin(False))
        self.assertIn("no keyboard: waiting up to", out)
        self.assertIn("WTL is up, serving 1.60.1.71542", out)
        self.assertNotIn("Press Enter", out)

    def test_terminal_at_eof_waits(self):
        # Windows: stdin redirected from NUL passes isatty() and reads EOF.
        out = self.wait([self.DOWN, self.UP], self.stdin(True, ""))
        self.assertIn("no keyboard: waiting up to", out)
        self.assertIn("WTL is up", out)

    def test_enter_then_wtl_comes_up(self):
        out = self.wait([self.DOWN, self.DOWN, self.UP], self.stdin(True, "\n"))
        self.assertIn("Press Enter", out)
        self.assertNotIn("no keyboard", out)
        self.assertIn("WTL is up", out)

    def test_wait_starts_after_enter(self):
        # A slow Enter (clock 0 -> 1000) does not use up the wait.
        out = self.wait([self.DOWN, self.DOWN, self.UP], self.stdin(True, "\n"), clock=[1000, 1005])
        self.assertIn("WTL is up", out)

    def test_never_up_stops(self):
        with self.assertRaisesRegex(sync.Stop, "never became reachable"):
            self.wait([self.DOWN] * 3, self.stdin(False), clock=[0, sync.WTL_WAIT + 1])

    def test_up_on_first_probe_never_prompts(self):
        out = self.wait([self.UP], self.stdin(True, "\n"))
        self.assertNotIn("Press Enter", out)

    def test_other_build_stops(self):
        with self.assertRaisesRegex(sync.Stop, "serving 1.60.1.71139"):
            self.wait([("1.60.1.71139", "ok")], self.stdin(False))


if __name__ == "__main__":
    unittest.main()
