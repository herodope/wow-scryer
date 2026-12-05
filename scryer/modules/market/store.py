"""The market store: data_root/market/market.sqlite.

    snapshot  one read of one file: source, path, mtime, size, sha256, rows, error
    house     an auction house (scope 'house': realm and faction) or a region
              (scope 'region'); certain = 0 for a key that cannot name one house
    alias     an addon's own key for a house: (source, raw_key) -> house_id.
              home_house_id is the house the key itself names; house_id is
              where it points now (how: auto | matched | user)
    price     one value: alias, item, variant, metric, grain, observed, value,
              field (the addon's own name for it). Primary key without the
              value, so reading the same file twice adds nothing and a later
              read of the same day replaces that day's value.

Only price tables are stored: no character names, gold, sales or other saved
data.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

from scryer.modules.market.sources.common import SECONDS_PER_DAY, Batch, HouseKey

SCHEMA_VERSION = 1
FILE = Path("market") / "market.sqlite"
MATCH_MIN = 20          # Naowh's own threshold: items whose prices agree
MATCH_SPREAD = 0.01     # within 1%

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS snapshot(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, path TEXT NOT NULL, mtime REAL, size INTEGER,
  sha256 TEXT, read_at TEXT NOT NULL, rows INTEGER, notes TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS snapshot_path ON snapshot(source, path);
CREATE TABLE IF NOT EXISTS house(
  id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE, scope TEXT NOT NULL, region TEXT,
  realm TEXT, faction TEXT, certain INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS alias(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, raw_key TEXT NOT NULL,
  house_id INTEGER NOT NULL REFERENCES house(id), home_house_id INTEGER NOT NULL REFERENCES house(id),
  how TEXT NOT NULL, note TEXT, UNIQUE(source, raw_key));
CREATE TABLE IF NOT EXISTS price(
  alias_id INTEGER NOT NULL, item_id INTEGER NOT NULL, variant TEXT NOT NULL, metric TEXT NOT NULL,
  grain TEXT NOT NULL, observed INTEGER NOT NULL, value REAL NOT NULL, field TEXT,
  snapshot_id INTEGER, PRIMARY KEY(alias_id, item_id, variant, metric, grain, observed))
  WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS price_item ON price(item_id);
"""


class StoreError(Exception):
    pass


def path(root: Path) -> Path:
    return Path(root) / FILE


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def connect(root: Path, create: bool = True) -> Iterator[sqlite3.Connection]:
    p = path(root)
    if not p.is_file():
        if not create:
            yield None
            return
        p.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(p, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        v = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        if v is None:
            conn.execute("INSERT INTO meta VALUES('schema', ?)", (str(SCHEMA_VERSION),))
        elif int(v[0]) != SCHEMA_VERSION:
            raise StoreError(f"{p} has schema {v[0]}; this Scryer reads {SCHEMA_VERSION}. "
                             "Delete the file and run scryer market sync to rebuild it.")
        with conn:
            yield conn


def observed_ts(grain: str, observed: int) -> int:
    """A comparable UTC time: the start of a day for day rows."""
    return observed * SECONDS_PER_DAY if grain == "day" else observed


def day_of(grain: str, observed: int) -> int:
    return observed if grain == "day" else observed // SECONDS_PER_DAY


# --- snapshots ------------------------------------------------------------------


def last_snapshot(conn, source: str, file: Path) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM snapshot WHERE source=? AND path=? ORDER BY id DESC LIMIT 1",
                        (source, str(file))).fetchone()


def add_snapshot(conn, source: str, file: Path, mtime: float, size: int, sha: str | None,
                 rows: int | None, notes: Iterable[str] = (), error: str | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO snapshot(source, path, mtime, size, sha256, read_at, rows, notes, error) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (source, str(file), mtime, size, sha, now_iso(), rows, "\n".join(notes) or None, error))
    return cur.lastrowid


