"""Auctionator (Forever: the AuctionatorForever fork). Source-read; no saved file
from Forever has been measured.

SavedVariables Auctionator.lua:

    AUCTIONATOR_PRICE_DATABASE = {__dbversion = 8, [realmKey] = <CBOR string | table>}

With C_EncodingUtil (present on Forever) every realm's table is stored as a
CBOR string: the current one at logout, the others after login. A realm table
(version = 2) maps an item key to

    {m = last min buyout, s = last seen unix, l = {[day] = lowest low},
     h = {[day] = highest low}, a = {[day] = highest quantity}}

day is a string: whole days since SCAN_DAY_0, which is
time({year=2020, month=1, day=1, hour=0}), local midnight on the player's
machine, so a day is a local calendar day. The day's low is l[day], or h[day]
when they were equal (l is saved only when lower).

Item keys: "<id>", "g:<id>:<itemLevel>" (gear at item level 168 or more),
"gr:<id>:<suffix>" (legacy auction house), "p:<species>" (battle pets: none on
Forever, skipped).

Realm key: the modern auction house code keys by realm name with no faction;
the legacy code by "<realm> <faction>". Which one Forever loads is NOT MEASURED.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from scryer.core import cbor
from scryer.core import savedvars as sv
from scryer.modules.market.sources.common import (FACTIONS, Batch, FormatError, HouseKey,
                                                  ReadContext, accounts_files, to_int)

NAME = "auctionator"
TITLE = "Auctionator"
SAVED_FILE = "Auctionator.lua"
GLOBAL = "AUCTIONATOR_PRICE_DATABASE"
DB_VERSION = 8
EVIDENCE = "source-read"
DAY0 = (date(2020, 1, 1) - date(1970, 1, 1)).days   # day 0 as days since 1970-01-01


def files(client: Path | None) -> list[Path]:
    return accounts_files(client, SAVED_FILE)


def house_key(raw: str, region: str | None) -> HouseKey:
    head, _, tail = raw.rpartition(" ")
    if head and tail in FACTIONS:
        return HouseKey(raw, realm=head, faction=tail, region=region)
    return HouseKey(raw, realm=raw or None, region=region,
                    note="realm only, no faction: Auctionator's modern auction house code keys "
                         "its prices by realm, so the realm's Alliance, Horde and Blackwater "
                         "houses may share one table (NOT MEASURED on Forever)")


def item_key(key) -> tuple[int, str] | None:
    """(item ID, variant) of an Auctionator key; None for pets and unknown keys."""
    if isinstance(key, int):
        return key, ""
    s = str(key)
    iid = to_int(s)
    if iid is not None:
        return iid, ""
    kind, _, rest = s.partition(":")
    head, _, tail = rest.partition(":")
    iid = to_int(head)
    if iid is None:
        return None
    if kind == "g":
        return iid, f"ilvl:{tail}"
    if kind == "gr":
        return iid, f"suffix:{tail}"
    return None


def _realm_table(raw, name: str, notes: list[str]) -> dict | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            data = cbor.decode(sv.as_bytes(raw))
        except cbor.CBORError as exc:
            notes.append(f"realm {name!r}: its CBOR data does not decode ({exc}); skipped")
            return None
        if isinstance(data, dict):
            return data
        notes.append(f"realm {name!r}: CBOR data is not a table; skipped")
    return None


def _days(t) -> dict:
    if isinstance(t, dict):
        return t
    if isinstance(t, list):          # CBOR arrays decode as lists, from day 1
        return {i + 1: v for i, v in enumerate(t)}
    return {}


def read(path: Path, ctx: ReadContext) -> Batch:
    text = sv.read_text(path)
    g = sv.globals_in(text)
    b = Batch(NAME, path)
    if GLOBAL not in g:
        b.notes.append(f"no {GLOBAL}: Auctionator has not saved prices yet")
        return b
    db = sv.value_at(text, g[GLOBAL])[0]
    if not isinstance(db, dict):
        raise FormatError(f"{GLOBAL} is not a table")
    version = db.get("__dbversion")
    if version != DB_VERSION:
        raise FormatError(f"{GLOBAL} __dbversion is {version!r}; this reader knows {DB_VERSION}")
    pets = 0
    for realm, raw in db.items():
        if realm == "__dbversion":
            continue
        name = str(realm)
        data = _realm_table(raw, name, b.notes)
        if data is None:
            continue
        if data.get("version") not in (2, None):
            b.notes.append(f"realm {name!r}: realm data version {data.get('version')!r} is unknown; skipped")
            continue
        b.houses[name] = house_key(name, ctx.region)
        for key, rec in data.items():
            if key == "version":
                continue
            ik = item_key(key)
            if ik is None:
                pets += str(key).startswith("p:")
                continue
            if isinstance(rec, str):     # an older per-item CBOR record
                try:
                    rec = cbor.decode(sv.as_bytes(rec))
                except cbor.CBORError:
                    continue
            if not isinstance(rec, dict):
                continue
            iid, variant = ik
            s = to_int(rec.get("s"))
            if s:
                b.add(name, iid, variant, "min_buyout", "scan", s, to_int(rec.get("m")) or None, "m")
            lows, highs, avail = _days(rec.get("l")), _days(rec.get("h")), _days(rec.get("a"))
            for day in set(lows) | set(highs):
                d = to_int(day)
                if d is None:
                    continue
                low = to_int(lows.get(day))
                value, fld = (low, "l") if low is not None else (to_int(highs.get(day)), "h")
                b.add(name, iid, variant, "min_buyout", "day", DAY0 + d, value, fld)
            for day, qty in avail.items():
                d = to_int(day)
                if d is not None:
                    b.add(name, iid, variant, "quantity", "day", DAY0 + d, to_int(qty), "a")
    if pets:
        b.notes.append(f"{pets} battle pet key(s) skipped")
    return b
