"""extract_db2.py against a mocked WTL: how each pair of HTTP answers resolves,
and what a re-extraction leaves in db2/ and db2_hotfixed/ (build_db.py loads
every CSV it finds there)."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

from scryer.core import config as config_mod
from scryer.core import datamine as dm_mod
from tests.test_data import write

CSV = b"ID,Name\n1,fresh\n"


class ExtractDb2(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