def touch_snapshot(conn, snap_id: int, mtime: float, size: int) -> None:
    conn.execute("UPDATE snapshot SET mtime=?, size=? WHERE id=?", (mtime, size, snap_id))


# --- houses and aliases ---------------------------------------------------------


def house_label(source: str, key: HouseKey) -> str:
    if key.certain and key.scope == "house":
        return f"{key.realm}-{key.faction}"
    if key.certain and key.scope == "region":
        return f"Region {key.region}" + (f" {key.faction}" if key.faction else "")
    return f"{source}:{key.raw}"


def _house(conn, label: str, scope: str, region, realm, faction, certain: bool) -> int:
    row = conn.execute("SELECT id, region FROM house WHERE label=?", (label,)).fetchone()
    if row:
        if region and not row["region"]:
            conn.execute("UPDATE house SET region=? WHERE id=?", (region, row["id"]))
        return row["id"]
    return conn.execute("INSERT INTO house(label, scope, region, realm, faction, certain) "
                        "VALUES (?,?,?,?,?,?)",
                        (label, scope, region, realm, faction, int(certain))).lastrowid


def home_house(conn, source: str, key: HouseKey) -> int:
    label = house_label(source, key)
    return _house(conn, label, key.scope, key.region, key.realm, key.faction, key.certain)


def ensure_alias(conn, source: str, key: HouseKey) -> int:
    row = conn.execute("SELECT id FROM alias WHERE source=? AND raw_key=?", (source, key.raw)).fetchone()
    home = home_house(conn, source, key)
    if row:
        conn.execute("UPDATE alias SET home_house_id=?, note=? WHERE id=?", (home, key.note or None, row["id"]))
        conn.execute("UPDATE alias SET house_id=? WHERE id=? AND how='auto'", (home, row["id"]))
        return row["id"]
    return conn.execute("INSERT INTO alias(source, raw_key, house_id, home_house_id, how, note) "
                        "VALUES (?,?,?,?, 'auto', ?)",
                        (source, key.raw, home, home, key.note or None)).lastrowid


def set_alias(conn, source: str, raw_key: str, target: str) -> sqlite3.Row:
    """Point an addon's key at a house, by label ("Realm-Faction" creates it).
    target 'reset' points it back at the house its key names."""
    row = conn.execute("SELECT * FROM alias WHERE source=? AND raw_key=?", (source, raw_key)).fetchone()
    if row is None:
        known = [f"{r['source']} {r['raw_key']!r}" for r in conn.execute(
            "SELECT source, raw_key FROM alias ORDER BY source, raw_key")]
        raise StoreError(f"no key {raw_key!r} from {source}. Known keys: {', '.join(known) or 'none'}")
    if target.strip().lower() == "reset":
        conn.execute("UPDATE alias SET house_id=home_house_id, how='auto' WHERE id=?", (row["id"],))
    else:
        h = conn.execute("SELECT id FROM house WHERE label=?", (target,)).fetchone()
        if h is None:
            realm, _, faction = target.rpartition("-")
            if not realm or faction not in ("Alliance", "Horde", "Blackwater"):
                raise StoreError(f"no house {target!r}; name an existing house (scryer market houses) "
                                 "or a new one as '<realm>-<Alliance|Horde|Blackwater>'")
            hid = _house(conn, target, "house", None, realm, faction, True)
        else:
            hid = h["id"]
        conn.execute("UPDATE alias SET house_id=?, how='user' WHERE id=?", (hid, row["id"]))
    return conn.execute("SELECT * FROM alias WHERE id=?", (row["id"],)).fetchone()


# --- writing a batch -------------------------------------------------------------


