"""What every market adapter returns, and helpers they share.

An adapter reads one file and returns a Batch: the houses it names (each by
the addon's own key) and price rows. A row is

    (raw_key, item_id, variant, metric, grain, observed, value, field)

- raw_key: the addon's own key for the auction house (or region).
- variant: "" for the base item; else the addon's suffix or level part
  ("suffix:of the Owl", "ilvl:200", "i45"), kept as the addon wrote it.
- metric: one of METRICS. field: the addon's own name for the value, so a
  "market" from one addon is never mistaken for another addon's.
- grain: "scan" (observed = UTC unix time), "hour" (unix time of the hour's
  start) or "day" (observed = days since 1970-01-01 of the calendar day the
  addon recorded; see docs/modules/market.md for whose calendar).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# Copper per unit unless noted.
METRICS = {
    "min_buyout": "lowest buyout per unit",
    "median": "median buyout per unit (the addon's own definition)",
    "market": "the addon's market value (each addon defines it differently)",
    "day_value": "the addon's one stored value for a past day",
    "recent": "TSM DBRecent",
    "historical": "TSM DBHistorical",
    "auctions": "number of auctions listed (count, not copper)",
    "quantity": "units available (count, not copper)",
    "region_market": "TSM DBRegionMarketAvg",
    "region_historical": "TSM DBRegionHistorical",
    "region_sale": "TSM DBRegionSaleAvg",
    "region_sold_per_day": "TSM DBRegionSoldPerDay (items per day, not copper)",
    "region_sale_rate": "TSM DBRegionSaleRate (fraction 0..1, not copper)",
}
COUNT_METRICS = frozenset({"auctions", "quantity", "region_sold_per_day", "region_sale_rate"})
GRAINS = ("scan", "hour", "day")
FACTIONS = ("Alliance", "Horde", "Blackwater")
REGIONS = {1: "US", 2: "KR", 3: "EU", 4: "TW", 5: "CN"}
REGION_IDS = {v: k for k, v in REGIONS.items()}
SECONDS_PER_DAY = 86400


class FormatError(ValueError):
    """The file is not in a format this adapter knows: it reads nothing
    rather than guessing."""


@dataclass(frozen=True)
class HouseKey:
    raw: str
    realm: str | None = None
    faction: str | None = None
    region: str | None = None
    scope: str = "house"        # house | region
    note: str = ""              # why the house is uncertain, or what the key means

    @property
    def certain(self) -> bool:
        """A key that names exactly one auction house, or one region."""
        if self.scope == "region":
            return bool(self.region)
        return bool(self.realm) and self.faction in FACTIONS


Row = tuple  # (raw_key, item_id, variant, metric, grain, observed, value, field)


@dataclass
class Batch:
    source: str
    path: Path
    houses: dict[str, HouseKey] = field(default_factory=dict)
    rows: list[Row] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    latest_only: bool = False   # replace this source's rows instead of adding history

    def add(self, raw_key: str, item_id: int, variant: str, metric: str, grain: str,
            observed: int, value, field_: str) -> None:
        if value is None or observed is None:
            return
        self.rows.append((raw_key, int(item_id), variant, metric, grain, int(observed), value, field_))


@dataclass(frozen=True)
class ReadContext:
    region: str | None = None   # the client's region code (US, EU, ...), when known


def accounts_files(client: Path | None, name: str) -> list[Path]:
    """WTF/Account/<account>/SavedVariables/<name> for every account."""
    if client is None:
        return []
    root = Path(client) / "WTF" / "Account"
    if not root.is_dir():
        return []
    return sorted(p for p in root.glob(f"*/SavedVariables/{name}") if p.is_file())


def addon_file(client: Path | None, *parts: str) -> list[Path]:
    if client is None:
        return []
    p = Path(client).joinpath("Interface", "AddOns", *parts)
    return [p] if p.is_file() else []


def split_realm_faction(key: str, sep: str = "-") -> tuple[str, str | None]:
    """'Realm Name-Horde' -> ('Realm Name', 'Horde'); no faction suffix -> (key, None)."""
    head, s, tail = key.rpartition(sep)
    if s and tail in FACTIONS:
        return head, tail
    return key, None


_INT = re.compile(r"^-?\d+$")


def to_int(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, (str, bytes)):
        s = v.decode() if isinstance(v, bytes) else v
        return int(s) if _INT.match(s.strip() or "x") else None
    return None
