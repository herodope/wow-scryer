"""extract_db2.py against a mocked WTL: how each pair of HTTP answers resolves,
and what a re-extraction leaves in db2/ and db2_hotfixed/ (build_db.py loads
every CSV it finds there)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scryer.core import config as config_mod
from scryer.core import datamine as dm_mod
from scryer.modules.extract import pipeline
from tests.test_data import write

CSV = b"ID,Name\n1,fresh\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = config_mod.load(write(self.root / "data" / "scryer.toml",
                                    f"python = '{sys.executable}'\n"), env={})
        dm_mod.load(cfg)        # puts the pipeline's `config` in sys.modules
        spec = importlib.util.spec_from_file_location("extract_db2_under_test",
                                                      dm_mod.PIPELINE_DIR / "extract_db2.py")
        self.x = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.x)
        self.plain = self.root / "db2"
        self.hot = self.root / "db2_hotfixed"
        self.plain.mkdir()
        self.hot.mkdir()


class ExtractTable(Base):
    def answer(self, plain, hotfixed):
        """WTL answers `plain` / `hotfixed` (an HTTP status) for every export."""
        def get(path, params=None, timeout=None):
            st = hotfixed if params["useHotfixes"] == "true" else plain
            return st, (CSV if st == 200 else b"")
        self.x.get = get

    def stale(self):
        for d in (self.plain, self.hot):
            (d / "T.csv").write_bytes(b"ID,Name\n1,stale\n")

    def run_table(self, plain, hotfixed):
        self.answer(plain, hotfixed)
        return self.x.extract_table("T", "1.60.1.71139", self.plain, self.hot, {})

    def test_measured_pairs_resolve_as_before(self):
        # the only pairs in the retained 1.60.1 manifests
        for pair, want in (((200, 200), "ok"), ((204, 204), "empty"), ((204, 200), "hotfix_only")):
            rec = self.run_table(*pair)
            self.assertEqual((rec["resolution"], rec["error"]), (want, None), pair)

    def test_failed_hotfixed_export_is_an_error(self):
        for pair in ((200, 503), (200, 400), (204, 503), (200, 404), (404, 200), (404, 204), (503, 200)):
            rec = self.run_table(*pair)
            self.assertEqual(rec["resolution"], "error", pair)
            self.assertIn(str(pair[1]), rec["error"])

    def test_error_counts_in_the_exit_totals(self):
        recs = {"T": self.run_table(200, 503)}
        m = self.x.write_manifest(self.root / "manifest.json", "1.60.1.71139", recs, 0.0, "1.60.1.71139")
        self.assertEqual(m["totals"]["error"], 1)
        self.assertEqual(m["totals"]["ok"], 0)

    def test_204_removes_the_earlier_csv(self):
        self.stale()
        rec = self.run_table(204, 204)
        self.assertEqual(rec["resolution"], "empty")
        self.assertFalse((self.plain / "T.csv").exists())
        self.assertFalse((self.hot / "T.csv").exists())

    def test_404_removes_the_earlier_csv(self):
        self.stale()
        self.assertEqual(self.run_table(404, 404)["resolution"], "not_in_build")
        self.assertFalse((self.plain / "T.csv").exists())
        self.assertFalse((self.hot / "T.csv").exists())

    def test_hotfix_removed_from_a_hotfix_only_table(self):
        self.stale()
        self.run_table(204, 200)
        self.assertTrue((self.hot / "T.csv").exists())
        self.run_table(204, 204)
        self.assertFalse((self.hot / "T.csv").exists())

    def test_failure_keeps_the_earlier_csv(self):
        self.stale()
        rec = self.run_table(200, 503)
        self.assertEqual(rec["resolution"], "error")
        self.assertEqual((self.plain / "T.csv").read_bytes(), CSV)
        self.assertIn(b"stale", (self.hot / "T.csv").read_bytes())


BUILD = "1.60.1.71139"


class Main(Base):
    """extract_db2.main end to end: a run with a transient failure, then a retry."""

    def setUp(self):
        super().setUp()
        self.exports = []
        self.down = set()          # (table, "true"/"false") answering 503

    def wtl(self, path, params=None, timeout=None):
        if path == "/casc/buildname":
            return 200, BUILD.encode()
        if path == "/listfile/db2s":
            return 200, json.dumps(["A", "B"]).encode()
        if path == "/dbc/info":
            return 200, json.dumps({"data": []}).encode()
        if path == "/dbc/hotfixes/list":
            return 200, json.dumps({"recordsTotal": 0}).encode()
        key = (params["name"], params["useHotfixes"])
        self.exports.append(key)
        return (503, b"") if key in self.down else (200, CSV)

    def main(self, *args):
        self.x.get = self.wtl
        self.exports.clear()
        with contextlib.redirect_stderr(io.StringIO()):
            return self.x.main(["--build", BUILD, "--workers", "1", *args])

    def manifest(self):
        return json.loads((self.x.config.build_out_dir(BUILD) / "manifest.json").read_text(encoding="utf-8"))

    def test_retry_re_extracts_only_the_failed_table(self):
        self.down = {("B", "true")}
        self.assertEqual(self.main(), 1)
        self.assertEqual(self.manifest()["tables"]["B"]["resolution"], "error")
        self.down = set()
        self.assertEqual(self.main(), 0)
        self.assertEqual(sorted(self.exports), [("B", "false"), ("B", "true")])
        self.assertEqual(self.manifest()["totals"]["error"], 0)
        self.assertEqual(self.manifest()["tables"]["B"]["resolution"], "ok")

    def test_error_outside_the_selection_still_fails_the_run(self):
        self.down = {("B", "true")}
        self.assertEqual(self.main(), 1)
        self.down = set()
        self.assertEqual(self.main("--tables", "A"), 1)     # B still failed, not retried here
        self.assertEqual(self.exports, [])


class HotfixRecords(Base):
    """save_hotfix_records replaces hotfixes.csv only with a complete list."""
    ROWS = [[112001, "Spell", 1, BUILD, "Valid", "2026-12-01 10:00:00"],
            [112002, "Spell", 2, BUILD, "Valid", "2026-12-01 10:00:00"]]

    def setUp(self):
        super().setUp()
        self.path = self.root / "hotfixes.csv"
        self.path.write_text("pushID\ngood\n", encoding="utf-8")

    def save(self, total, second):
        """WTL reports `total` records, then answers the full request with `second`
        (an HTTP status, or a list of rows with 200)."""
        def get(path, params=None, timeout=None):
            if params["length"] == 1:
                return 200, json.dumps({"recordsTotal": total}).encode()
            if isinstance(second, int):
                return second, b""
            return 200, json.dumps({"data": second}).encode()
        self.x.get = get
        with contextlib.redirect_stderr(io.StringIO()):
            return self.x.save_hotfix_records(self.root)

    def test_failed_second_request_keeps_the_file(self):
        for second in (503, [], self.ROWS[:1]):
            self.assertIsNone(self.save(2, second), second)
            self.assertEqual(self.path.read_text(encoding="utf-8"), "pushID\ngood\n")

    def test_failed_fetch_fails_hotfix_records_only(self):
        self.save(2, 503)
        out = self.x.config.build_out_dir(BUILD)
        out.mkdir(parents=True)
        with contextlib.redirect_stderr(io.StringIO()):
            self.x.get = lambda path, params=None, timeout=None: (
                (200, BUILD.encode()) if path == "/casc/buildname"
                else (200, json.dumps({"recordsTotal": 2}).encode()) if params.get("length") == 1
                else (503, b""))
            self.assertEqual(self.x.main(["--build", BUILD, "--hotfix-records-only"]), 1)

    def test_complete_list_replaces_the_file(self):
        self.assertEqual(self.save(2, self.ROWS), 2)
        self.assertIn("112002", self.path.read_text(encoding="utf-8"))


class BuildDbGate(Base):
    """build_db.py refuses while the manifest lists failed tables."""

    def run_build_db(self, *args):
        cfg = config_mod.load(self.root / "data" / "scryer.toml", env={})
        return subprocess.run([sys.executable, str(dm_mod.PIPELINE_DIR / "build_db.py"), "--build", BUILD,
                               *args], env=pipeline.child_env(cfg), capture_output=True, text=True,
                              timeout=120)

    def setUp(self):
        super().setUp()
        self.out = self.x.config.build_out_dir(BUILD)
        (self.out / "db2_hotfixed").mkdir(parents=True)
        (self.out / "db2_hotfixed" / "B.csv").write_bytes(b"ID,Name\n1,stale\n")
        write(self.out / "manifest.json", json.dumps({"tables": {
            "A": {"resolution": "ok"}, "B": {"resolution": "error"}}}))

    def test_refuses_with_failed_tables(self):
        r = self.run_build_db()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("1 table(s) failed", r.stderr)
        self.assertIn("B", r.stderr)
        self.assertFalse((self.out / "wow.db").exists())
        self.assertFalse((self.out / "wow.db.tmp").exists())

    def test_allow_errors_passes_the_gate(self):
        r = self.run_build_db("--allow-errors")
        self.assertIn("--allow-errors: 1 failed table(s)", r.stderr)

    def test_failed_tables_reads_only_error_resolutions(self):
        self.assertEqual(self.x_build_db_failed(), ["B"])

    def x_build_db_failed(self):
        sys.path.insert(0, str(dm_mod.PIPELINE_DIR))
        try:
            spec = importlib.util.spec_from_file_location("build_db_under_test",
                                                          dm_mod.PIPELINE_DIR / "build_db.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        finally:
            sys.path.remove(str(dm_mod.PIPELINE_DIR))
        self.assertEqual(mod.failed_tables(self.root / "absent.json"), [])
        return mod.failed_tables(self.out / "manifest.json")


if __name__ == "__main__":
    unittest.main()
