---
name: market
description: WoW Forever auction house prices from the user's own auction addons (Naowh Forever's Market and its shipped prices, Auctionator, aux, TSM's desktop app data) with Scryer's market tools. Use for "what is X worth", "what does X sell for", vendor or auction, price history, what moved on the auction house, crafting or farming value. Never quote a price from memory or a website.
---

# Auction prices (Scryer)

Prices come from the user's own addon data, read on each call. Memory of
other WoW versions or price sites is wrong here.

| You want | Call |
|---|---|
| What an item sells for now | `market_price item=<ID or name>` |
| How its price moved | `market_history item= days=` (`metric=median` or `min_buyout` narrows it) |
| What rose or dropped most | `market_movers` (`direction=rose|dropped`, `days=`, `min_quality=`) |
| Which houses and addons Scryer has data from | `market_houses` |
| An item's ID first | `data_resolve kind=item` |

Answering:

- Say the source, house and time of each price (`at`, `age_hours`). Prices
  are as of the addon's last save (logout or /reload): an old one may be
  stale.
- `pick` is the newest lowest buyout per house. Give the other sources next to
  it when they differ; never average sources: each defines "median" and
  "market" its own way.
- `certain=false` houses come from keys that name no single house (an empty
  realm name, aux's ruleset key, Auctionator's realm-only key, an unmatched
  feed house). Never present them as the user's house; `market_houses`
  `next_step` says how the user maps one (`scryer market alias`).
- `naowh_feed` is the prices Naowh shipped at its release, from Blizzard's
  data, not the user's scan.
- `vendor_sell_price` is the floor: an auction price under it means vendor
  the item.
- Movers on few auctions (`auctions_now`) are often one listing, not a move.
- No stored price is not evidence the item does not sell: none of the
  user's addons saved one.
- `verified: source-read` means an addon's format was read from its code, not
  from a real saved file: check a surprising value in game.
