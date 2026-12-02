"""extract module: hotfix cache captures (capture.py), the opt-in capture on
every call (server wrapper, CLI), and the capture status the reminders read.
Synthetic DBCache.bin files in a temp client folder; a temp data_root."""
from __future__ import annotations

import contextlib
import inspect
import io
import lzma
import os
import struct
import tempfile
import typing
import unittest
from pathlib import Path
from unittest import mock

from scryer.core import cli, config as config_mod
from scryer.core import server
from scryer.modules.extract import capture as cap


def cache_bytes(build: int, entries, version: int = 9) -> bytes:
    """entries: (push, table_hash, record, status, body bytes)."""
    out = bytearray(b"XFTH" + struct.pack("<ii", version, build) + b"\0" * 32)
    for push, table, record, status, body in entries:
        out += cap.ENTRY.pack(b"XFTH", 91, push, 0, table, record, len(body), status) + body
    return bytes(out)


BASE = [(112000, 0x1111, 1, 1, b"aa"), (112000, 0x1111, 2, 3, b""), (112001, 0x2222, 7, 1, b"x")]


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = self.root / "wow" / "_forever_"
        self.adb = self.client / "Cache" / "ADB" / "enUS"
        self.adb.mkdir(parents=True)
        (self.root / "data" / "out" / "1.60.1.70700").mkdir(parents=True)
        self.cfg = self.config()

    def config(self, **extra):
        return config_mod.from_dict({"data_root": str(self.root / "data"), "client": str(self.client), **extra},
                                    env={})

    def put(self, data: bytes, name: str = "DBCache.bin", when: float | None = None) -> Path:
        p = self.adb / name
        p.write_bytes(data)
        if when is not None:
            os.utime(p, (when, when))
        return p


class Format(unittest.TestCase):
    def test_parse(self):
        c = cap.parse(cache_bytes(70700, BASE))
        self.assertEqual((c.version, c.build, len(c.entries)), (9, 70700, 3))
        self.assertEqual(c.entries[0][:5], (112000, 0x1111, 1, 1, 2))

    def test_bad_files(self):
        with self.assertRaises(cap.CaptureError):
            cap.parse(b"FCHT" + b"\0" * 40)
        with self.assertRaises(cap.CaptureError):
            cap.parse(cache_bytes(70700, BASE, version=8))
        with self.assertRaises(cap.CaptureError):
            cap.parse(cache_bytes(70700, BASE)[:-1])

    def test_diff(self):
        new = BASE[:1] + [(112000, 0x1111, 2, 1, b"now")] + [(112005, 0x3333, 9, 1, b"n")]
        d = cap.diff(cap.parse(cache_bytes(1, BASE)), cap.parse(cache_bytes(1, new)), {0x1111: "BroadcastText"})
        self.assertEqual((d["added"], d["removed"], d["changed"]), (1, 1, 1))
        self.assertEqual(d["changed_by_status"], {"Invalid -> Valid": 1})
        self.assertEqual(d["new_push_ids"], [112005])
        self.assertEqual(d["tables"], {"BroadcastText": 1, "0x00003333": 1})


