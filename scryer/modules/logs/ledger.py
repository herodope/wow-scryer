"""API points spent and what each query costs: data_root/logs/ledger.sqlite.

    reading  the last rate limit reading (one row), and when a refusal ends
    cost     per query shape: runs, the last and highest points it cost

The limit is per account and every Claude window runs its own server, so all
of them share this file. It holds numbers and hashes of query texts: no report
code, no variables, nothing an answer said.

A query is checked before it is sent. It is refused when the hour's points or
80 % of its database points are spent, and when its known cost is above 10 %
of the hourly limit and the caller did not allow that many points.
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator, Mapping

FILE = Path("logs") / "ledger.sqlite"
SCHEMA_VERSION = 1
BUSY_TIMEOUT = 10.0
MIN_COST = 1                # the least any query costs
DB_SHARE = 0.8              # of the database points: past this, those fields are refused
LARGE_SHARE = 0.1           # of the hourly points: a dearer query needs max_points

SCHEMA = """
CREATE TABLE reading(
  id INTEGER PRIMARY KEY CHECK (id = 1), taken REAL NOT NULL, resets REAL,
  point_limit REAL, spent REAL, db_limit REAL, db_spent REAL, blocked_until REAL);
CREATE TABLE cost(
  shape TEXT PRIMARY KEY, runs INTEGER NOT NULL, last REAL NOT NULL, highest REAL NOT NULL,
  db_highest REAL NOT NULL, at REAL NOT NULL);
"""


class LedgerError(Exception):
    pass


class Spent(LedgerError):
    """No points left for this query. resets is a UTC timestamp, or None."""

    def __init__(self, msg: str, resets: float | None):
        super().__init__(msg)
        self.resets = resets


class TooDear(LedgerError):
    """The query's known cost is above what the caller allowed."""

    def __init__(self, msg: str, estimate: float):
        super().__init__(msg)
        self.estimate = estimate


@dataclass(frozen=True)
class Reading:
    taken: float
    resets: float | None
    limit: float | None
    spent: float | None
    db_limit: float | None
    db_spent: float | None
    blocked_until: float | None


def number(v) -> float | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def shape(query: str) -> str:
    """The key of a query text. Values belong in its variables, which are left out."""
    return hashlib.sha256(" ".join(query.split()).encode("utf-8")).hexdigest()[:16]


def clock_time(ts: float | None) -> str | None:
    """`ts` as local time with its UTC offset."""
    return None if ts is None else datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _until(ts: float | None) -> str:
    return f"; the points reset at {clock_time(ts)}" if ts is not None else ""


class Ledger:
    def __init__(self, data_root: Path):
        self.path = Path(data_root) / FILE

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=BUSY_TIMEOUT)) as con:
                con.row_factory = sqlite3.Row
                with con:
                    con.execute("BEGIN IMMEDIATE")      # two first uses must not both create it
                    version = con.execute("PRAGMA user_version").fetchone()[0]
                    if version == 0:
                        for statement in SCHEMA.split(";"):
                            con.execute(statement)
                        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    elif version != SCHEMA_VERSION:
                        raise LedgerError(f"{self.path} has schema {version}; this Scryer reads "
                                          f"{SCHEMA_VERSION}. Delete the file: it is made again")
                    yield con
        except (sqlite3.Error, OSError) as exc:
            raise LedgerError(f"the point ledger {self.path} cannot be used: {exc}") from exc

    @staticmethod
    def _reading(con) -> Reading | None:
        r = con.execute("SELECT * FROM reading").fetchone()
        return r and Reading(r["taken"], r["resets"], r["point_limit"], r["spent"], r["db_limit"],
                             r["db_spent"], r["blocked_until"])

    def reading(self) -> Reading | None:
        if not self.path.is_file():
            return None
        with self._open() as con:
            return self._reading(con)

    def estimate(self, query: str) -> float | None:
        """The most this query text has cost, or None when it never ran."""
        with self._open() as con:
            r = con.execute("SELECT highest FROM cost WHERE shape=?", (shape(query),)).fetchone()
        return r and r["highest"]

    def check(self, query: str, now: float, *, database: bool = False,
              max_points: float | None = None) -> None:
        """Raises Spent or TooDear when `query` must not be sent now. database:
        it reads a field labelled [Database Points]."""
        with self._open() as con:
            r = self._reading(con)
            known = con.execute("SELECT highest, db_highest FROM cost WHERE shape=?",
                                (shape(query),)).fetchone()
        cost = known["highest"] if known else None
        if max_points is not None and cost is not None and cost > max_points:
            raise TooDear(f"this query has cost up to {cost:g} points, above max_points="
                          f"{max_points:g}", cost)
        if r is None:
            return
        if r.blocked_until is not None and now < r.blocked_until:
            raise Spent(f"Warcraft Logs refused a query for its rate limit{_until(r.blocked_until)}",
                        r.blocked_until)
        if max_points is None and cost is not None and r.limit and cost > LARGE_SHARE * r.limit:
            raise TooDear(f"this query has cost up to {cost:g} of the {r.limit:g} points an hour: "
                          f"pass max_points={cost:g} or more to run it", cost)
        if r.resets is None or now >= r.resets:
            return                                      # a new hour: nothing known is spent
        if r.limit is not None and r.spent is not None:
            need = max(cost or 0, MIN_COST)
            if r.spent + need > r.limit:
                raise Spent(f"{r.spent:g} of {r.limit:g} points are spent and this query needs "
                            f"about {need:g}{_until(r.resets)}", r.resets)
        if ((database or known and known["db_highest"] > 0) and r.db_limit is not None
                and r.db_spent is not None and r.db_spent >= DB_SHARE * r.db_limit):
            raise Spent(f"{r.db_spent:g} of {r.db_limit:g} database points are spent; Scryer stops "
                        f"at {DB_SHARE:.0%}{_until(r.resets)}", r.resets)

    def record(self, query: str, budget: Mapping, now: float) -> None:
        """Stores an answer's rate limit fields. pointsSpentThisHour counts the
        query that asks as MIN_COST whatever it costs, so the rest is added."""
        request = budget.get("currentRequest")
        request = request if isinstance(request, dict) else {}
        total, db = number(request.get("total")), number(request.get("database")) or 0
        spent, db_spent = (number(budget.get(k)) for k in ("pointsSpentThisHour",
                                                           "databasePointsSpentThisHour"))
        left = number(budget.get("pointsResetIn"))
        with self._open() as con:
            con.execute(
                "INSERT OR REPLACE INTO reading VALUES (1,?,?,?,?,?,?,NULL)",
                (now, None if left is None else now + left, number(budget.get("limitPerHour")),
                 None if spent is None else spent + max((total or 0) - MIN_COST, 0),
                 number(budget.get("databaseLimitPerHour")),
                 None if db_spent is None else db_spent + db))
            if total is not None:
                con.execute(
                    "INSERT INTO cost VALUES (?,1,?,?,?,?) ON CONFLICT(shape) DO UPDATE SET "
                    "runs=runs+1, last=excluded.last, highest=max(highest, excluded.highest), "
                    "db_highest=max(db_highest, excluded.db_highest), at=excluded.at",
                    (shape(query), total, total, db, now))

    def block(self, seconds: float, now: float) -> None:
        """Warcraft Logs answered 429: nothing is sent for this long."""
        with self._open() as con:
            con.execute("INSERT INTO reading(id, taken, blocked_until) VALUES (1,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET blocked_until=excluded.blocked_until",
                        (now, now + seconds))
