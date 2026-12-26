"""Kept API answers: data_root/logs/cache.sqlite.

    entry   one answer: a hashed key, the report it is from, that report's
            revision, when it was read, when it expires (NULL: never)

The API documentation ("Caching Responses") says what may be kept and for how
long; the caller passes that as `ttl`. Answers from private reports are never
given to this store. The least recently used entries go when the store is over
its size cap (scryer.toml logs_cache_mb; 0 keeps nothing).

A report can be made private or deleted later, so its entries can be purged:
deleted bytes are overwritten, and a full purge deletes the file.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

FILE = Path("logs") / "cache.sqlite"
SCHEMA_VERSION = 1
BUSY_TIMEOUT = 10.0
DELETE_TRIES = 20           # another window may hold the file for a moment

SCHEMA = """
CREATE TABLE entry(
  key TEXT PRIMARY KEY, report TEXT, revision INTEGER, stored REAL NOT NULL, expires REAL,
  used REAL NOT NULL, bytes INTEGER NOT NULL, body BLOB NOT NULL)
"""


class CacheError(Exception):
    pass


@dataclass(frozen=True)
class Hit:
    value: Any
    stored: float


def key(host: str, query: str, variables: Mapping, revision: int | None = None,
        access: str = "client") -> str:
    """access: 'client' for public data, 'user' for a signed-in user's."""
    parts = [host, access, " ".join(query.split()), dict(variables), revision]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


class Cache:
    def __init__(self, data_root: Path, cap_mb: int):
        self.path = Path(data_root) / FILE
        self.cap = cap_mb * 1024 * 1024

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=BUSY_TIMEOUT)) as con:
                con.execute("PRAGMA auto_vacuum = FULL")        # before the first table
                con.execute("PRAGMA secure_delete = ON")
                with con:
                    con.execute("BEGIN IMMEDIATE")
                    version = con.execute("PRAGMA user_version").fetchone()[0]
                    if version == 0:
                        con.execute(SCHEMA)
                        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    elif version != SCHEMA_VERSION:
                        raise CacheError(f"{self.path} has schema {version}; this Scryer reads "
                                         f"{SCHEMA_VERSION}. Purge it (logs_cache_purge scope=all)")
                    yield con
        except (sqlite3.Error, OSError) as exc:
            raise CacheError(f"the cache {self.path} cannot be used: {exc}") from exc

    def get(self, k: str, now: float) -> Hit | None:
        if not self.path.is_file():
            return None
        with self._open() as con:
            r = con.execute("SELECT body, stored FROM entry WHERE key=? AND (expires IS NULL OR expires>?)",
                            (k, now)).fetchone()
            if r is None:
                return None
            con.execute("UPDATE entry SET used=? WHERE key=?", (now, k))
        try:
            return Hit(json.loads(zlib.decompress(r[0])), r[1])
        except (zlib.error, ValueError) as exc:
            raise CacheError(f"an entry of {self.path} cannot be read: {exc}") from exc

    def put(self, k: str, value: Any, now: float, *, report: str | None, revision: int | None,
            ttl: float | None) -> bool:
        """True when kept. ttl None: until the cap or a purge removes it.
        report None: the answer is not of one report."""
        body = zlib.compress(json.dumps(value, separators=(",", ":")).encode("utf-8"))
        if len(body) > self.cap:
            return False
        with self._open() as con:
            con.execute("DELETE FROM entry WHERE expires<=?", (now,))
            con.execute("INSERT OR REPLACE INTO entry VALUES (?,?,?,?,?,?,?,?)",
                        (k, report, revision, now, None if ttl is None else now + ttl, now,
                         len(body), body))
            over = con.execute("SELECT coalesce(sum(bytes), 0) FROM entry").fetchone()[0] - self.cap
            if over > 0:
                for old, size in con.execute("SELECT key, bytes FROM entry WHERE key!=? "
                                             "ORDER BY used, stored", (k,)).fetchall():
                    con.execute("DELETE FROM entry WHERE key=?", (old,))
                    over -= size
                    if over <= 0:
                        break
        return True

    def drop_report(self, report: str, keep_revision: int | None = None) -> int:
        """Deletes a report's entries, or those of its other revisions."""
        if not self.path.is_file():
            return 0
        with self._open() as con:
            if keep_revision is None:
                return con.execute("DELETE FROM entry WHERE report=?", (report,)).rowcount
            return con.execute("DELETE FROM entry WHERE report=? AND revision IS NOT ?",
                               (report, keep_revision)).rowcount

    def stats(self) -> dict:
        n = size = 0
        if self.path.is_file():
            with self._open() as con:
                n, size = con.execute("SELECT count(*), coalesce(sum(bytes), 0) FROM entry").fetchone()
        return {"entries": n, "bytes": size, "cap_bytes": self.cap}

    def purge_all(self) -> int:
        """Deletes the file; its size in bytes, 0 when there was none."""
        if not self.path.is_file():
            return 0
        size = self.path.stat().st_size
        for left in reversed(range(DELETE_TRIES)):
            try:
                self.path.unlink(missing_ok=True)
                return size
            except OSError as exc:
                if not left:
                    raise CacheError(f"{self.path} was not deleted: {exc}") from exc
                time.sleep(0.05)
        return size