class Capture(Fixture):
    def test_store_dedupe_and_notice(self):
        self.put(cache_bytes(70700, BASE), when=1_764_000_000)
        r = cap.capture(self.cfg, trigger="test")
        self.assertEqual(len(r["stored"]), 1)
        e = r["stored"][0]
        self.assertEqual((e["version"], e["kind"]), ("1.60.1.70700", "cache"))
        self.assertTrue(e["path"].startswith("_forever_/1.60.1.70700/20251124T"))
        stored = cap.captures_root(self.cfg) / e["path"]
        self.assertEqual(lzma.decompress(stored.read_bytes()), cache_bytes(70700, BASE))
        self.assertEqual(r["notice"]["kind"], "first_capture")

        state = cap.root(self.cfg) / cap.STATE_NAME
        before = state.stat().st_mtime_ns
        r = cap.capture(self.cfg, trigger="test")
        self.assertEqual((r["stored"], r["unchanged"]), ([], 1))
        self.assertEqual(state.stat().st_mtime_ns, before, "an unchanged cache writes nothing")

        new = BASE[:1] + [(112000, 0x1111, 2, 1, b"now")]
        self.put(cache_bytes(70700, new), when=1_764_100_000)
        r = cap.capture(self.cfg, trigger="test")
        n = r["notice"]
        self.assertEqual(n["kind"], "changed")
        self.assertEqual((n["diff"]["removed"], n["diff"]["changed"]), (1, 1))
        self.assertIn("1 changed", cap.notice_line(n))
        self.assertIsNotNone(cap.take_notice(self.cfg))
        self.assertIsNone(cap.take_notice(self.cfg), "a notice is shown once")

    def test_same_entries_rewritten_is_no_notice(self):
        self.put(cache_bytes(70700, BASE), when=1_764_000_000)
        cap.capture(self.cfg, trigger="test")
        cap.take_notice(self.cfg)
        self.put(cache_bytes(70700, list(reversed(BASE))), when=1_764_100_000)
        r = cap.capture(self.cfg, trigger="test")
        self.assertEqual(len(r["stored"]), 1)
        self.assertIsNone(r["notice"])

    def test_new_build(self):
        self.put(cache_bytes(70700, BASE), when=1_764_000_000)
        cap.capture(self.cfg, trigger="test")
        self.put(cache_bytes(70800, BASE), when=1_764_100_000)
        n = cap.capture(self.cfg, trigger="test")["notice"]
        self.assertEqual((n["kind"], n["previous"]["version"]), ("new_build", "1.60.1.70700"))
        self.assertEqual(n["client_cache"]["version"], "70800")   # not extracted: the bare build

    def test_leftover_locked_and_header_only(self):
        self.put(cache_bytes(70700, BASE), name="DBCache.bin8188.tmp")
        self.put(cache_bytes(70700, BASE[:1]), name="DBCache.bin999.tmp")
        self.put(b"XFTH" + b"\0" * 8, name="DBCache.bin5.tmp")
        real = cap.read_source
        with mock.patch.object(cap, "read_source",
                               side_effect=lambda p: None if p.name == "DBCache.bin999.tmp" else real(p)):
            r = cap.capture(self.cfg, trigger="test")
        self.assertEqual([e["pid"] for e in r["stored"]], [8188])
        self.assertTrue(r["stored"][0]["path"].endswith("-pid8188.bin.xz"))
        self.assertEqual(r["locked"], 1)
        self.assertEqual(r["notice"]["kind"], "leftover")

    def test_hand_copy_is_recognised(self):
        data = cache_bytes(70700, BASE)
        hand = cap.captures_root(self.cfg) / "_forever_" / "1.60.1.70700" / "20251124T000000Z-hand.bin"
        hand.parent.mkdir(parents=True)
        hand.write_bytes(data)
        (hand.parent / "ItemSparse1.tmp").write_bytes(b"FCHT")      # not DBCache data: ignored
        self.put(data)
        self.assertEqual(cap.status(self.cfg)["state"], "captured")
        self.assertFalse((cap.root(self.cfg) / cap.STATE_NAME).exists(), "status writes nothing")
        r = cap.capture(self.cfg, trigger="test")
        self.assertEqual(r["stored"], [])

    def test_status_and_reminder(self):
        self.assertTrue(cap.status(self.cfg)["state"].startswith("no hotfix cache"))
        self.put(cache_bytes(70700, BASE))
        s = cap.status(self.cfg)
        self.assertEqual(s["state"], "not captured: DBCache.bin")
        self.assertIn("scryer hotfix capture", cap.reminder(s))
        self.assertIn("hotfix_auto_capture", cap.reminder(s))
        cap.capture(self.cfg, trigger="test")
        s = cap.status(self.cfg)
        self.assertEqual(s["state"], "captured")
        self.assertIsNone(cap.reminder(s))

    def test_no_client(self):
        cfg = config_mod.from_dict({"data_root": str(self.root / "data")}, env={})
        with mock.patch.object(cap.winpaths, "detect_client", return_value=None):
            with self.assertRaises(cap.CaptureError):
                cap.capture(cfg, trigger="test")
            self.assertTrue(cap.status(cfg)["state"].startswith("NOT MEASURED"))


