"""market module: the SavedVariables reader, the CBOR decoder, each adapter on
hand-written saved files, the store (idempotent reads, aliases, feed matching)
and the tool envelopes, in a temp data_root with a fake client folder."""
from __future__ import annotations

import struct
import tempfile
import time
import unittest
from pathlib import Path

from scryer.core import cbor
from scryer.core import context as context_mod
from scryer.core import registry as registry_mod
from scryer.core import savedvars as sv
from scryer.modules import market as market_mod
from scryer.modules.market import ingest, items, store
from scryer.modules.market.sources import auctionator, naowh, tsm
from scryer.modules.market.sources import auxforever as aux
from scryer.modules.market.sources.common import FormatError, ReadContext

TODAY = int(time.time()) // 86400
US = ReadContext(region="US")


# --- writing Lua the way the game does -------------------------------------------


def lua_str(s) -> str:
    raw = s if isinstance(s, bytes) else s.encode("utf-8")
    out = []
    for b in raw:
        c = chr(b)
        if c == '"' or c == "\\":
            out.append("\\" + c)
        elif c == "\n":
            out.append("\\n")
        elif b < 32 or b >= 127:
            out.append(f"\\{b}")
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


def lua(v, indent=0) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (str, bytes)):
        return lua_str(v)
    lines = ["{"]
    for k, val in v.items():
        key = f"[{k}]" if isinstance(k, int) else f"[{lua_str(k)}]"
        lines.append(f"{key} = {lua(val)},")
    lines.append("}")
    return "\n".join(lines)


def saved(**globals_) -> str:
    return "\n".join(f"{name} = {lua(value)}" for name, value in globals_.items()) + "\n"


# --- a tiny CBOR encoder for fixtures ------------------------------------------------


def cbor_enc(v) -> bytes:
    def head(major, n):
        if n < 24:
            return bytes([major << 5 | n])
        for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * size):
                return bytes([major << 5 | info]) + n.to_bytes(size, "big")
        raise ValueError(n)
    if isinstance(v, bool):
        return b"\xf5" if v else b"\xf4"
    if isinstance(v, int):
        return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, float):
        return b"\xfb" + struct.pack(">d", v)
    if isinstance(v, str):
        e = v.encode()
        return head(3, len(e)) + e
    if isinstance(v, list):
        return head(4, len(v)) + b"".join(cbor_enc(x) for x in v)
    if isinstance(v, dict):
        return head(5, len(v)) + b"".join(cbor_enc(k) + cbor_enc(x) for k, x in v.items())
    raise TypeError(type(v))


class SavedVarsTest(unittest.TestCase):
    def test_game_layout(self):
        text = ('DB = {\n["a"] = {\n"x", -- [1]\n"y", -- [2]\n},\n["n"] = -1.5e2,\n[7] = true,\n'
                '["s"] = "q\\"\\\\\\n\\255\\0end",\nbare = 3,\n["gone"] = nil,\n}\nOther = 5\n')
        g = sv.globals_in(text)
        self.assertEqual(set(g), {"DB", "Other"})
        db = sv.load(text)["DB"]
        self.assertEqual(db["a"], {1: "x", 2: "y"})
        self.assertEqual(db["n"], -150.0)
        self.assertIs(db[7], True)
        self.assertEqual(db["bare"], 3)
        self.assertNotIn("gone", db)
        self.assertEqual(sv.as_bytes(db["s"]), b'q"\\\n\xff\x00end')
        self.assertEqual(sv.load(text)["Other"], 5)

    def test_find_builds_only_the_path(self):
        text = saved(DB={"keep": {"x": {"y": 1}}, "skip": {"z": "}{\"", "w": {1: 2}}})
        self.assertEqual(sv.find(text, ["DB", "keep", "x"]), {"y": 1})
        self.assertIsNone(sv.find(text, ["DB", "missing"]))
        self.assertIsNone(sv.find(text, ["DB", "keep", "x", "y", "deeper"]))
        self.assertIsNone(sv.find(text, ["Nope"]))
        self.assertEqual([k for k, _ in sv.entries(text, sv.globals_in(text)["DB"])], ["keep", "skip"])

    def test_round_trip_and_errors(self):
        value = {"t": {1: "a", 2: {"b": 2.25}}, 10: "é中", "bin": b"\x00\x01\xfe"}
        out = sv.load(saved(X=value))["X"]
        self.assertEqual(out["t"], value["t"])
        self.assertEqual(out[10], value[10])
        self.assertEqual(sv.as_bytes(out["bin"]), value["bin"])
        with self.assertRaises(sv.SavedVarsError):
            sv.load('X = {\n["a"] = 1,\n')
        with self.assertRaises(sv.SavedVarsError):
            sv.load('X = {\n["a"] = print("x"),\n}\n')


