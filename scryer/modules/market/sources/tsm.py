"""TradeSkillMaster: the desktop app's AppData.lua. Third-party format write-up,
not measured here; TSM's code is All Rights Reserved and none of it is used.

Interface/AddOns/TradeSkillMaster_AppHelper/AppData.lua holds one call per data
set (a call can span lines):

    select(2, ...).LoadData("<TAG>","<name>",[[return {downloadTime=<unix>,
        fields={"itemString",...},data={{<key>,<v>,...},...}}]])

- name: "<Realm>-<Faction>" for realm tags, "Forever-<region>" (hardcore
  "Forever-HC-<region>") for region tags.
- key: a number (item ID) or a quoted item string ("i:<id>::i<level>").
- values: base 32 (digits 0-9A-V), most significant first; 0 means no value.
  regionSoldPerDay and regionSalePercent are stored x1000.
"""
from __future__ import annotations

import re
from pathlib import Path

from scryer.modules.market.sources.common import (FACTIONS, Batch, FormatError, HouseKey, ReadContext,
                                                  addon_file, split_realm_faction)

NAME = "tsm"
TITLE = "TradeSkillMaster (desktop app data)"
FILE_PARTS = ("TradeSkillMaster_AppHelper", "AppData.lua")
EVIDENCE = "source-read"

FIELDS = {
    "minBuyout": ("min_buyout", 1),
    "numAuctions": ("auctions", 1),
    "marketValueRecent": ("recent", 1),
    "marketValue": ("market", 1),
    "historical": ("historical", 1),
    "regionMarketValue": ("region_market", 1),
    "regionHistorical": ("region_historical", 1),
    "regionSale": ("region_sale", 1),
    "regionSoldPerDay": ("region_sold_per_day", 1000),
    "regionSalePercent": ("region_sale_rate", 1000),
}
PRICE_TAGS = frozenset({
    "AUCTIONDB_NON_COMMODITY_DATA", "AUCTIONDB_NON_COMMODITY_SCAN_STAT",
    "AUCTIONDB_NON_COMMODITY_HISTORICAL", "AUCTIONDB_COMMODITY_DATA",
    "AUCTIONDB_COMMODITY_SCAN_STAT", "AUCTIONDB_COMMODITY_HISTORICAL",
    "AUCTIONDB_REGION_STAT", "AUCTIONDB_REGION_HISTORICAL", "AUCTIONDB_REGION_SALE",
})

_CALL = re.compile(r'LoadData\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*\[\[return \{downloadTime=(\d+),'
                   r'fields=\{([^}]*)\},data=\{(.*?)\}\}\]\]\s*\)', re.S)
_ROW = re.compile(r'\{("?)([^",{}]+)\1,([^{}]*)\}')
_REGION = re.compile(r"^Forever-(?:HC-)?([A-Z]{2})$")
_ITEM = re.compile(r"^i:(\d+)(.*)$")


def files(client: Path | None) -> list[Path]:
    return addon_file(client, *FILE_PARTS)


def house_key(name: str) -> HouseKey:
    m = _REGION.match(name)
    if m:
        hc = "-HC-" in name
        return HouseKey(name, region=m.group(1), scope="region",
                        note="hardcore region average" if hc else "region average over every house")
    realm, faction = split_realm_faction(name)
    if faction in FACTIONS and realm:
        return HouseKey(name, realm=realm, faction=faction)
    return HouseKey(name, realm=realm or None, note="no faction in the name")


def item_key(key: str) -> tuple[int, str] | None:
    if key.isdigit():
        return int(key), ""
    m = _ITEM.match(key)
    if not m:
        return None              # battle pets (p:) and anything else
    tail = m.group(2).lstrip(":")
    return int(m.group(1)), tail


def base32(v: str) -> int | None:
    v = v.strip()
    if not v:
        return None
    try:
        return int(v, 32)
    except ValueError:
        return None


def read(path: Path, ctx: ReadContext) -> Batch:
    text = path.read_text(encoding="utf-8", errors="replace")
    b = Batch(NAME, path)
    calls = list(_CALL.finditer(text))
    if not calls:
        if "LoadData" in text:
            raise FormatError(f"{path.name}: LoadData calls in a shape this reader does not know")
        b.notes.append(f"{path.name} holds no data: the TSM desktop app has not synced yet")
        return b
    unknown: set[str] = set()
    for c in calls:
        tag, name, at = c.group(1), c.group(2), int(c.group(3))
        if tag not in PRICE_TAGS:
            continue
        fields = [f.strip().strip('"') for f in c.group(4).split(",") if f.strip()]
        if not fields or fields[0] != "itemString":
            raise FormatError(f"{tag} {name}: fields do not start with itemString")
        cols = []
        for f in fields[1:]:
            if f not in FIELDS:
                unknown.add(f)
            cols.append(FIELDS.get(f))
        if ctx.region and _REGION.match(name) and _REGION.match(name).group(1) != ctx.region:
            continue
        b.houses.setdefault(name, house_key(name))
        for r in _ROW.finditer(c.group(5)):
            ik = item_key(r.group(2))
            if ik is None:
                continue
            iid, variant = ik
            for i, (col, raw) in enumerate(zip(cols, r.group(3).split(","))):
                if col is None:
                    continue
                v = base32(raw)
                if not v:                      # 0 means no value
                    continue
                metric, scale = col
                b.add(name, iid, variant, metric, "scan", at, v / scale if scale != 1 else v,
                      fields[1 + i])
    if unknown:
        b.notes.append(f"fields not read: {', '.join(sorted(unknown))}")
    return b
