"""Naowh Forever: The Market (and QoL's Auction Prices) — two sources.

`naowh`: SavedVariables NaowhForever.lua, global NaowhForeverDB, account-wide:

    account.ahPrices[houseKey] = {prices={[id]=copper}, listed={[id]=count},
        medians={[id]=copper}, time=unix, medianTime=unix, seen={[id]=unix}}
    account.marketHistory[houseKey] = {at=unix, days={[day]=packed|table},
        listed={[day]={[id]=count}}}

houseKey is "<realm>-<faction>" (Alliance, Horde, Blackwater). A past day is
packed as ",id:median[:listed],..."; the current day is still a table. day is
floor(unix / 86400), a UTC day. An item's scan time is seen[id] when it was
priced from a listing the player saw, else the house's time.

`naowh_feed`: the addon file NaowhForever_AuctionData/Prices.lua, every
Forever auction house's prices from Blizzard's auction data at release:

    ns.AuctionFeed = {time=unix, regions={[regionId]={[houseId]={faction=...,
        prices="step:price:listed:median,..."}}}, middles={[regionId]={[faction]="..."}}}

Numbers are base 36; each step is the item ID's distance from the one before.
`time` is the Last-Modified of the oldest house. A feed house carries
Blizzard's house ID, not a realm name; the faction middles are the middle of
that faction's houses in the region.
"""
from __future__ import annotations

import re
from pathlib import Path

from scryer.core import savedvars as sv
from scryer.modules.market.sources.common import (FACTIONS, REGION_IDS, REGIONS, Batch, FormatError,
                                                  HouseKey, ReadContext, accounts_files, addon_file,
                                                  split_realm_faction, to_int)

NAME = "naowh"
FEED = "naowh_feed"
TITLE = "Naowh Forever: The Market"
FEED_TITLE = "Naowh Forever: Auction Data (shipped prices)"
SAVED_FILE = "NaowhForever.lua"
GLOBAL = "NaowhForeverDB"
FEED_PARTS = ("NaowhForever_AuctionData", "Prices.lua")
EVIDENCE = "measured"

_PACKED = re.compile(r"(\d+):(\d+)(?::(\d*))?")
_FEED_ITEM = re.compile(r"(\w+):(\w+):?(\w*):?(\w*)")
_FEED_START = re.compile(r"ns\.AuctionFeed\s*=\s*")


def files(client: Path | None) -> list[Path]:
    return accounts_files(client, SAVED_FILE)


def feed_files(client: Path | None) -> list[Path]:
    return addon_file(client, *FEED_PARTS)


def house_key(raw: str, region: str | None) -> HouseKey:
    realm, faction = split_realm_faction(raw)
    if faction is None:
        return HouseKey(raw, region=region, note="no faction in the key")
    if not realm:
        return HouseKey(raw, faction=faction, region=region,
                        note="empty realm name: saved while the game returned no realm name")
    return HouseKey(raw, realm=realm, faction=faction, region=region)


def _table(v) -> dict:
    return v if isinstance(v, dict) else {}


