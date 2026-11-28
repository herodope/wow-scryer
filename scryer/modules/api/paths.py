"""Where the api module's files live.

Shipped with the repo (scryer/modules/api/):
    data/api.db             the API index, rebuilt by the maintainer each build
    data/known_globals.txt  hand-confirmed runtime globals with no other record
    references/*.md         code rules and the secret-value model

In the user's data_root:
    api.db                  a local rebuild; used instead of the shipped index
                            while its build stamp is newer
    ui-source/<build>/      the client's UI files, dumped through WTL
    cache/vscode-wow-api    Ketho/vscode-wow-api clone (supplemental types)
    cache/wiki              raw warcraft.wiki.gg pages (supplemental facts)
    cache/wow-ui-source     Gethe/wow-ui-source clone (fallback UI source)
    api-build/<build>/      intermediate supplemental JSON of the last rebuild
    profiles/<profile>/     house rules (rules.md) and scan rules (profile.toml)
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

MODULE_DIR = Path(__file__).resolve().parent
DATA = MODULE_DIR / "data"
API_DB = DATA / "api.db"
KNOWN_GLOBALS = DATA / "known_globals.txt"
REFERENCES = MODULE_DIR / "references"

PROFILE_RULES = "rules.md"
PROFILE_TOML = "profile.toml"


def local_db(data_root: Path) -> Path:
    return Path(data_root) / "api.db"


def index_build(db: Path) -> str | None:
    """The client build an index was built from (its scryer_meta stamp), or None."""
    if not Path(db).is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        row = con.execute("SELECT value FROM scryer_meta WHERE key='index_build'").fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None
    finally:
        con.close()


def build_key(version: str | None) -> tuple:
    return tuple(int(x) for x in (version or "").split(".") if x.isdigit())


def index_path(cfg) -> Path:
    """The index tools read: data_root/api.db when its build stamp is newer than
    the shipped index's (or no shipped index exists), else the shipped one. A
    `git pull` that ships a newer index therefore replaces an older local
    rebuild without deleting it."""
    if cfg is not None:
        local = local_db(cfg.data_root)
        if local.is_file():
            if not API_DB.is_file():
                return local
            lb = build_key(index_build(local))
            if lb and lb > build_key(index_build(API_DB)):
                return local
    return API_DB


def ui_source(data_root: Path, build: str) -> Path:
    return Path(data_root) / "ui-source" / build


def cache(data_root: Path) -> Path:
    return Path(data_root) / "cache"


def ketho(data_root: Path) -> Path:
    return cache(data_root) / "vscode-wow-api"


def wiki(data_root: Path) -> Path:
    return cache(data_root) / "wiki"


def gethe(data_root: Path) -> Path:
    return cache(data_root) / "wow-ui-source"


def build_dir(data_root: Path, build: str) -> Path:
    return Path(data_root) / "api-build" / build


def profile_dir(cfg) -> Path | None:
    if cfg is None:
        return None
    return Path(cfg.data_root) / "profiles" / cfg.profile
