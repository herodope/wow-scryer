"""aux (Forever: auxForever). Source-read; no saved file from Forever has been
measured.

SavedVariables auxForever.lua (aux-addon.lua for the Classic name), global aux:

    aux.faction[factionKey] = {history_version = 3, history = {[priceKey] = line}}
    line = "day#low#market#units#points"
    points = "day@value@units;..." newest first, at most 14

- day: local calendar days since 1970-01-01.
- low: the day's lowest unit buyout. market: the median unit price of the
  cheapest 5% of units, from a full view of the item. units: units counted in
  that view. All in copper per unit.
- A point's value is that day's market price, or its low when no full view
  ran: stored as metric day_value.
- A line whose first field is over 1e7 is the 0.4 timestamp format: skipped.

factionKey on Forever is "<region>-<ruleset>|<faction>" (e.g. "US-Normal|Horde")
because GetRealmName() returns "" there: realms with the same ruleset share it.
Classic aux used "<realm>|<faction>". priceKey is "<id>:0", or
"<id>:<suffix text>" for random-suffix gear.
"""
from __future__ import annotations

import re
from pathlib import Path

from scryer.core import savedvars as sv
from scryer.modules.market.sources.common import (FACTIONS, REGION_IDS, Batch, FormatError, HouseKey,
                                                  ReadContext, accounts_files, to_int)

NAME = "aux"
TITLE = "aux (auxForever)"
SAVED_FILES = ("auxForever.lua", "aux-addon.lua")
GLOBAL = "aux"
HISTORY_VERSION = 3
OLD_FORMAT = 10_000_000
EVIDENCE = "source-read"

_RULESET = re.compile(r"^([A-Z]{2})-(\w+)$")


def files(client: Path | None) -> list[Path]:
    out: list[Path] = []
    for name in SAVED_FILES:
        out += accounts_files(client, name)
    return out


def house_key(raw: str, region: str | None) -> HouseKey:
    realm, sep, faction = raw.rpartition("|")
    if not sep or faction not in FACTIONS:
        return HouseKey(raw, region=region, note="no faction in the key")
    m = _RULESET.match(realm)
    if m and m.group(1) in REGION_IDS:
        return HouseKey(raw, faction=faction, region=m.group(1),
                        note=f"region and ruleset ({realm}), not a realm: every {m.group(2)} "
                             "realm of the region shares this key")
    return HouseKey(raw, realm=realm or None, faction=faction, region=region)


def price_key(key) -> tuple[int, str] | None:
    head, _, tail = str(key).partition(":")
    iid = to_int(head)
    if iid is None:
        return None
    return iid, ("" if tail in ("", "0") else f"suffix:{tail}")


def _num(s: str) -> int | None:
    s = s.strip()
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def read(path: Path, ctx: ReadContext) -> Batch:
    text = sv.read_text(path)
    g = sv.globals_in(text)
    b = Batch(NAME, path)
    if GLOBAL not in g:
        raise FormatError(f"{path.name} has no {GLOBAL} global")
    factions = sv.find(text, [GLOBAL, "faction"], g)
    if not isinstance(factions, dict):
        b.notes.append("no aux.faction table: aux has not saved prices yet")
        return b
    old = 0
    for raw, fdata in factions.items():
        if not isinstance(fdata, dict) or not isinstance(fdata.get("history"), dict):
            continue
        raw = str(raw)
        version = fdata.get("history_version")
        if version is not None and version != HISTORY_VERSION:
            b.notes.append(f"{raw!r}: history_version {version!r} is unknown "
                           f"(this reader knows {HISTORY_VERSION}); skipped")
            continue
        if version is None:
            b.notes.append(f"{raw!r}: no history_version; lines read by their shape")
        b.houses[raw] = house_key(raw, ctx.region)
        for key, line in fdata["history"].items():
            pk = price_key(key)
            if pk is None or not isinstance(line, str):
                continue
            parts = line.split("#")
            day = _num(parts[0]) if parts else None
            if day is None:
                continue
            if day > OLD_FORMAT:
                old += 1
                continue
            iid, variant = pk
            get = (lambda i: _num(parts[i]) if len(parts) > i else None)
            b.add(raw, iid, variant, "min_buyout", "day", day, get(1), "low")
            b.add(raw, iid, variant, "market", "day", day, get(2), "market")
            b.add(raw, iid, variant, "quantity", "day", day, get(3), "units")
            if len(parts) > 4 and parts[4]:
                for point in parts[4].split(";"):
                    f = point.split("@")
                    pday = _num(f[0]) if f else None
                    if pday is None or len(f) < 2:
                        continue
                    b.add(raw, iid, variant, "day_value", "day", pday, _num(f[1]), "points")
                    if len(f) > 2:
                        b.add(raw, iid, variant, "quantity", "day", pday, _num(f[2]), "points units")
    if old:
        b.notes.append(f"{old} line(s) in the old 0.4 timestamp format skipped")
    if not b.houses and not b.notes:
        b.notes.append("aux.faction holds no price history")
    return b