class Auto(Fixture):
    def test_off_reads_nothing(self):
        self.put(cache_bytes(70700, BASE))
        self.assertIsNone(cap.auto(self.cfg))
        self.assertFalse(cap.root(self.cfg).exists())

    def test_on_notices_once(self):
        cfg = self.config(hotfix_auto_capture=True)
        self.put(cache_bytes(70700, BASE))
        self.assertEqual(cap.auto(cfg)["kind"], "first_capture")
        self.assertIsNone(cap.auto(cfg))

    def test_failure_never_raises(self):
        cfg = self.config(hotfix_auto_capture=True)
        with mock.patch.object(cap, "capture", side_effect=RuntimeError("disk")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(cap.auto(cfg))
        self.assertIn("disk", err.getvalue())


def sample_tool(build: str = "", full: bool = False) -> dict:
    return {"build": build, "source": "s", "verified": "measured", "data": full, "next_step": "first"}


class Wrapper(unittest.TestCase):
    NOTICE = {"kind": "first_capture", "client_cache": {"version": "1.60.1.70700", "written": "t"}}

    def test_signature_and_hints_kept(self):
        w = server.with_notice(sample_tool, lambda: None)
        self.assertEqual(inspect.signature(w, eval_str=True), inspect.signature(sample_tool, eval_str=True))
        self.assertEqual(typing.get_type_hints(w), typing.get_type_hints(sample_tool))
        self.assertEqual(w.__name__, "sample_tool")

    def test_notice_added(self):
        out = server.with_notice(sample_tool, lambda: self.NOTICE)(build="b")
        self.assertIn("First capture", out["notes"][-1])
        self.assertTrue(out["next_step"].startswith("first "))
        self.assertIn("scryer sync --hotfixes", out["next_step"])
        plain = server.with_notice(sample_tool, lambda: None)()
        self.assertNotIn("notes", plain)

    def test_server_wraps_only_when_on(self):
        for on in (False, True):
            ctx = mock.Mock()
            ctx.config.hotfix_auto_capture = on
            ctx.registry.modules.get.return_value = mock.Mock(state="active")
            self.assertEqual(server.hotfix_capture_on(ctx), on)


class Config(unittest.TestCase):
    def test_key_and_env(self):
        self.assertFalse(config_mod.from_dict({}, env={}).hotfix_auto_capture)
        self.assertTrue(config_mod.from_dict({"hotfix_auto_capture": True}, env={}).hotfix_auto_capture)
        with self.assertRaises(config_mod.ConfigError):
            config_mod.from_dict({"hotfix_auto_capture": "yes"}, env={})
        env = {config_mod.AUTO_CAPTURE_ENV: "false"}
        self.assertFalse(config_mod.from_dict({"hotfix_auto_capture": True}, env=env).hotfix_auto_capture)
        env = {config_mod.AUTO_CAPTURE_ENV: "${user_config.hotfix_auto_capture}"}
        self.assertTrue(config_mod.from_dict({"hotfix_auto_capture": True}, env=env).hotfix_auto_capture)


class Cli(Fixture):
    def run_cli(self, *argv, auto: bool):
        toml = self.root / "data" / "scryer.toml"
        toml.write_text(f"client = '{self.client}'\nhotfix_auto_capture = {str(auto).lower()}\n", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict(os.environ, {config_mod.AUTO_CAPTURE_ENV: "", config_mod.CLIENT_ENV: ""}):
            rc = cli.main(["--config", str(toml), *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_any_command_captures_when_on(self):
        self.put(cache_bytes(70700, BASE))
        rc, _out, err = self.run_cli("modules", auto=True)
        self.assertEqual(rc, 0)
        self.assertIn("First capture", err)
        rc, _out, err = self.run_cli("modules", auto=True)
        self.assertNotIn("capture", err, "shown once")

    def test_off_and_explicit_command(self):
        self.put(cache_bytes(70700, BASE))
        _rc, _out, err = self.run_cli("modules", auto=False)
        self.assertEqual(err, "")
        rc, out, _err = self.run_cli("hotfix", "capture", auto=False)
        self.assertEqual(rc, 0)
        self.assertIn("stored DBCache.bin", out)
        rc, out, _err = self.run_cli("hotfix", "status", auto=False)
        self.assertIn("hotfix cache: captured", out)

    def test_explicit_capture_prints_a_pending_notice(self):
        self.put(cache_bytes(70700, BASE))
        cap.capture(self.config(), trigger="auto")          # an auto capture nobody was shown
        _rc, out, _err = self.run_cli("hotfix", "capture", auto=False)
        self.assertIn("nothing new", out)
        self.assertIn("First capture", out)
        self.assertIsNone(cap.take_notice(self.config()))


if __name__ == "__main__":
    unittest.main()