def write_batch(conn, batch: Batch, snap_id: int) -> int:
    aliases = {raw: ensure_alias(conn, batch.source, key) for raw, key in batch.houses.items()}
    if batch.latest_only:
        conn.execute("DELETE FROM price WHERE alias_id IN (SELECT id FROM alias WHERE source=?)",
                     (batch.source,))
    missing = {r[0] for r in batch.rows} - set(aliases)
    for raw in missing:
        aliases[raw] = ensure_alias(conn, batch.source, HouseKey(raw, note="key without house details"))
    conn.executemany(
        "INSERT OR REPLACE INTO price(alias_id, item_id, variant, metric, grain, observed, value, field, "
        "snapshot_id) VALUES (?,?,?,?,?,?,?,?,?)",
        ((aliases[r[0]], r[1], r[2], r[3], r[4], r[5], r[6], r[7], snap_id) for r in batch.rows))
    return len(batch.rows)


# --- matching feed houses to the player's own ----------------------------------


def match_feed(conn, feed_source: str, own_sources: Iterable[str]) -> list[dict]:
    """Point each of the player's houses at the feed house whose lowest prices
    agree with the player's own latest scan on the most items (at least
    MATCH_MIN within MATCH_SPREAD), as Naowh does in game. A user alias is
    never changed."""
    own_sources = list(own_sources)
    conn.execute("UPDATE alias SET house_id=home_house_id, how='auto' WHERE source=? AND how='matched'",
                 (feed_source,))
    feeds = conn.execute(
        "SELECT a.id, a.raw_key, h.faction FROM alias a JOIN house h ON h.id=a.home_house_id "
        "WHERE a.source=? AND a.how='auto' AND h.scope='house'", (feed_source,)).fetchall()
    if not feeds or not own_sources:
        return []
    marks = ",".join("?" * len(own_sources))
    houses = conn.execute(
        f"SELECT DISTINCT h.id, h.label, h.faction FROM house h JOIN alias a ON a.house_id=h.id "
        f"WHERE h.scope='house' AND h.certain=1 AND a.source IN ({marks})", own_sources).fetchall()
    out = []
    taken: set[int] = set()
    for h in houses:
        own = conn.execute(
            f"SELECT p.item_id, p.value, max(p.observed) FROM price p JOIN alias a ON a.id=p.alias_id "
            f"WHERE a.house_id=? AND a.source IN ({marks}) AND p.metric='min_buyout' AND p.grain='scan' "
            f"AND p.variant='' GROUP BY p.item_id", (h["id"], *own_sources)).fetchall()
        mine = {r[0]: r[1] for r in own if r[1]}
        if len(mine) < MATCH_MIN:
            continue
        scores = []
        for f in feeds:
            if f["faction"] != h["faction"] or f["id"] in taken:
                continue
            n = 0
            for iid, value in conn.execute(
                    "SELECT item_id, value FROM price WHERE alias_id=? AND metric='min_buyout' "
                    "AND variant=''", (f["id"],)):
                mv = mine.get(iid)
                if mv is not None and abs(value - mv) <= mv * MATCH_SPREAD:
                    n += 1
            scores.append((n, f))
        scores.sort(key=lambda s: -s[0])
        if not scores or scores[0][0] < MATCH_MIN or (len(scores) > 1 and scores[1][0] == scores[0][0]):
            continue
        n, f = scores[0]
        taken.add(f["id"])
        conn.execute("UPDATE alias SET house_id=?, how='matched', note=? WHERE id=?",
                     (h["id"], f"matched by prices: {n} items within {MATCH_SPREAD:.0%} of your "
                      f"scan of {h['label']}", f["id"]))
        out.append({"feed_key": f["raw_key"], "house": h["label"], "items_agreeing": n})
    return out


# --- reading ---------------------------------------------------------------------