def read(path: Path, ctx: ReadContext) -> Batch:
    text = sv.read_text(path)
    g = sv.globals_in(text)
    if GLOBAL not in g:
        raise FormatError(f"{path.name} has no {GLOBAL}")
    b = Batch(NAME, path)
    prices = sv.find(text, [GLOBAL, "account", "ahPrices"], g)
    history = sv.find(text, [GLOBAL, "account", "marketHistory"], g)
    if prices is None and history is None:
        b.notes.append("no auction data saved yet (account.ahPrices and account.marketHistory are absent)")
        return b
    for raw, house in _table(prices).items():
        if not isinstance(house, dict):
            continue
        raw = str(raw)
        b.houses[raw] = house_key(raw, ctx.region)
        at = to_int(house.get("time"))
        seen = _table(house.get("seen"))
        listed = _table(house.get("listed"))
        for item, price in _table(house.get("prices")).items():
            iid, when = to_int(item), to_int(seen.get(item)) or at
            if iid is None or when is None:
                continue
            b.add(raw, iid, "", "min_buyout", "scan", when, to_int(price), "ahPrices.prices")
            b.add(raw, iid, "", "auctions", "scan", when, to_int(listed.get(item)), "ahPrices.listed")
        mt = to_int(house.get("medianTime"))
        for item, median in _table(house.get("medians")).items():
            iid = to_int(item)
            if iid is not None and mt is not None:
                b.add(raw, iid, "", "median", "scan", mt, to_int(median), "ahPrices.medians")
    for raw, house in _table(history).items():
        if not isinstance(house, dict):
            continue
        raw = str(raw)
        b.houses.setdefault(raw, house_key(raw, ctx.region))
        listed_days = _table(house.get("listed"))
        for day, packed in _table(house.get("days")).items():
            d = to_int(day)
            if d is None:
                continue
            if isinstance(packed, str):
                for m in _PACKED.finditer(packed):
                    iid = int(m.group(1))
                    b.add(raw, iid, "", "median", "day", d, int(m.group(2)), "marketHistory.days")
                    if m.group(3):
                        b.add(raw, iid, "", "auctions", "day", d, int(m.group(3)), "marketHistory.days")
            elif isinstance(packed, dict):
                counts = _table(listed_days.get(day))
                for item, price in packed.items():
                    iid = to_int(item)
                    if iid is None:
                        continue
                    b.add(raw, iid, "", "median", "day", d, to_int(price), "marketHistory.days")
                    b.add(raw, iid, "", "auctions", "day", d, to_int(counts.get(item)),
                          "marketHistory.listed")
    return b


# --- the shipped feed ----------------------------------------------------------


def decode_feed_prices(packed: str):
    """(item_id, price, listed, median) per entry; listed and median may be None."""
    item = 0
    for m in _FEED_ITEM.finditer(packed):
        item += int(m.group(1), 36)
        price = int(m.group(2), 36)
        listed = int(m.group(3), 36) if m.group(3) else None
        median = int(m.group(4), 36) if m.group(4) else None
        yield item, price, listed, median


def _feed_rows(b: Batch, raw: str, packed: str, at: int) -> None:
    for iid, price, listed, median in decode_feed_prices(packed):
        b.add(raw, iid, "", "min_buyout", "scan", at, price, "feed price")
        b.add(raw, iid, "", "auctions", "scan", at, listed, "feed listed")
        b.add(raw, iid, "", "median", "scan", at, median, "feed median")


def read_feed(path: Path, ctx: ReadContext) -> Batch:
    """The houses of the client's region (every region when it is unknown)."""
    text = path.read_text(encoding="utf-8")
    m = _FEED_START.search(text)
    if m is None:
        raise FormatError(f"{path.name} has no ns.AuctionFeed table")
    feed, _ = sv.value_at(text, m.end())
    if not isinstance(feed, dict) or not isinstance(feed.get("regions"), dict):
        raise FormatError(f"{path.name}: ns.AuctionFeed has no regions table")
    at = to_int(feed.get("time"))
    b = Batch(FEED, path, latest_only=True)
    if at is None:
        b.notes.append("the feed has no time: an empty placeholder (built at release only)")
        return b
    want = REGION_IDS.get(ctx.region) if ctx.region else None
    for rid, houses in feed["regions"].items():
        rid = to_int(rid)
        if rid is None or (want is not None and rid != want) or not isinstance(houses, dict):
            continue
        code = REGIONS.get(rid, str(rid))
        for hid, house in houses.items():
            if not isinstance(house, dict) or not house.get("prices"):
                continue
            faction = house.get("faction")
            raw = f"{code}:{hid}"
            b.houses[raw] = HouseKey(raw, faction=faction if faction in FACTIONS else None,
                                     region=code, note=f"Blizzard auction house {hid}: the feed "
                                     "names no realm")
            _feed_rows(b, raw, house["prices"], at)
    for rid, sides in _table(feed.get("middles")).items():
        rid = to_int(rid)
        if rid is None or (want is not None and rid != want):
            continue
        code = REGIONS.get(rid, str(rid))
        for faction, packed in _table(sides).items():
            if not isinstance(packed, str) or not packed:
                continue
            raw = f"{code}:middle:{faction}"
            b.houses[raw] = HouseKey(raw, faction=faction, region=code, scope="region",
                                     note=f"the middle of the region's {faction} houses")
            _feed_rows(b, raw, packed, at)
    if want is not None and not b.houses:
        b.notes.append(f"the feed has no houses for region {ctx.region}")
    return b
