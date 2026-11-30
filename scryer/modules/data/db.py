"""Read-only access to one build's wow.db, opened per call.

Read-only is enforced by SQLite, not by reading the SQL: the file is opened
with a `file:...?mode=ro` URI, so a write fails inside the driver whatever the
statement looks like. ATTACH and DETACH are denied by the authorizer, so a
query cannot bring in a second, writable database.

No handle is held between calls. build_db.py replaces wow.db
during scryer sync, and Windows refuses to replace a file another process has open.

limit_query() bounds a caller-written statement: it is interrupted after a
time limit (SQLite's progress handler), and no single string or blob may
exceed MAX_VALUE_BYTES, so a runaway recursive CTE or a huge zeroblob() ends
with an error instead of holding a worker thread and the file.
"""
from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from pathlib import Path

# A table or column name a tool takes from its caller. Names are joined into
# SQL and into CSV paths (out/<build>/db2/<table>.csv), so anything else is
# refused before use.
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def valid_name(name) -> bool:
    return isinstance(name, str) and bool(NAME.match(name))

QUERY_SECONDS = 30
MAX_VALUE_BYTES = 16 * 1024 * 1024
_PROGRESS_STEPS = 10_000        # VM instructions between deadline checks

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


def limit_query(conn, seconds: float | None = None) -> None:
    """From now on, interrupt any statement on conn that runs past `seconds`
    (default QUERY_SECONDS; sqlite3.OperationalError 'interrupted'), and cap
    value sizes."""
    deadline = time.monotonic() + (QUERY_SECONDS if seconds is None else seconds)
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, _PROGRESS_STEPS)
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)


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