def houses(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT h.*, a.id AS alias_id, a.source, a.raw_key, a.how, a.note, "
        "(SELECT count(DISTINCT item_id) FROM price p WHERE p.alias_id=a.id) AS items, "
        "(SELECT max(CASE WHEN grain='day' THEN observed*86400 ELSE observed END) FROM price p "
        " WHERE p.alias_id=a.id) AS newest "
        "FROM house h JOIN alias a ON a.house_id=h.id ORDER BY h.scope, h.certain DESC, h.label, a.source")
    out: dict[int, dict] = {}
    for r in rows:
        h = out.setdefault(r["id"], {"house": r["label"], "scope": r["scope"], "certain": bool(r["certain"]),
                                     "region": r["region"], "realm": r["realm"], "faction": r["faction"],
                                     "keys": []})
        h["keys"].append({"source": r["source"], "key": r["raw_key"], "how": r["how"],
                          "note": r["note"], "items": r["items"], "newest": r["newest"]})
    return list(out.values())


def find_house(conn, label: str) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM house WHERE label=?", (label,)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM house WHERE label=? COLLATE NOCASE", (label,)).fetchone()
    return row


def item_rows(conn, item_id: int, house_id: int | None = None, source: str | None = None,
              since_ts: int | None = None) -> list[sqlite3.Row]:
    sql = ("SELECT p.*, a.source, a.raw_key, a.how, h.id AS house_id, h.label, h.scope, h.certain "
           "FROM price p JOIN alias a ON a.id=p.alias_id JOIN house h ON h.id=a.house_id "
           "WHERE p.item_id=?")
    args: list = [item_id]
    if house_id is not None:
        sql += " AND h.id=?"
        args.append(house_id)
    if source:
        sql += " AND a.source=?"
        args.append(source)
    if since_ts is not None:
        sql += " AND (CASE WHEN p.grain='day' THEN p.observed*86400 ELSE p.observed END) >= ?"
        args.append(since_ts)
    return conn.execute(sql, args).fetchall()


def house_series(conn, house_id: int, source: str, metric: str, since_day: int) -> dict[int, dict[int, float]]:
    """{item: {day: value}} of the base items of one source in one house.
    The source's daily rows when it has any for this metric, else its scan
    rows; a day with several scan values keeps the lowest for min_buyout,
    else the latest."""
    has_day = conn.execute(
        "SELECT 1 FROM price p JOIN alias a ON a.id=p.alias_id WHERE a.house_id=? AND a.source=? "
        "AND p.metric=? AND p.grain='day' LIMIT 1", (house_id, source, metric)).fetchone()
    grain_sql = "p.grain='day'" if has_day else "p.grain!='day'"
    rows = conn.execute(
        "SELECT p.item_id, p.grain, p.observed, p.value FROM price p JOIN alias a ON a.id=p.alias_id "
        f"WHERE a.house_id=? AND a.source=? AND p.metric=? AND p.variant='' AND {grain_sql} AND "
        "(CASE WHEN p.grain='day' THEN p.observed ELSE p.observed/86400 END) >= ? "
        "ORDER BY p.observed", (house_id, source, metric, since_day))
    out: dict[int, dict[int, float]] = {}
    for iid, grain, observed, value in rows:
        d = day_of(grain, observed)
        days = out.setdefault(iid, {})
        if metric == "min_buyout" and d in days:
            days[d] = min(days[d], value)
        else:
            days[d] = value
    return out


def source_days(conn, house_id: int, since_day: int) -> list[sqlite3.Row]:
    """Per source and metric: distinct days with data in the house since since_day."""
    return conn.execute(
        "SELECT a.source, p.metric, count(DISTINCT CASE WHEN p.grain='day' THEN p.observed "
        "ELSE p.observed/86400 END) AS days FROM price p JOIN alias a ON a.id=p.alias_id "
        "WHERE a.house_id=? AND (CASE WHEN p.grain='day' THEN p.observed ELSE p.observed/86400 END) >= ? "
        "GROUP BY a.source, p.metric", (house_id, since_day)).fetchall()


def snapshots(conn) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT s.* FROM snapshot s JOIN (SELECT source, path, max(id) AS id FROM snapshot "
        "GROUP BY source, path) last ON last.id=s.id ORDER BY s.source, s.path").fetchall()
