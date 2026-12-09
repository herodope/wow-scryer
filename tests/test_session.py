"""extract module: hotfixes from a running client (session.py) and the sync step
that uses them. Synthetic DBCache data, a temp client folder and data_root;
the copy itself (shadow copy, scheduled task) is replaced by stubs."""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scryer.core import config as config_mod
from scryer.core import datamine as dm_mod
from scryer.modules.extract import capture as cap
from scryer.modules.extract import session as sess
from scryer.modules.extract import sync
from tests.test_capture import cache_bytes

VERSION = "1.60.1.70700"
NAMES = {0x1111: "SpellEffect", 0x2222: "ItemSparse"}
CSV = ("pushID,tableName,recordID,build,status,firstDetected\n"
       f"112000,SpellEffect,1,{VERSION},1,2026-12-01 10:00:00\n"
       f"112001,ItemSparse,7,{VERSION},1,2026-12-01 10:00:00\n")


class Check(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.csv = Path(d.name) / "hotfixes.csv"
        self.csv.write_text(CSV, encoding="utf-8")
        self.known = sess.listed(self.csv)

    def test_listed(self):
        self.assertEqual(self.known, {(112000, "SpellEffect", 1): {1}, (112001, "ItemSparse", 7): {1}})
        self.assertIsNone(sess.listed(self.csv.with_name("missing.csv")))

    def test_only_listed_entries_and_lookups(self):
        data = cache_bytes(70700, [(112000, 0x1111, 1, 1, b"a"), (112001, 0x2222, 7, 1, b"b"),
                                   (-1, 0x2222, 9, 1, b"lookup"), ((1 << 24) + 9, 0x2222, 9, 1, b"lookup")])
        c = sess.check(data, self.known, NAMES)
        self.assertEqual((c["new"], c["pushes"]), (0, []))
        self.assertIn("no entry", sess.check_line(c))

    def test_new_push_status_change_and_unnamed_table(self):
        data = cache_bytes(70700, [(112000, 0x1111, 1, 3, b""),          # listed Valid: a status change
                                   (114837, 0x1111, 5, 1, b"new"),       # a push the extraction lacks
                                   (112001, 0x2222, 8, 1, b"r"),         # a listed push, an unlisted record
                                   (114838, 0x9999, 2, 4, b"")])         # table hash without a name
        c = sess.check(data, self.known, NAMES)
        self.assertEqual(c["new"], 3)
        self.assertEqual(c["pushes"], [112001, 114837, 114838])
        self.assertEqual(c["tables"], {"SpellEffect": 1, "ItemSparse": 1, "Unknown_00009999": 1})
        self.assertIn("3 entries not in the extraction: push 112001, 114837, 114838", sess.check_line(c))

    def test_unnamed_table_uses_wtls_name(self):
        """WTL lists a table it cannot name as Unknown_<HASH> (HotfixManager.cs);
        a listed entry of such a table is not new on every run."""
        known = {(114838, "Unknown_00009999", 2): {1}}
        data = cache_bytes(70700, [(114838, 0x9999, 2, 1, b"")])
        self.assertEqual(sess.check(data, known, NAMES)["new"], 0)

    def test_client_fills_in_a_listed_record(self):
        """Measured: a requested text turns an old push's Invalid entry Valid;
        WTL's list keeps Invalid. Not new, or every run would find it."""
        known = {(112709, "BroadcastText", 324693): {3}}
        data = cache_bytes(70700, [(112709, 0x0218_A0BB, 324693, 1, b"text")])
        self.assertEqual(sess.check(data, known, {0x0218_A0BB: "BroadcastText"})["new"], 0)

    def test_whole_entries(self):
        full = cache_bytes(70700, [(112000, 0x1111, 1, 1, b"abc"), (112001, 0x2222, 7, 1, b"defg")])
        self.assertEqual(sess.whole_entries(full), (full, 0))
        cut = full[:-2]                                       # the last entry is still being written
        data, trimmed = sess.whole_entries(cut)
        self.assertEqual(trimmed, cap.ENTRY.size + 2)
        self.assertEqual(len(cap.parse(data).entries), 1)
        self.assertEqual(sess.whole_entries(full[:cap.HEADER_SIZE + 5])[1], 5)


class Fixture(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.client = self.root / "wow" / "_forever_"
        self.adb = self.client / "Cache" / "ADB" / "enUS"
        self.adb.mkdir(parents=True)
        self.out = self.root / "data" / "out" / VERSION
        self.out.mkdir(parents=True)
        (self.out / "hotfixes.csv").write_text(CSV, encoding="utf-8")
        self.cfg = config_mod.from_dict({"data_root": str(self.root / "data"), "client": str(self.client)}, env={})
        self.b = dm_mod.BuildDir(VERSION, "forever", self.out, True, True)
        self.session = self.adb / "DBCache.bin4242.tmp"
        self.session.write_bytes(b"")

    def locked(self, *paths: Path):
        """open() fails like a running client's sharing violation for these paths."""
        real = open
        lock = {str(p) for p in paths}

        def fake(file, *a, **k):
            if str(file) in lock:
                raise PermissionError(32, "The process cannot access the file")
            return real(file, *a, **k)
        return mock.patch("builtins.open", fake)


class Running(Fixture):
    def test_locked_tmp_is_a_running_session(self):
        leftover = self.adb / "DBCache.bin77.tmp"
        leftover.write_bytes(b"x")
        (self.adb / "DBCache.bin").write_bytes(b"x")
        with self.locked(self.session):
            self.assertEqual([s.path for s in sess.running_sessions(self.cfg)], [self.session])
        self.assertEqual(sess.running_sessions(self.cfg), [])

    def test_no_elevation_and_no_task(self):
        with self.locked(self.session), mock.patch.object(sess, "is_elevated", return_value=False), \
                mock.patch.object(sess, "task_installed", return_value=False):
            with self.assertRaisesRegex(sess.SessionError, "session-copy install"):
                sess.copy_session(self.cfg)
        self.assertIsNone(sess.copy_session(self.cfg))       # not running: nothing to copy

    def test_copy_is_trimmed_to_whole_entries(self):
        full = cache_bytes(70700, [(112000, 0x1111, 1, 1, b"abc")])
        with self.locked(self.session), mock.patch.object(sess, "is_elevated", return_value=False), \
                mock.patch.object(sess, "task_installed", return_value=True), \
                mock.patch.object(sess, "_copy_by_task", return_value=full + b"XFTH"):
            c = sess.copy_session(self.cfg)
        self.assertEqual((c.data, c.trimmed, c.how, c.source), (full, 4, "task", self.session))

    def test_task_copy_is_removed_once_read(self):
        out = self.root / "task" / "out"
        out.mkdir(parents=True)

        def run_task(*_a, **_k):
            (out / sess.TASK_COPY).write_bytes(b"copy")
            (out / sess.TASK_RESULT).write_text(
                '{"ok": true, "source": "%s"}' % str(self.session).replace("\\", "\\\\"), encoding="utf-8")
            return mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(sess, "task_dir", return_value=out.parent), \
                mock.patch.object(sess.subprocess, "run", side_effect=run_task):
            self.assertEqual(sess._copy_by_task(self.session), b"copy")
        self.assertFalse((out / sess.TASK_COPY).exists())

    def test_elevated_sync_neither_copies_nor_touches_wtl(self):
        """An elevated sync would write and delete through data_root, which other
        accounts may be able to change."""
        sess.wtl_copy_path(self.cfg).parent.mkdir(parents=True)
        sess.wtl_copy_path(self.cfg).write_bytes(b"x")
        with self.locked(self.session), mock.patch.object(sess, "is_elevated", return_value=True), \
                mock.patch.object(sess, "task_installed", return_value=True):
            with self.assertRaisesRegex(sess.SessionError, "elevated"):
                sess.copy_session(self.cfg)
            with self.assertRaises(sess.SessionError):
                sess.give_wtl(self.cfg, b"y")
            self.assertFalse(sess.clear_wtl(self.cfg))
        self.assertEqual(sess.wtl_copy_path(self.cfg).read_bytes(), b"x")

    def test_install_refuses_group_sids(self):
        with mock.patch.object(sess, "is_elevated", return_value=True), \
                mock.patch.object(sess, "_powershell") as ps:
            for sid in ("S-1-1-0", "S-1-5-32-545", "S-1-5-11", "S-1-5-4", "S-1-5-21-1-2-3-4);(A;;GA;;;WD",
                        "S-1-5-21-1-2-3", sess.current_sid() + "\n",
                        sess.current_sid().rsplit("-", 1)[0] + "-513"):      # the domain's (None) group
                with self.assertRaisesRegex(sess.SessionError, "user account"):
                    sess.install(self.cfg, sid)
            ps.assert_not_called()

    def test_install_needs_elevation(self):
        with mock.patch.object(sess, "is_elevated", return_value=False):
            with self.assertRaisesRegex(sess.SessionError, "elevated"):
                sess.install(self.cfg)
            with self.assertRaisesRegex(sess.SessionError, "elevated"):
                sess.uninstall()


class Trust(unittest.TestCase):
    """Elevated code must not take paths or programs from the environment."""
    EVIL = {k: r"\\attacker\evil" for k in
            ("SystemRoot", "windir", "ProgramData", "ProgramFiles", "PATH", "PSModulePath")}

    def test_paths_ignore_the_environment(self):
        with mock.patch.dict("os.environ", self.EVIL):
            for p in (sess.system32(), sess.windows_dir(), sess.task_dir()):
                self.assertNotIn("evil", str(p).lower())
            self.assertTrue((sess.system32() / "esentutl.exe").is_file())
            self.assertEqual(sess.task_dir().parent.name.lower(), "program files")
            env = sess._system_env()
        self.assertFalse(any("evil" in v.lower() for v in env.values()))
        self.assertEqual(env["PSModulePath"].lower(),
                         str(sess.system32() / "WindowsPowerShell" / "v1.0" / "Modules").lower())

    def test_programs_start_by_absolute_path(self):
        with mock.patch.object(sess.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=1, stdout="", stderr="")
            sess.task_installed()
            sess._powershell(Path("x.ps1"))
        for call in run.call_args_list:
            self.assertTrue(Path(call.args[0][0]).is_absolute(), call.args[0][0])
        self.assertIn("env", run.call_args_list[1].kwargs)

    def test_current_sid_from_token(self):
        self.assertTrue(sess.is_user_sid(sess.current_sid()))
        self.assertFalse(sess.is_user_sid("S-1-5-32-544"))


class SyncStep(Fixture):
    def step(self, data: bytes | None, running: bool = True):
        copy = None if data is None else sess.SessionCopy(data, self.session, 1.8e9, "task", 0)
        out = io.StringIO()
        with mock.patch.object(sess, "running_sessions", return_value=[object()] if running else []), \
                mock.patch.object(sess, "copy_session", return_value=copy), \
                mock.patch.object(cap, "table_names", return_value=NAMES), \
                contextlib.redirect_stdout(out):
            got = sync.step_session(self.cfg, self.b, VERSION, dry=False)
        return got, out.getvalue()

    def test_nothing_new_stops_and_leaves_wtl_alone(self):
        got, log = self.step(cache_bytes(70700, [(112000, 0x1111, 1, 1, b"a"), (-1, 0x2222, 3, 1, b"x")]))
        self.assertEqual(got, "nothing_new")
        self.assertFalse(sess.wtl_copy_path(self.cfg).exists())
        self.assertIn("check: no entry", log)

    def test_new_push_goes_to_wtl(self):
        data = cache_bytes(70700, [(114837, 0x1111, 5, 1, b"new")])
        got, log = self.step(data)
        self.assertEqual(got, "new")
        self.assertEqual(sess.wtl_copy_path(self.cfg).read_bytes(), data)
        self.assertIn("push 114837", log)
        self.assertTrue(sess.clear_wtl(self.cfg))
        self.assertFalse(sess.clear_wtl(self.cfg))

    def test_other_build_is_not_fed(self):
        got, log = self.step(cache_bytes(70800, [(114837, 0x1111, 5, 1, b"new")]))
        self.assertEqual(got, "unreadable")
        self.assertFalse(sess.wtl_copy_path(self.cfg).exists())
        self.assertIn("not 1.60.1.70700", log)

    def test_dry_run_removes_nothing(self):
        sess.give_wtl(self.cfg, b"stale")
        out = io.StringIO()
        with mock.patch.object(sess, "running_sessions", return_value=[]), contextlib.redirect_stdout(out):
            self.assertEqual(sync.step_session(self.cfg, self.b, VERSION, dry=True), "closed")
        self.assertEqual(sess.wtl_copy_path(self.cfg).read_bytes(), b"stale")
        self.assertIn("would remove", out.getvalue())

    def test_closed_client_and_leftover_copy(self):
        sess.give_wtl(self.cfg, b"stale")
        got, log = self.step(None, running=False)
        self.assertEqual(got, "closed")
        self.assertFalse(sess.wtl_copy_path(self.cfg).exists())   # an earlier sync's copy is removed
        self.assertIn("removed a session copy", log)

    def test_copy_failure_goes_on(self):
        out = io.StringIO()
        with mock.patch.object(sess, "running_sessions", return_value=[object()]), \
                mock.patch.object(sess, "copy_session", side_effect=sess.SessionError("no task")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(sync.step_session(self.cfg, self.b, VERSION, dry=False), "unreadable")
        self.assertIn("Going on with DBCache.bin", out.getvalue())


if __name__ == "__main__":
    unittest.main()
