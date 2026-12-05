"""market module: auction house prices from the user's own auction addons,
stored in data_root/market/market.sqlite.

MCP tools: market_houses, market_price, market_history, market_movers.
CLI: scryer market sync|houses|alias|price|history|movers (scryer market -h).

Each tool call first reads the addon files that changed since their last read
(ingest.sync); nothing runs between calls. Sources and their formats:
docs/modules/market.md.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from scryer.core.envelope import cap_rows, envelope
from scryer.modules.market import ingest, items, store
from scryer.modules.market.sources import BY_NAME, SOURCES
from scryer.modules.market.sources.common import COUNT_METRICS, METRICS, SECONDS_PER_DAY
from scryer.modules.market.sources.naowh import FEED

SOURCE = "addon saved data (data_root/market/market.sqlite)"
QUALITY = {0: "Poor", 1: "Common", 2: "Uncommon", 3: "Rare", 4: "Epic", 5: "Legendary",
           6: "Artifact", 7: "Heirloom"}
# The series market_movers compares, per source: each addon's own daily value.
SERIES = {"naowh": "median", "auctionator": "min_buyout", "aux": "day_value", "tsm": "market"}
HOUSE_ROWS = 10
MOVER_ROWS = 20
HISTORY_POINTS = 60
SAVE_NOTE = ("Prices are as of each addon's last save: the game writes saved data only on logout "
             "or /reload.")
COPPER_NOTE = ("Values are copper per unit ('gold' shows them as g/s/c) except auctions, quantity, "
               "region_sold_per_day and region_sale_rate, which are counts or rates.")
UNCERTAIN_NOTE = ("certain=false houses come from keys that cannot name one auction house (see each "
                  "key's note): never present their prices as the user's own house.")
MEANING_NOTE = ("Addons define 'median', 'market' and 'auctions' differently (docs/modules/market.md): "
                "compare sources side by side, never average them.")


def _cfg(ctx):
    return getattr(ctx, "config", None) if ctx is not None else None


def _root(ctx) -> Path:
    cfg = _cfg(ctx)
    if cfg is None:
        raise store.StoreError(getattr(ctx, "config_error", None) or "no scryer.toml loaded")
    return Path(cfg.data_root)


def _err(msg: str, nxt: str | None = None) -> dict:
    return envelope({"error": msg}, source=SOURCE, verified="unverified", next_step=nxt)


def gold(copper) -> str | None:
    if copper is None:
        return None
    c = int(round(copper))
    sign, c = ("-" if c < 0 else ""), abs(c)
    g, s, cc = c // 10000, (c // 100) % 100, c % 100
    parts = [f"{g}g"] if g else []
    if s or g:
        parts.append(f"{s}s")
    parts.append(f"{cc}c")
    return sign + " ".join(parts)


def when(grain: str, observed: int) -> str:
    if grain == "day":
        return datetime.fromtimestamp(observed * SECONDS_PER_DAY, timezone.utc).strftime("%Y-%m-%d")
    return datetime.fromtimestamp(observed, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _age_hours(ts: int) -> float:
    return round((time.time() - ts) / 3600, 1)


def _value(metric: str, v) -> dict:
    out = {"value": int(v) if float(v).is_integer() else round(v, 3)}
    if metric not in COUNT_METRICS:
        out["gold"] = gold(v)
    return out


def _sync(ctx) -> tuple[list[str], ingest.Report | None]:
    try:
        rep = ingest.sync(_cfg(ctx), _root(ctx))
    except Exception as exc:  # noqa: BLE001 - a failed read must not stop the answer
        return [f"reading the addon files failed: {type(exc).__name__}: {exc}; answering from the "
                "rows stored earlier"], None
    notes = []
    if rep.read:
        notes.append("read changed file(s) first: " + "; ".join(
            f"{r['source']} ({r['rows']} rows)" for r in rep.read) + f" in {rep.seconds:.1f}s")
    for f in rep.failed:
        notes.append(f"{f['source']}: {Path(f['file']).name} did not read ({f['error']}); its earlier "
                     "rows stay")
    if rep.client is None:
        notes.append("no WoW Forever client folder found (scryer.toml client): nothing new was read")
    return notes, rep


def _evidence(sources) -> str:
    ev = {BY_NAME[s].evidence for s in sources if s in BY_NAME}
    return "source-read" if "source-read" in ev else "measured"


def _item(ctx, query) -> tuple[int | None, dict, dict | None]:
    """(item ID, item info, error envelope)."""
    idb = items.for_config(_cfg(ctx))
    q = str(query).strip()
    if q.isdigit():
        iid = int(q)
        return iid, {"id": iid, **idb.info([iid]).get(iid, {})}, None
    if not idb.ok:
        return None, {}, _err(f"no extracted build to look up the name {q!r} ({idb.error}); pass the "
                              "item ID", "Ask the user for the item ID, or run scryer sync to extract a build.")
    found = idb.find(q)
    exact = [f for f in found if f.get("name", "").lower() == q.lower()]
    pick = exact if exact else found
    if len(pick) == 1 and "id" in pick[0]:
        return pick[0]["id"], pick[0], None
    if not pick:
        return None, {}, _err(f"no item named like {q!r} in wow.db {idb.build}",
                              "Say it was not found; do not substitute a similar item.")
    return None, {}, envelope({"candidates": pick}, source=f"wow.db {idb.build}", verified="measured",
                              build=idb.build, next_step="Several items match: ask which one, then "
                              "call again with its ID.")


def _quality(info: dict) -> dict:
    q = info.get("quality")
    out = {k: v for k, v in info.items() if k not in ("quality", "sell_price")}
    if q is not None:
        out["quality"] = QUALITY.get(q, q)
    if info.get("sell_price") is not None:
        out["vendor_sell_price"] = {"value": info["sell_price"], "gold": gold(info["sell_price"])}
    return out


def _house_arg(conn, house: str):
    if not house:
        return None, None
    h = store.find_house(conn, house)
    if h is None:
        labels = [r["label"] for r in conn.execute("SELECT label FROM house ORDER BY certain DESC, label")]
        return None, _err(f"no house {house!r}. Houses: {', '.join(labels) or 'none'}",
                          "Call market_houses for the list.")
    return h, None


# --- tools ---------------------------------------------------------------------------


def houses_envelope(ctx, full: bool = False) -> dict:
    try:
        root = _root(ctx)
        notes, rep = _sync(ctx)
        with store.connect(root) as conn:
            hs = store.houses(conn)
            snaps = store.snapshots(conn)
    except store.StoreError as exc:
        return _err(str(exc))
    client = ingest.client_folder(_cfg(ctx))
    found = ingest.found_files(client)
    last = {(s["source"], s["path"]): s for s in snaps}
    sources = []
    for s in SOURCES:
        entry = {"source": s.name, "title": s.title, "format": s.evidence, "files": []}
        for f in found.get(s.name, []):
            sn = last.get((s.name, str(f)))
            fe = {"file": str(f)}
            if sn is not None:
                fe.update({"read_at": sn["read_at"], "rows": sn["rows"]})
                if sn["error"]:
                    fe["error"] = sn["error"]
                if sn["notes"]:
                    fe["notes"] = sn["notes"].split("\n")
            entry["files"].append(fe)
        if not entry["files"]:
            entry["files"] = "no file found"
        sources.append(entry)
    for h in hs:
        for k in h["keys"]:
            if k["newest"]:
                k["newest"] = datetime.fromtimestamp(k["newest"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows, cut = cap_rows(hs, max(HOUSE_ROWS, 30), full)
    nxt = None
    uncertain = [k for h in hs if not h["certain"] for k in h["keys"]
                 if BY_NAME.get(k["source"]) and BY_NAME[k["source"]].own_scan]
    if uncertain:
        nxt = ("Some of the user's own scans are under keys that name no single house (certain=false). "
               "Ask the user which house each is, then they run: scryer market alias <source> \"<key>\" "
               "\"<realm>-<faction>\" (or an existing house label).")
    notes += [UNCERTAIN_NOTE, "how: auto = from the key itself; matched = a feed house matched to the "
              "user's own scan by prices; user = set with scryer market alias."]
    return envelope({"houses": rows, "sources": sources}, source=SOURCE, verified="measured",
                    truncated=cut, notes=notes, next_step=nxt)


def price_envelope(ctx, item, house: str = "", source: str = "", full: bool = False) -> dict:
    try:
        root = _root(ctx)
    except store.StoreError as exc:
        return _err(str(exc))
    notes, _ = _sync(ctx)
    iid, info, err = _item(ctx, item)
    if err:
        return err
    if source and source not in BY_NAME:
        return _err(f"unknown source {source!r}; sources: {', '.join(BY_NAME)}")
    with store.connect(root) as conn:
        h, err = _house_arg(conn, house)
        if err:
            return err
        rows = store.item_rows(conn, iid, h["id"] if h else None, source or None)
    if not rows:
        return envelope({"item": _quality(info), "houses": []}, source=SOURCE, verified="measured",
                        notes=notes + ["No stored price for this item"
                                       + (f" in {house}" if house else "") + ". That is not evidence "
                                       "it does not sell: none of the user's addons saved one."])
    latest: dict = {}
    for r in rows:
        k = (r["house_id"], r["source"], r["raw_key"], r["variant"], r["metric"])
        ts = store.observed_ts(r["grain"], r["observed"])
        if k not in latest or ts > latest[k][0] or (ts == latest[k][0] and r["grain"] != "day"):
            latest[k] = (ts, r)
    groups: dict = {}
    for (hid, src, raw, variant, metric), (ts, r) in latest.items():
        hg = groups.setdefault(hid, {"house": r["label"], "scope": r["scope"], "certain": bool(r["certain"]),
                                     "sources": {}})
        sg = hg["sources"].setdefault((src, raw, variant), {"source": src, "key": raw, "how": r["how"],
                                                            "variant": variant or None, "values": {}})
        sg["values"][metric] = {**_value(metric, r["value"]), "at": when(r["grain"], r["observed"]),
                                "grain": r["grain"], "age_hours": _age_hours(ts), "field": r["field"]}
    out_houses = []
    picks = []
    order = sorted(groups.values(), key=lambda g: (not g["certain"], g["scope"] != "house", g["house"]))
    for g in order:
        g["sources"] = list(g["sources"].values())
        out_houses.append(g)
        if g["certain"] and g["scope"] == "house":
            best = None
            for s in g["sources"]:
                v = s["values"].get("min_buyout")
                if v and not s["variant"] and (best is None or v["age_hours"] < best[1]["age_hours"]):
                    best = (s, v)
            if best:
                s, v = best
                picks.append({"house": g["house"], "min_buyout": {"value": v["value"], "gold": v["gold"]},
                              "source": s["source"], "at": v["at"],
                              "why": "the newest lowest buyout stored for this house"})
    shown, cut = cap_rows(out_houses, HOUSE_ROWS, full)
    used = {s["source"] for g in out_houses for s in g["sources"]}
    if any(not g["certain"] for g in out_houses):
        notes.append(UNCERTAIN_NOTE)
    if FEED in used:
        notes.append("naowh_feed is Naowh's shipped copy of Blizzard's auction data at the addon's "
                     "release, not the user's scan; its time is the oldest house's.")
    if _evidence(used) == "source-read":
        notes.append("auctionator, aux and tsm formats are source-read: no saved file of theirs was "
                     "measured, so check a surprising value in game.")
    notes += [SAVE_NOTE, COPPER_NOTE, MEANING_NOTE]
    data = {"item": _quality(info), "pick": picks, "houses": shown}
    return envelope(data, source=SOURCE, verified=_evidence(used), truncated=cut, notes=notes)


def history_envelope(ctx, item, house: str = "", days: int = 30, metric: str = "",
                     source: str = "", full: bool = False) -> dict:
    try:
        root = _root(ctx)
    except store.StoreError as exc:
        return _err(str(exc))
    if metric and metric not in METRICS:
        return _err(f"unknown metric {metric!r}; metrics: {', '.join(METRICS)}")
    notes, _ = _sync(ctx)
    iid, info, err = _item(ctx, item)
    if err:
        return err
    days = max(1, int(days or 30))
    since = int(time.time()) - days * SECONDS_PER_DAY
    with store.connect(root) as conn:
        h, err = _house_arg(conn, house)
        if err:
            return err
        rows = store.item_rows(conn, iid, h["id"] if h else None, source or None, since_ts=since)
    series: dict = {}
    for r in rows:
        if metric and r["metric"] != metric:
            continue
        k = (r["label"], bool(r["certain"]), r["source"], r["raw_key"], r["variant"], r["metric"],
             "day" if r["grain"] == "day" else "scan")
        d = store.day_of(r["grain"], r["observed"])
        pts = series.setdefault(k, {})
        prev = pts.get(d)
        if prev is None or (r["metric"] == "min_buyout" and r["value"] < prev[1]) or \
                (r["metric"] != "min_buyout" and r["observed"] >= prev[0]):
            pts[d] = (r["observed"], r["value"])
    out = []
    cut = False
    for (label, certain, src, raw, variant, m, grain), pts in sorted(
            series.items(), key=lambda kv: (not kv[0][1], kv[0])):
        points = [[when("day", d), _value(m, v)["value"]] for d, (_, v) in sorted(pts.items())]
        if not full and len(points) > HISTORY_POINTS:
            points, cut = points[-HISTORY_POINTS:], True
        out.append({"house": label, "certain": certain, "source": src, "key": raw,
                    "variant": variant or None, "metric": m, "from": grain, "points": points})
    shown, c2 = cap_rows(out, 40, full)
    notes += ["One point per day: a day's lowest for min_buyout, its last value otherwise. from=day is "
              "the addon's own daily record; from=scan is its scans, grouped by day. Dates are UTC days "
              "for naowh and tsm, the player's local calendar days for auctionator and aux.",
              SAVE_NOTE, COPPER_NOTE]
    if not out:
        notes.append(f"No stored values for this item in the last {days} day(s).")
    return envelope({"item": _quality(info), "days": days, "series": shown}, source=SOURCE,
                    verified=_evidence({s["source"] for s in out}), truncated=cut or c2, notes=notes)


def _default_house(conn):
    own = [s.name for s in SOURCES if s.own_scan]
    marks = ",".join("?" * len(own))
    return conn.execute(
        f"SELECT h.*, max(CASE WHEN p.grain='day' THEN p.observed*86400 ELSE p.observed END) AS newest "
        f"FROM house h JOIN alias a ON a.house_id=h.id JOIN price p ON p.alias_id=a.id "
        f"WHERE h.scope='house' AND h.certain=1 AND a.source IN ({marks}) "
        f"GROUP BY h.id ORDER BY newest DESC LIMIT 1", own).fetchone()


def movers_envelope(ctx, house: str = "", days: int = 7, source: str = "", metric: str = "",
                    direction: str = "both", min_price: int = 10000, min_quality: int = 1,
                    min_auctions: int = 3, limit: int = MOVER_ROWS, full: bool = False) -> dict:
    try:
        root = _root(ctx)
    except store.StoreError as exc:
        return _err(str(exc))
    if direction not in ("both", "rose", "dropped"):
        return _err("direction must be both, rose or dropped")
    if source and (source not in SERIES):
        return _err(f"market_movers compares daily series of {', '.join(SERIES)}; {source!r} keeps no "
                    "history" if source in BY_NAME else f"unknown source {source!r}")
    if metric and metric not in METRICS:
        return _err(f"unknown metric {metric!r}; metrics: {', '.join(METRICS)}")
    notes, _ = _sync(ctx)
    days = max(1, int(days or 7))
    with store.connect(root) as conn:
        h, err = _house_arg(conn, house)
        if err:
            return err
        if h is None:
            h = _default_house(conn)
            if h is None:
                return _err("no auction house with the user's own scans is stored yet",
                            "Call market_houses: it lists what was found and which keys are uncertain.")
            notes.append(f"house: {h['label']} (the house with the newest own scan; pass house= for another)")
        today = int(time.time()) // SECONDS_PER_DAY
        counts = {(r["source"], r["metric"]): r["days"] for r in store.source_days(conn, h["id"], today - days - 14)}
        if source:
            src = source
        else:
            ranked = sorted(((counts.get((s, m), 0), s) for s, m in SERIES.items()), reverse=True)
            src = ranked[0][1] if ranked and ranked[0][0] else None
        if src is None:
            return _err(f"no daily price history stored for {h['label']}",
                        "History comes from the addons' own daily records; call market_houses to see "
                        "which sources were read.")
        m = metric or SERIES[src]
        series = store.house_series(conn, h["id"], src, m, today - days - 14)
        listed = store.house_series(conn, h["id"], src, "auctions", today - days - 14) if m != "auctions" else {}
    if not series:
        return _err(f"no {m} values from {src} for {h['label']}")
    latest = max(max(d) for d in series.values())
    rows, thin = [], 0
    for iid, pts in series.items():
        now_day = max(pts)
        if now_day < latest - 1:
            continue
        before = [d for d in pts if d <= now_day - days]
        if not before:
            thin += 1
            continue
        then_day = max(before)
        then_v, now_v = pts[then_day], pts[now_day]
        if not then_v:
            continue
        if m not in COUNT_METRICS and min(then_v, now_v) < min_price:
            continue
        n_list = listed.get(iid, {}).get(now_day)
        if min_auctions and listed and (n_list or 0) < min_auctions:
            continue
        pct = (now_v - then_v) / then_v * 100
        if (direction == "rose" and pct <= 0) or (direction == "dropped" and pct >= 0):
            continue
        rows.append((iid, then_day, then_v, now_day, now_v, pct, n_list))
    idb = items.for_config(_cfg(ctx))
    info = idb.info([r[0] for r in rows]) if rows else {}
    if idb.ok and min_quality:
        rows = [r for r in rows if info.get(r[0], {}).get("quality") is None
                or info[r[0]]["quality"] >= min_quality]
    key = {"rose": lambda r: -r[5], "dropped": lambda r: r[5], "both": lambda r: -abs(r[5])}[direction]
    rows.sort(key=key)
    total = len(rows)
    limit = max(1, int(limit or MOVER_ROWS))
    if not full:
        rows = rows[:limit]
    out = []
    for iid, td, tv, nd, nv, pct, n_list in rows:
        e = {"id": iid, **_quality(info.get(iid, {})),
             "then": {"date": when("day", td), **_value(m, tv)},
             "now": {"date": when("day", nd), **_value(m, nv)},
             "change_pct": round(pct, 1)}
        if n_list is not None:
            e["auctions_now"] = int(n_list)
        out.append(e)
    notes.append(f"Compared {src} {m} per day: each item's latest day against its newest day at least "
                 f"{days} day(s) earlier. {thin} item(s) had no value that far back.")
    if src == "naowh":
        notes.append("Naowh's daily medians come from the user's fast scans, or from the release's "
                     "prices on days the release was newer than the scan.")
    notes.append("A big change on few auctions is often one listing, not a market move: check "
                 "auctions_now.")
    if not idb.ok:
        notes.append(f"No extracted build, so no names and no quality filter ({idb.error}).")
    notes += [SAVE_NOTE]
    data = {"house": h["label"], "source": src, "metric": m, "days": days, "direction": direction,
            "total": total, "movers": out}
    return envelope(data, source=SOURCE, verified=_evidence({src}), truncated=total > len(out),
                    notes=notes)


def register(host):
    ctx = host.context

    @host.tool("market_houses", title="Auction houses and price sources", description=(
        "The auction houses the user's auction addons saved prices for, each addon key that maps to "
        "one (how: auto, matched by prices, or set by the user), and every source with the files "
        "found, when each was read and any read error. certain=false marks a key that cannot name "
        "one house. Reads changed addon files first."))
    def market_houses(full: bool = False) -> dict:
        return houses_envelope(ctx, full)

    @host.tool("market_price", title="An item's auction prices", description=(
        "An item's latest stored auction values per house and source (Naowh's Market and its shipped "
        "feed, Auctionator, aux, TSM's app data): lowest buyout, median, market value, auctions "
        "listed, each with its time and age, plus the vendor sell price and a pick per house (the "
        "newest lowest buyout). item: an item ID or name. house: a house label from market_houses. "
        "source: one source only. Copper per unit. Reads changed addon files first."))
    def market_price(item: str, house: str = "", source: str = "", full: bool = False) -> dict:
        return price_envelope(ctx, item, house, source, full)

    @host.tool("market_history", title="An item's daily auction prices", description=(
        "One value per day for an item over the last `days` days (default 30), per house, source and "
        "metric (min_buyout, median, market, day_value, auctions, quantity, ...). metric= and source= "
        "narrow it. Reads changed addon files first."))
    def market_history(item: str, house: str = "", days: int = 30, metric: str = "",
                       source: str = "", full: bool = False) -> dict:
        return history_envelope(ctx, item, house, days, metric, source, full)

    @host.tool("market_movers", title="Items whose price moved most", description=(
        "Items whose daily price changed most in one house over `days` days (default 7), from one "
        "source's own daily series (naowh median, auctionator min_buyout, aux day_value, tsm market; "
        "the source with the most days by default). direction: both|rose|dropped. Filters: "
        "min_price (copper, both ends, default 10000 = 1g), min_quality (0 Poor .. 5 Legendary, "
        "default 1), min_auctions (auctions listed on the latest day, default 3, where the source "
        "counts them). limit: rows (default 20). Reads changed addon files first."))
    def market_movers(house: str = "", days: int = 7, source: str = "", metric: str = "",
                      direction: str = "both", min_price: int = 10000, min_quality: int = 1,
                      min_auctions: int = 3, limit: int = MOVER_ROWS, full: bool = False) -> dict:
        return movers_envelope(ctx, house, days, source, metric, direction, min_price, min_quality,
                               min_auctions, limit, full)


# --- CLI ----------------------------------------------------------------------------


def add_cli(sub, ctx):
    p = sub.add_parser("market", help="auction prices from your auction addons' saved data")
    s = p.add_subparsers(dest="market_cmd", required=True)
    q = s.add_parser("sync", help="read the addon files that changed (all with --force)")
    q.add_argument("--source", choices=list(BY_NAME))
    q.add_argument("--force", action="store_true")
    q = s.add_parser("houses", help="houses, addon keys and sources")
    q.add_argument("--json", action="store_true")
    q = s.add_parser("alias", help="point an addon's key at a house (HOUSE 'reset' undoes it)")
    q.add_argument("source", choices=list(BY_NAME))
    q.add_argument("key", help="the addon's key, as scryer market houses lists it")
    q.add_argument("house", help="a house label, '<realm>-<faction>' for a new one, or reset")
    q = s.add_parser("price", help="an item's latest prices")
    q.add_argument("item", nargs="+")
    q.add_argument("--house", default="")
    q.add_argument("--source", default="")
    q = s.add_parser("history", help="an item's daily prices")
    q.add_argument("item", nargs="+")
    q.add_argument("--house", default="")
    q.add_argument("--days", type=int, default=30)
    q.add_argument("--metric", default="")
    q.add_argument("--source", default="")
    q = s.add_parser("movers", help="items whose price moved most")
    q.add_argument("--house", default="")
    q.add_argument("--days", type=int, default=7)
    q.add_argument("--source", default="")
    q.add_argument("--metric", default="")
    q.add_argument("--direction", default="both", choices=("both", "rose", "dropped"))
    q.add_argument("--min-price", type=int, default=10000)
    q.add_argument("--min-quality", type=int, default=1)
    q.add_argument("--min-auctions", type=int, default=3)
    q.add_argument("--limit", type=int, default=MOVER_ROWS)
    p.set_defaults(_handler=_cli)


def _print(obj) -> None:
    sys.stdout.buffer.write(json.dumps(obj, indent=1, ensure_ascii=False).encode("utf-8") + b"\n")


def _cli(args, ctx) -> int:
    try:
        return _run(args, ctx)
    except store.StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _run(args, ctx) -> int:
    c = args.market_cmd
    if c == "sync":
        rep = ingest.sync(_cfg(ctx), _root(ctx), only=args.source, force=args.force)
        print(f"client: {rep.client or 'not found'} (region {rep.region or 'unknown'})")
        for r in rep.read:
            print(f"read {r['source']}: {r['file']} ({r['houses']} key(s), {r['rows']} rows)")
            for n in r.get("notes", []):
                print(f"  note: {n}")
        for f in rep.failed:
            print(f"FAILED {f['source']}: {f['file']}: {f['error']}")
        for m in rep.matched:
            print(f"matched feed house {m['feed_key']} to {m['house']} ({m['items_agreeing']} items agree)")
        print(f"{len(rep.unchanged)} file(s) unchanged; {rep.seconds:.1f}s; store {store.path(_root(ctx))}")
        return 1 if rep.failed else 0
    if c == "houses":
        out = houses_envelope(ctx, full=True)
        if args.json or "error" in out["data"]:
            _print(out)
            return 0 if "error" not in out["data"] else 1
        for h in out["data"]["houses"]:
            flag = "" if h["certain"] else "  [uncertain]"
            print(f"{h['house']} ({h['scope']}){flag}")
            for k in h["keys"]:
                print(f"    {k['source']:<12} {k['key']!r:<40} {k['how']:<8} {k['items']} items, newest "
                      f"{k['newest']}" + (f"  - {k['note']}" if k["note"] else ""))
        for s in out["data"]["sources"]:
            files = s["files"] if isinstance(s["files"], list) else []
            print(f"source {s['source']} ({s['format']}): " + (", ".join(
                f"{Path(f['file']).name}" + (f" ERROR {f['error']}" if f.get("error") else "")
                for f in files) or "no file found"))
        return 0
    if c == "alias":
        with store.connect(_root(ctx)) as conn:
            row = store.set_alias(conn, args.source, args.key, args.house)
            label = conn.execute("SELECT label FROM house WHERE id=?", (row["house_id"],)).fetchone()[0]
        print(f"{args.source} {args.key!r} -> {label} ({row['how']})")
        return 0
    if c == "price":
        out = price_envelope(ctx, " ".join(args.item), args.house, args.source, full=True)
    elif c == "history":
        out = history_envelope(ctx, " ".join(args.item), args.house, args.days, args.metric,
                               args.source, full=True)
    elif c == "movers":
        out = movers_envelope(ctx, args.house, args.days, args.source, args.metric, args.direction,
                              args.min_price, args.min_quality, args.min_auctions, args.limit)
    else:
        return 2
    _print(out)
    return 1 if isinstance(out.get("data"), dict) and "error" in out["data"] else 0
