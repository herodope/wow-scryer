"""Read-only access to one build's wow.db, opened per call.

Read-only is enforced by SQLite, not by reading the SQL: the file is opened
with a `file:...?mode=ro` URI, so a write fails inside the driver whatever the
statement looks like. ATTACH and DETACH are denied by the authorizer, so a
query cannot bring in a second, writable database.

No handle is held between calls. build_db.py replaces wow.db
on patch day, and Windows refuses to replace a file another process has open.
"""
from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

# Row counts per (path, size, mtime): the unbounded-query guard needs them on
# every call, and the file only changes when build_db.py rewrites it.
_COUNTS: dict[tuple, dict[str, int]] = {}


def _deny_attach(action, *_a):
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def uri(path: Path) -> str:
    p = Path(path).resolve().as_posix()
    return "file:" + p.replace("?", "%3f").replace("#", "%23") + "?mode=ro"


@contextlib.contextmanager
def connect(path: Path):
    if not Path(path).is_file():
        raise FileNotFoundError(f"{path} not found")
    conn = sqlite3.connect(uri(path), uri=True)
    try:
        conn.set_authorizer(_deny_attach)
        yield conn
    finally:
        conn.close()


def _key(path: Path) -> tuple:
    st = Path(path).stat()
    return (str(Path(path).resolve()), st.st_size, st.st_mtime_ns)


def tables(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]


def _counts(path: Path) -> dict[str, int]:
    key = _key(path)
    if key not in _COUNTS:
        if len(_COUNTS) > 8:
            _COUNTS.clear()
        _COUNTS[key] = {}
    return _COUNTS[key]


def row_count(path: Path, conn, table: str) -> int:
    hit = _counts(path)
    if table not in hit:
        hit[table] = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    return hit[table]


def row_counts(path: Path, conn) -> dict[str, int]:
    """Every table's row count (counted once per file version)."""
    return {t: row_count(path, conn, t) for t in tables(conn)}


def columns(conn, table: str) -> list[tuple]:
    """(name, type) per column; empty when the table does not exist."""
    return [(r[1], r[2]) for r in conn.execute(f'PRAGMA table_info("{table}")')]


def indexed(conn, table: str) -> set[str]:
    out = set()
    for idx in conn.execute(f'PRAGMA index_list("{table}")').fetchall():
        for r in conn.execute(f'PRAGMA index_info("{idx[1]}")'):
            out.add(r[2])
    return out


def table_name(conn, name: str) -> str | None:
    """The table's stored spelling, matched case-insensitively."""
    r = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name = ? COLLATE NOCASE",
                     (name,)).fetchone()
    return r[0] if r else None
