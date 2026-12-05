# market module

Auction house prices from the auction addons the user runs. Scryer reads the
addons' price tables from their saved data, keeps them as one history in
`data_root/market/market.sqlite`, and answers through four read-only tools.
Nothing in the store ships; it is the user's own data.

No auction addon stores prices in a shared format or through a shared library.
In game they share prices through runtime APIs (`TSM_API.GetCustomPriceValue`,
`Auctionator.API.v1.GetAuctionPriceByItemID`); on disk each keeps its own
layout. So each addon has an adapter that maps its layout to the store.

## Sources

| Source | Reads | Format evidence |
|---|---|---|
| `naowh` | SavedVariables `NaowhForever.lua` (Naowh Forever: The Market and QoL's Auction Prices) | **measured**: read from a real saved file |
| `naowh_feed` | `Interface\AddOns\NaowhForever_AuctionData\Prices.lua`, the prices Naowh ships with each release | **measured** |
| `auctionator` | SavedVariables `Auctionator.lua` (the AuctionatorForever fork) | **source-read**: no Forever saved file measured |
| `aux` | SavedVariables `auxForever.lua` (Classic name `aux-addon.lua`) | **source-read** |
| `tsm` | `Interface\AddOns\TradeSkillMaster_AppHelper\AppData.lua`, written by the TSM desktop app | **source-read** from a third-party write-up; TSM's code is All Rights Reserved and none of it is used |

Files are looked up under the client folder (`scryer.toml` `client`, else
auto-detected), in every `WTF\Account\<account>\SavedVariables\`. A source
whose file is missing is listed as "no file found".

Only price tables are read. Character names, gold, sales, posts and every
other saved setting stay in the files; the store holds none of them.

A tool's `verified` is `measured` when every value it returns comes from a
measured-format source, else `source-read`.

## When files are read

Each tool call first checks every source file's size and modification time
and reads the ones that changed (`ingest.sync`). An unchanged file costs one
`stat`; a changed one is skipped again when its SHA-256 is unchanged. Nothing
runs between calls: no watcher, no schedule. `scryer market sync` does the
same from the command line, `--force` rereads everything.

Measured on a 3.3 MB `NaowhForever.lua` and the 1.9 MB shipped feed: a first
read of both takes about 6 to 8 s (530 000 rows, a 44 MB store); a call with
nothing changed about 10 ms.

The game writes SavedVariables only on logout or `/reload`, so every price is
"as of the last save". A file that fails to read (the game mid-write, or a
format the adapter does not know) is recorded with its error and its earlier
rows stay; `market_houses` shows the error.

## The store

| Table | Holds |
|---|---|
| `snapshot` | one read of one file: source, path, mtime, size, sha256, rows, notes, error |
| `house` | an auction house (`scope = house`: realm and faction) or a region (`scope = region`); `certain = 0` for a key that cannot name one house |
| `alias` | an addon's own key: `(source, raw_key)` to `house_id`; `how` is `auto` (from the key), `matched` (a feed house matched by prices) or `user` (`scryer market alias`) |
| `price` | `alias, item_id, variant, metric, grain, observed, value, field` |

- `grain`: `scan` (`observed` = UTC unix time of the scan) or `day`
  (`observed` = days since 1970-01-01).
- `variant`: `""` for the base item, else the addon's suffix or level part
  as written (`suffix:of the Owl`, `ilvl:200`, `i45`).
- `field`: the addon's own name for the value (`ahPrices.medians`, `m`, `l`,
  `points`, `marketValue`), so two addons' "market" never merge.
- The primary key leaves out the value: reading the same file twice adds
  nothing, and a later read of the same day replaces that day's value.
  History therefore grows past each addon's own pruning window.
- `naowh_feed` keeps only its latest release: each new release replaces the
  previous one.

## Metrics, and what each addon means by them

Copper per unit unless the metric is a count or a rate. Addons define the
same word differently: tools show sources side by side and never average
them.

| Metric | naowh | naowh_feed | auctionator | aux | tsm |
|---|---|---|---|---|---|
| `min_buyout` | lowest buyout per item at the last scan, or when the player saw a listing (`ahPrices.prices`, time `seen[id]` or the house's `time`) | lowest buyout at release | `m`: last minimum seen (scan, time `s`); `l[day]` or `h[day]`: the day's lowest (day) | `low`: the day's lowest unit buyout | `minBuyout`: DBMinBuyout |
| `median` | the median of everything listed with a buyout, weighted by quantity (`ahPrices.medians`, per scan); per day in `marketHistory` | the house's median at release | - | - | - |
| `market` | - | - | - | median unit price of the cheapest 5% of units, from a full view | `marketValue`: DBMarket (a 14-day weighted average) |
| `day_value` | - | - | - | a past day's market price, or its low when no full view ran (`points`) | - |
| `recent`, `historical` | - | - | - | - | DBRecent, DBHistorical |
| `auctions` | auctions with a buyout, a stack counted once | the same, at release | - | - | `numAuctions` |
| `quantity` | - | - | `a[day]`: the day's highest quantity seen | `units`: units in the full view | - |
| `region_*` | - | - | - | - | DBRegionMarketAvg, DBRegionHistorical, DBRegionSaleAvg, DBRegionSoldPerDay, DBRegionSaleRate (the last two are counts and rates, stored x1000 in the file) |

Day boundaries differ by source:

- `naowh`: `floor(unix / 86400)`, a UTC day.
- `auctionator`: days since local midnight of 2020-01-01 on the player's
  machine, so a local calendar day.
- `aux`: local calendar days since 1970-01-01.

A daily value from a local-day source can sit one day off a UTC-day source
around midnight.

Naowh's daily medians (`marketHistory`) come from the player's fast scans, or
from the release's prices on days the release was newer than the scan.

## Houses and keys

Each addon names a house its own way, and on Forever `GetRealmName()` can
return an empty string (measured in saved data):

| Source | Key | Certain? |
|---|---|---|
| naowh | `<realm>-<faction>` | yes; `-<faction>` (empty realm) is not |
| naowh_feed | `<region>:<Blizzard house ID>`; `<region>:middle:<faction>` | a house is not (the feed names no realm); a middle is a region |
| auctionator | the realm name (modern auction house code), or `<realm> <faction>` (legacy) | the realm-only key is not: one realm has Alliance, Horde and Blackwater houses. Which code Forever loads is NOT MEASURED |
| aux | `<region>-<ruleset>|<faction>` on Forever (`US-Normal|Horde`); `<realm>|<faction>` on Classic | the ruleset key is not: every realm of that ruleset shares it |
| tsm | `<Realm>-<Faction>`; `Forever-<region>` (hardcore `Forever-HC-<region>`) | yes; the region key is a region |

A certain key maps to the house `<realm>-<faction>`, shared by every source
that names the same realm and faction exactly. An uncertain key gets a house
of its own, labelled `<source>:<key>`, until the user points it at a house:

```
scryer market alias naowh "-Horde" "<realm>-Horde"
scryer market alias aux "US-Normal|Horde" "<realm>-Horde"
scryer market alias naowh "-Horde" reset
```

Feed houses are matched to the player's houses by prices, as Naowh does in
game: for each of the player's houses, the feed house of the same faction
whose lowest prices agree with the player's latest own scan on the most items,
within 1%, if at least 20 agree and no other feed house ties. The match is
redone after every read; a `user` alias is never changed.

## Tools

| Tool | Does |
|---|---|
| `market_houses` | houses, every key mapped to each (with `how`, item count, newest value, note), and every source with its files, read time, rows and errors. `next_step` asks for an alias when the user's own scans sit under an uncertain key |
| `market_price` | an item (ID or name, names from the newest extracted build) per house and source: each metric's latest value with time, age and field; the vendor sell price; and `pick`, per certain house, the newest lowest buyout. Uncertain houses and regions are listed after the user's houses. Capped at 10 houses unless `full=true` |
| `market_history` | one value per day over `days` (default 30) per house, source, metric and `from` (`day` = the addon's own daily record, `scan` = its scans grouped by day); `metric=` and `source=` narrow it. 60 points per series unless `full=true` |
| `market_movers` | items whose daily value changed most in one house over `days` (default 7). One source's own series: naowh `median`, auctionator `min_buyout`, aux `day_value`, tsm `market` (the source with most days by default; `naowh_feed` keeps no history). Each item's latest day (within a day of the house's newest) against its newest day at least `days` earlier. Filters: `min_price` at both ends (default 1g), `min_quality` (default 1, Common; needs an extracted build), `min_auctions` on the latest day (default 3, where the source counts auctions). `direction`: both, rose, dropped. 20 rows unless `limit=` or `full=true` |

The house defaults to the certain house with the newest own scan.

## CLI

```
scryer market sync [--source S] [--force]
scryer market houses [--json]
scryer market alias SOURCE KEY HOUSE        # HOUSE: a label, '<realm>-<faction>', or reset
scryer market price ITEM [--house H] [--source S]
scryer market history ITEM [--house H] [--days N] [--metric M] [--source S]
scryer market movers [--house H] [--days N] [--source S] [--metric M] [--direction both|rose|dropped]
                     [--min-price C] [--min-quality Q] [--min-auctions N] [--limit N]
```

## Formats

### naowh (measured)

Global `NaowhForeverDB`, account-wide:

```
account.ahPrices[houseKey] = {prices={[id]=copper}, listed={[id]=count}, medians={[id]=copper},
                              time=unix, medianTime=unix, seen={[id]=unix}, requested=unix}
account.marketHistory[houseKey] = {at=unix, days={[day]=packed | {[id]=copper}}, listed={[day]={[id]=count}}}
```

A past day is packed as `",id:median[:listed],..."`; the current day is still
a table. 14 days are kept.

### naowh_feed (measured)

```
ns.AuctionFeed = {time=unix, regions={[regionId]={[houseId]={faction="Horde", prices="..."}}},
                  middles={[regionId]={Horde="...", ...}}}
```

`prices` is `step:price:listed:median,...` in base 36; each step is the item
ID's distance from the previous entry, and `listed` or `median` may be empty.
`time` is the Last-Modified of the oldest house in Blizzard's data. Only the
client's region is read (`.build.info` branch; every region when unknown).

### auctionator (source-read: fiote/AuctionatorForever)

```
AUCTIONATOR_PRICE_DATABASE = {__dbversion = 8, [realmKey] = <CBOR string | table>}
realm table (version = 2): [itemKey] = {m=copper, s=unix, l={[day]=copper}, h={[day]=copper}, a={[day]=count}}
```

With `C_EncodingUtil` every realm is stored as a CBOR string (Lua escapes in
the file, decoded by `scryer/core/cbor.py`). `l[day]` is saved only when lower
than `h[day]`. Item keys: `"<id>"`, `"g:<id>:<itemLevel>"` (item level 168 or
more), `"gr:<id>:<suffix>"`, `"p:<species>"` (skipped). Another `__dbversion`
stops the read. `AUCTIONATOR_PRICE_DATABASE_GLOBAL` and the posting history are
not read.

### aux (source-read: TylerHampton/aux-forever)

```
aux.faction[factionKey] = {history_version = 3, history = {[priceKey] = "day#low#market#units#points"}}
points = "day@value@units;..."  (newest first, at most 14)
```

A first field over 1e7 is the 0.4 timestamp format and is skipped; another
`history_version` skips that faction. `priceKey` is `"<id>:0"` or
`"<id>:<suffix text>"`.

### tsm (source-read: a third-party format write-up)

One call per data set, possibly over several lines:

```
select(2, ...).LoadData("<TAG>","<name>",[[return {downloadTime=unix,fields={"itemString",...},data={{key,v,...},...}}]])
```

Values are base 32 (`0-9A-V`); 0 means no value. Keys are item IDs or item
strings (`i:<id>::i<level>`); pets (`p:`) are skipped. Tags read: the
`AUCTIONDB_*` realm, commodity and region tags; `APP_INFO`, `SHOPPING_SEARCHES`
and others are ignored. Only the client's region's region tags are read. The
TSM addon's own `TradeSkillMaster.lua` SavedVariables (item cache, accounting)
is not read.

## Auctioneer: not supported

Recorded for later support. Source-read from NoobyGains/Auctioneer-Forever (a
port of the Auctioneer 12.x rewrite, GPL v2, last commit 2026-09-24); a guide
also names a second Forever port by crediar, not read.

- SavedVariables: `AuctioneerConfig`, `AuctioneerData` (only an
  `itemHasLevel` cache), `AuctioneerServers`, `AuctioneerStatsOverTimeData`,
  `AuctioneerUtilAppraiserData`, `AuctioneerUtilDealFinderData`; per character
  `AuctioneerLocal`.
- Prices: `AuctioneerStatsOverTimeData[auctionKey][hourSlice] = {count={[id]=qty}, price={[id]=minPrice}}`,
  `hourSlice = floor(GetServerTime() / 3600)`, kept 7 days
  (`Auctioneer_Stats_OverTime/Main.lua`).
- `auctionKey = GetRealmName()` (`Auctioneer/Main.lua`), which can be `""` on
  Forever: every realm and faction would share one key.
- Item id (`Auctioneer/Internal.lua` `ItemKeyKey`): `"<id>:<level>:<suffix>:<species>"`,
  or shorter forms such as `"<id>::<suffix>"`.
- The older Auc-Advanced stat modules (Stat-Simple, Stat-Histogram) are a
  different layout; their source was not reachable.

## Not covered

- The player's own sales, purchases, posts and gold (Naowh's `marketSales`
  and Ledger, TSM accounting, Auctionator posting history).
- Online price sources (TSM's public CSV, Blizzard's API): Scryer reads local
  files only.
- Writing prices back into the game.
- Battle pets.