class CborTest(unittest.TestCase):
    def test_rfc_vectors(self):
        cases = {"00": 0, "1864": 100, "3863": -100, "f93c00": 1.0, "fb3ff199999999999a": 1.1,
                 "6449455446": "IETF", "83010203": [1, 2, 3], "a201020304": {1: 2, 3: 4},
                 "9fff": [], "5f42010243030405ff": b"\x01\x02\x03\x04\x05", "f4": False,
                 "f6": None, "c11a514b67b0": 1363896240,
                 "bf61610161629f0203ffff": {"a": 1, "b": [2, 3]}}
        for hx, want in cases.items():
            self.assertEqual(cbor.decode(bytes.fromhex(hx)), want, hx)

    def test_errors(self):
        for hx in ("", "1a0000", "8301", "0000", "ff", "a1"):
            with self.assertRaises(cbor.CBORError, msg=hx):
                cbor.decode(bytes.fromhex(hx))

    def test_round_trip_with_fixture_encoder(self):
        v = {"version": 2, "123": {"m": 500, "s": 1700000000, "l": {"2160": 450}, "h": {"2160": 500}}}
        self.assertEqual(cbor.decode(cbor_enc(v)), v)


class Client:
    """A fake Forever client folder (region US) with saved files."""

    def __init__(self, root: Path):
        self.flavor = root / "install" / "_forever_"
        self.flavor.mkdir(parents=True)
        (self.flavor.parent / ".build.info").write_text(
            "Branch!STRING:0|Version!STRING:0|Product!STRING:0\nus|1.60.1.71139|wowf\n", encoding="utf-8")
        self.sv = self.flavor / "WTF" / "Account" / "ACCT" / "SavedVariables"
        self.sv.mkdir(parents=True)
        self.addons = self.flavor / "Interface" / "AddOns"

    def saved(self, name: str, text: str) -> Path:
        p = self.sv / name
        p.write_text(text, encoding="utf-8")
        return p

    def addon(self, *parts: str, text: str) -> Path:
        p = self.addons.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p


def naowh_db(prices: dict, days: dict | None = None, at: int | None = None) -> str:
    at = at or (TODAY * 86400 + 3600)
    history = {}
    for d, items_ in (days or {}).items():
        history[d] = "," + ",".join(f"{i}:{p}:{n}" for i, (p, n) in items_.items()) + ","
    today_table = {i: p for i, (p, _) in (days or {}).get(TODAY, {}).items()}
    if TODAY in (days or {}):
        history[TODAY] = today_table
    return saved(NaowhForeverDB={
        "profiles": {"Default": {"ahPrices": True}},
        "dbVersion": 3,
        "account": {
            "ahPrices": {
                "Test Realm-Horde": {"prices": prices, "listed": {i: 4 for i in prices},
                                     "medians": {i: p + 10 for i, p in prices.items()},
                                     "time": at, "medianTime": at, "seen": {next(iter(prices)): at + 60}},
                "-Horde": {"prices": {2589: 1}, "time": at},
            },
            "marketHistory": {"Test Realm-Horde": {"at": at, "days": history,
                                                   "listed": {TODAY: {i: n for i, (_, n) in
                                                                      (days or {}).get(TODAY, {}).items()}}}},
            "marketSales": {"-Horde": {"seen": {"1:1": 1}}},
        }})


def b36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while True:
        n, r = divmod(n, 36)
        s = digits[r] + s
        if n == 0:
            return s


def feed_text(houses: dict, at: int) -> str:
    def pack(prices):
        out, last = [], 0
        for iid in sorted(prices):
            out.append(f"{b36(iid - last)}:{b36(prices[iid])}:{b36(3)}:{b36(prices[iid] + 5)}")
            last = iid
        return ",".join(out)
    regions = {1: {hid: {"faction": fac, "prices": pack(p)} for hid, (fac, p) in houses.items()},
               3: {900: {"faction": "Horde", "prices": pack({25: 7})}}}
    return ("local ns = _G.NaowhForever\n\nns.AuctionFeed = " +
            lua({"time": at, "regions": regions, "middles": {1: {"Horde": pack({25: 9})}}})
            .replace('["time"]', "time").replace('["regions"]', "regions").replace('["faction"]', "faction")
            .replace('["prices"]', "prices").replace('["middles"]', "middles") + "\n")


class NaowhTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.c = Client(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_saved_prices_and_history(self):
        p = self.c.saved("NaowhForever.lua", naowh_db(
            {2589: 100, 2592: 300}, {TODAY - 1: {2589: (90, 5)}, TODAY: {2589: (95, 6)}}))
        b = naowh.read(p, US)
        self.assertTrue(b.houses["Test Realm-Horde"].certain)
        self.assertFalse(b.houses["-Horde"].certain)
        self.assertIn("empty realm", b.houses["-Horde"].note)
        rows = {(r[0], r[1], r[3], r[4], r[5]): r[6] for r in b.rows}
        at = TODAY * 86400 + 3600
        self.assertEqual(rows[("Test Realm-Horde", 2589, "min_buyout", "scan", at + 60)], 100)  # seen time
        self.assertEqual(rows[("Test Realm-Horde", 2592, "min_buyout", "scan", at)], 300)
        self.assertEqual(rows[("Test Realm-Horde", 2592, "median", "scan", at)], 310)
        self.assertEqual(rows[("Test Realm-Horde", 2589, "median", "day", TODAY - 1)], 90)
        self.assertEqual(rows[("Test Realm-Horde", 2589, "auctions", "day", TODAY - 1)], 5)
        self.assertEqual(rows[("Test Realm-Horde", 2589, "median", "day", TODAY)], 95)
        self.assertEqual(rows[("Test Realm-Horde", 2589, "auctions", "day", TODAY)], 6)
        self.assertFalse(any("Sales" in r[7] for r in b.rows))

    def test_feed_region_and_delta_ids(self):
        p = self.c.addon(*naowh.FEED_PARTS, text=feed_text({110: ("Horde", {25: 100, 2589: 40000})}, 1700000000))
        b = naowh.read_feed(p, US)
        self.assertEqual(set(b.houses), {"US:110", "US:middle:Horde"})     # region 3 left out
        self.assertTrue(b.latest_only)
        rows = {(r[0], r[1], r[3]): r[6] for r in b.rows}
        self.assertEqual(rows[("US:110", 2589, "min_buyout")], 40000)
        self.assertEqual(rows[("US:110", 2589, "median")], 40005)
        self.assertEqual(rows[("US:110", 25, "auctions")], 3)
        self.assertEqual(rows[("US:middle:Horde", 25, "min_buyout")], 9)
        self.assertEqual(list(naowh.decode_feed_prices("p:35v:5:4mn,a:t3")),
                         [(25, 4099, 5, 5999), (35, 1047, None, None)])

    def test_feed_placeholder(self):
        p = self.c.addon(*naowh.FEED_PARTS, text="-- empty\n")
        with self.assertRaises(FormatError):
            naowh.read_feed(p, US)


class AuctionatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.c = Client(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_cbor_realm_and_table_realm(self):
        realm = {"version": 2, "2589": {"m": 120, "s": 1700000000, "l": {"2160": 100}, "h": {"2160": 130, "2161": 125},
                                        "a": {"2160": 40}},
                 "g:2592:200": {"m": 5, "s": 1700000001, "l": {}, "h": {}, "a": {}},
                 "p:42": {"m": 1, "s": 1, "l": {}, "h": {}, "a": {}}}
        text = saved(AUCTIONATOR_PRICE_DATABASE={
            "__dbversion": 8,
            "Test Realm": cbor_enc(realm),
            "Old Realm Alliance": {"version": 2, "7": {"m": 9, "s": 1700000002, "l": {}, "h": {}, "a": {}}},
        })
        b = auctionator.read(self.c.saved("Auctionator.lua", text), US)
        self.assertFalse(b.houses["Test Realm"].certain)
        self.assertIn("no faction", b.houses["Test Realm"].note)
        self.assertTrue(b.houses["Old Realm Alliance"].certain)
        rows = {(r[0], r[1], r[2], r[3], r[4], r[5]): (r[6], r[7]) for r in b.rows}
        d0 = auctionator.DAY0
        self.assertEqual(rows[("Test Realm", 2589, "", "min_buyout", "scan", 1700000000)], (120, "m"))
        self.assertEqual(rows[("Test Realm", 2589, "", "min_buyout", "day", d0 + 2160)], (100, "l"))
        self.assertEqual(rows[("Test Realm", 2589, "", "min_buyout", "day", d0 + 2161)], (125, "h"))
        self.assertEqual(rows[("Test Realm", 2589, "", "quantity", "day", d0 + 2160)], (40, "a"))
        self.assertIn(("Test Realm", 2592, "ilvl:200", "min_buyout", "scan", 1700000001), rows)
        self.assertIn("1 battle pet key(s) skipped", b.notes)
        self.assertEqual(d0 + 2160, 20422)        # 2025-11-30

    def test_unknown_version_and_bad_cbor(self):
        p = self.c.saved("Auctionator.lua", saved(AUCTIONATOR_PRICE_DATABASE={"__dbversion": 6}))
        with self.assertRaises(FormatError):
            auctionator.read(p, US)
        p = self.c.saved("Auctionator.lua", saved(AUCTIONATOR_PRICE_DATABASE={"__dbversion": 8, "R": b"\x83\x01"}))
        b = auctionator.read(p, US)
        self.assertEqual(b.rows, [])
        self.assertTrue(any("does not decode" in n for n in b.notes))


class AuxTest(unittest.TestCase):
    def test_history_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Client(Path(tmp))
            text = saved(aux={"faction": {
                "US-Normal|Horde": {"history_version": 3, "history": {
                    "2589:0": "20500#100#120#48#20499@110@30;20498@105@",
                    "2592:of the Owl": "20500#7###",
                    "7:0": "1700000000#1#1#1#",
                }},
                "Some Realm|Alliance": {"history_version": 3, "history": {"25:0": "20500#5#6#7#"}},
                "Old|Horde": {"history_version": 2, "history": {"25:0": "20500#5#6#7#"}},
            }})
            b = aux.read(c.saved("auxForever.lua", text), US)
        self.assertFalse(b.houses["US-Normal|Horde"].certain)
        self.assertIn("ruleset", b.houses["US-Normal|Horde"].note)
        self.assertTrue(b.houses["Some Realm|Alliance"].certain)
        self.assertNotIn("Old|Horde", b.houses)
        rows = {(r[0], r[1], r[2], r[3], r[5]): r[6] for r in b.rows}
        k = "US-Normal|Horde"
        self.assertEqual(rows[(k, 2589, "", "min_buyout", 20500)], 100)
        self.assertEqual(rows[(k, 2589, "", "market", 20500)], 120)
        self.assertEqual(rows[(k, 2589, "", "quantity", 20500)], 48)
        self.assertEqual(rows[(k, 2589, "", "day_value", 20499)], 110)
        self.assertEqual(rows[(k, 2589, "", "quantity", 20499)], 30)
        self.assertEqual(rows[(k, 2589, "", "day_value", 20498)], 105)
        self.assertEqual(rows[(k, 2592, "suffix:of the Owl", "min_buyout", 20500)], 7)
        self.assertNotIn((k, 2592, "suffix:of the Owl", "market", 20500), rows)
        self.assertFalse(any(r[1] == 7 for r in b.rows))
        self.assertTrue(any("old 0.4" in n for n in b.notes))
        self.assertTrue(any("history_version 2" in n for n in b.notes))


class TsmTest(unittest.TestCase):
    def test_app_data(self):
        text = (
            'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY_DATA","Test Realm-Horde",[[return {downloadTime=1700000000,'
            'fields={"itemString","minBuyout","numAuctions","marketValueRecent"},data={{2589,V,3,0},'
            '{"i:2592::i45",10,1,10},{"p:5",1,1,1}}}]]) --<x>\n'
            'select(2, ...).LoadData("AUCTIONDB_REGION_SALE","Forever-US",[[return {downloadTime=1700000100,'
            'fields={"itemString","regionSale","regionSoldPerDay","regionSalePercent"},data={{2589,100,7Q,5E}}}]])\n'
            'select(2, ...).LoadData("AUCTIONDB_REGION_STAT","Forever-EU",[[return {downloadTime=1700000100,'
            'fields={"itemString","regionMarketValue"},data={{2589,100}}}]])\n'
            'select(2, ...).LoadData("APP_INFO","Global",[[return {version=1}]])\n')
        with tempfile.TemporaryDirectory() as tmp:
            c = Client(Path(tmp))
            b = tsm.read(c.addon(*tsm.FILE_PARTS, text=text), US)
        self.assertTrue(b.houses["Test Realm-Horde"].certain)
        self.assertEqual(b.houses["Forever-US"].scope, "region")
        self.assertNotIn("Forever-EU", b.houses)
        rows = {(r[0], r[1], r[2], r[3]): r[6] for r in b.rows}
        self.assertEqual(rows[("Test Realm-Horde", 2589, "", "min_buyout")], 31)
        self.assertEqual(rows[("Test Realm-Horde", 2589, "", "auctions")], 3)
        self.assertNotIn(("Test Realm-Horde", 2589, "", "recent"), rows)          # 0 = no value
        self.assertEqual(rows[("Test Realm-Horde", 2592, "i45", "min_buyout")], 32)
        self.assertEqual(rows[("Forever-US", 2589, "", "region_sale")], 1024)
        self.assertEqual(rows[("Forever-US", 2589, "", "region_sold_per_day")], 0.250)
        self.assertEqual(rows[("Forever-US", 2589, "", "region_sale_rate")], 0.174)
        self.assertFalse(any(r[1] == 5 for r in b.rows))

    def test_unknown_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Client(Path(tmp))
            p = c.addon(*tsm.FILE_PARTS, text='LoadData("X", {})\n')
            with self.assertRaises(FormatError):
                tsm.read(p, US)
            p.write_text("", encoding="utf-8")
            self.assertEqual(tsm.read(p, US).rows, [])


class StoreAndToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.c = Client(root)
        self.data = root / "data"
        self.data.mkdir()
        cfg = self.data / "scryer.toml"
        cfg.write_text(f"client = '{str(self.c.flavor).replace(chr(92), '/')}'\n", encoding="utf-8")
        self.ctx = context_mod.load(cfg)
        self.prices = {i: 1000 + i for i in range(1, 31)}
        days = {TODAY - d: {1: (50000 + 1000 * (7 - d), 5), 2: (20000, 2)} for d in range(0, 8)}
        self.naowh = self.c.saved("NaowhForever.lua", naowh_db(self.prices, days))
        feed = {110: ("Horde", {i: p for i, p in self.prices.items()}),
                111: ("Horde", {i: p * 3 for i, p in self.prices.items()}),
                112: ("Alliance", {1: 5})}
        self.c.addon(*naowh.FEED_PARTS, text=feed_text(feed, TODAY * 86400))

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, **kw):
        return ingest.sync(self.ctx.config, self.data, **kw)

    def count(self):
        with store.connect(self.data) as conn:
            return conn.execute("SELECT count(*) FROM price").fetchone()[0]

    def test_idempotent_sync_and_feed_match(self):
        rep = self.sync()
        self.assertEqual({r["source"] for r in rep.read}, {"naowh", "naowh_feed"})
        self.assertEqual(rep.region, "US")
        self.assertEqual(rep.matched, [{"feed_key": "US:110", "house": "Test Realm-Horde",
                                        "items_agreeing": 30}])
        n = self.count()
        rep2 = self.sync()
        self.assertEqual((rep2.read, len(rep2.unchanged)), ([], 2))
        self.sync(force=True)
        self.assertEqual(self.count(), n)
        with store.connect(self.data) as conn:
            hs = {h["house"]: h for h in store.houses(conn)}
        self.assertTrue(hs["Test Realm-Horde"]["certain"])
        self.assertEqual({k["source"] for k in hs["Test Realm-Horde"]["keys"]}, {"naowh", "naowh_feed"})
        self.assertFalse(hs["naowh:-Horde"]["certain"])
        self.assertFalse(hs["naowh_feed:US:111"]["certain"])
        self.assertTrue(hs["Region US Horde"]["certain"])

    def test_alias_and_failed_read_keeps_rows(self):
        self.sync()
        with store.connect(self.data) as conn:
            store.set_alias(conn, "naowh", "-Horde", "Test Realm-Horde")
            hs = {h["house"] for h in store.houses(conn)}
            self.assertNotIn("naowh:-Horde", hs)
            with self.assertRaises(store.StoreError):
                store.set_alias(conn, "naowh", "nope", "Test Realm-Horde")
            with self.assertRaises(store.StoreError):
                store.set_alias(conn, "naowh", "-Horde", "not a house")
            store.set_alias(conn, "naowh", "-Horde", "reset")
            self.assertIn("naowh:-Horde", {h["house"] for h in store.houses(conn)})
        n = self.count()
        self.naowh.write_text("NaowhForeverDB = {\n[\"account\"] = {\n", encoding="utf-8")
        rep = self.sync()
        self.assertEqual(len(rep.failed), 1)
        self.assertEqual(self.count(), n)
        out = market_mod.houses_envelope(self.ctx)
        naowh_src = next(s for s in out["data"]["sources"] if s["source"] == "naowh")
        self.assertIn("error", naowh_src["files"][0])

    def test_feed_is_latest_only(self):
        self.sync()
        self.c.addon(*naowh.FEED_PARTS, text=feed_text({110: ("Horde", {1: 5})}, TODAY * 86400 + 60))
        self.sync()
        with store.connect(self.data) as conn:
            n = conn.execute("SELECT count(*) FROM price p JOIN alias a ON a.id=p.alias_id "
                             "WHERE a.source='naowh_feed' AND a.raw_key='US:110'").fetchone()[0]
        self.assertEqual(n, 3)

    def test_price_history_movers(self):
        out = market_mod.price_envelope(self.ctx, "3")
        self.assertEqual(out["verified"], "measured")
        d = out["data"]
        self.assertEqual(d["item"]["id"], 3)
        self.assertEqual(d["houses"][0]["house"], "Test Realm-Horde")
        self.assertEqual(d["pick"][0]["min_buyout"]["value"], 1003)
        self.assertTrue(any("certain=false" in n for n in out["notes"]) or
                        all(h["certain"] for h in d["houses"]))
        out = market_mod.price_envelope(self.ctx, "3", house="nope")
        self.assertIn("error", out["data"])
        out = market_mod.price_envelope(self.ctx, "Copper Ore")
        self.assertIn("error", out["data"])                           # no extracted build
        out = market_mod.price_envelope(self.ctx, "99999")
        self.assertEqual(out["data"]["houses"], [])

        h = market_mod.history_envelope(self.ctx, "1", house="Test Realm-Horde", metric="median")
        series = {s["from"]: s["points"] for s in h["data"]["series"] if s["source"] == "naowh"}
        self.assertEqual(len(series["day"]), 8)
        self.assertEqual(series["day"][-1][1], 57000)
        self.assertEqual(series["scan"], [[market_mod.when("day", TODAY), 1011]])

        m = market_mod.movers_envelope(self.ctx, days=7)
        md = m["data"]
        self.assertEqual((md["house"], md["source"], md["metric"]), ("Test Realm-Horde", "naowh", "median"))
        self.assertEqual([r["id"] for r in md["movers"]], [1])             # item 2: 2 auctions
        self.assertEqual(md["movers"][0]["change_pct"], round((57000 - 50000) / 50000 * 100, 1))
        m = market_mod.movers_envelope(self.ctx, days=7, min_auctions=0, direction="dropped")
        self.assertEqual(m["data"]["movers"], [])
        self.assertIn("error", market_mod.movers_envelope(self.ctx, source="naowh_feed")["data"])
        self.assertEqual(market_mod.gold(1234567), "123g 45s 67c")
        self.assertEqual(market_mod.gold(5), "5c")


class ItemDbTest(unittest.TestCase):
    def test_names_quality_vendor(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "wow.db"
            conn = sqlite3.connect(p)
            conn.execute('CREATE TABLE ItemSparse (ID, Display_lang, OverallQualityID, SellPrice)')
            conn.execute('CREATE TABLE ItemSearchName (ID, Display_lang, OverallQualityID)')
            conn.executemany("INSERT INTO ItemSparse VALUES (?,?,?,?)",
                             [(2589, "Linen Cloth", 1, 13), (2592, "Wool Cloth", 1, 33)])
            conn.execute("INSERT INTO ItemSearchName VALUES (14165, 'Pagan Britches', 2)")
            conn.commit()
            conn.close()
            idb = items.ItemDb(p, "1.60.1.71139")
            self.assertEqual(idb.info([2589, 14165, 1])[2589], {"name": "Linen Cloth", "quality": 1, "sell_price": 13})
            self.assertEqual(idb.info([14165])[14165]["name"], "Pagan Britches")
            self.assertEqual([f["id"] for f in idb.find("linen cloth")], [2589])
            self.assertEqual({f["id"] for f in idb.find("Cloth")}, {2589, 2592})
            self.assertEqual(idb.find("nothing"), [])


class RegistryTest(unittest.TestCase):
    def test_module_registers_its_tools(self):
        reg = registry_mod.discover({})
        tools = registry_mod.collect_tools(reg, None)
        self.assertEqual(reg.modules["market"].state, "active")
        self.assertEqual({t.name for t in tools if t.module == "market"},
                         {"market_houses", "market_price", "market_history", "market_movers"})
        self.assertTrue(all(t.read_only for t in tools if t.module == "market"))


if __name__ == "__main__":
    unittest.main()
