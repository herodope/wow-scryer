"""Rebuild the API index tables from the user's UI dump with the sandboxed
index_build and compare them with the shipped api.db.

    python -m tests.eval.check_index

The dump is <data_root>/ui-source/<build>/, for the build in the shipped
index's index_build stamp; only a shipped index built from a WTL dump
(ui_source = wtl) can be compared. Compares the tables index_build writes
(api, secret_flags, secret_predicates) row for row. Needs lupa. The rebuild
goes to a temporary folder; nothing in data_root or the repo is written.

Exit 0 when identical, 1 on a difference, 2 when the check cannot run.
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

from scryer.core import config as config_mod
from scryer.modules.api import index_build, paths, ui_dump
from scryer.modules.api.rebuild import read_stamps

TABLES = ("api", "secret_flags", "secret_predicates")


def _rows(db: Path, table: str, cols: list[str]) -> list[str]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        quoted = ", ".join(f'"{c}"' for c in cols)
        return sorted(map(repr, con.execute(f'SELECT {quoted} FROM "{table}"')))
    finally:
        con.close()


def _cols(db: Path, table: str) -> list[str]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
    finally:
        con.close()


def main() -> int:
    try:
        cfg = config_mod.load()
    except config_mod.ConfigError as exc:
        print(f"scryer.toml: {exc}", file=sys.stderr)
        return 2
    stamps = read_stamps(paths.API_DB)
    build = stamps.get("index_build")
    if stamps.get("ui_source") != "wtl" or not build:
        print(f"shipped index was not built from a WTL dump ({stamps}); nothing to compare")
        return 2
    docs = paths.ui_source(cfg.data_root, build) / "Interface" / "AddOns" / ui_dump.DOCS_DIR
    if not docs.is_dir():
        print(f"no UI dump for {build}: {docs} (scryer api dump --build {build})")
        return 2
    try:
        import lupa  # noqa: F401
    except ImportError:
        print("lupa is not installed (python -m pip install lupa)")
        return 2

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "api.db"
        stats = index_build.build(docs, db)
        print(f"rebuilt {build}: {stats['records']} records, {stats['n_errors']} errors")
        failed = stats["n_errors"] > 0
        for table in TABLES:
            cols = _cols(paths.API_DB, table)
            if _cols(db, table) != cols:
                print(f"{table}: columns differ")
                failed = True
                continue
            new, old = _rows(db, table, cols), _rows(paths.API_DB, table, cols)
            diff = len(set(new) ^ set(old))
            print(f"{table}: rebuilt {len(new)}, shipped {len(old)}, "
                  + ("identical" if new == old else f"{diff} rows differ"))
            failed |= new != old
    return 1 if failed else 0


if __name__ == "__main__":
    from tests import restore_user_env
    restore_user_env()
    sys.exit(main())
