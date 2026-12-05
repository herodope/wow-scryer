"""Reading the addons' files into the market store.

sync() reads each source file whose size or modification time changed since
its last read (all of them with force=True), and skips one whose content hash
is unchanged. It runs only when called: by `scryer market sync`, or at the
start of a market tool call. Nothing watches the files between calls.

A file that fails to read (the game was writing it, or its format is one the
adapter does not know) is recorded with its error; the rows from its last good
read stay.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path

from scryer.core import cbor, savedvars, winpaths
from scryer.modules.market import store
from scryer.modules.market.sources import BY_NAME, SOURCES
from scryer.modules.market.sources.common import FormatError, ReadContext
from scryer.modules.market.sources.naowh import FEED


@dataclass
class Report:
    client: str | None = None
    region: str | None = None
    read: list[dict] = field(default_factory=list)
    unchanged: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    matched: list[dict] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def changed(self) -> bool:
        return bool(self.read)

    def as_dict(self) -> dict:
        out = {"client": self.client, "region": self.region, "read": self.read,
               "unchanged": len(self.unchanged), "failed": self.failed, "seconds": round(self.seconds, 2)}
        if self.matched:
            out["feed_matched"] = self.matched
        return out


def client_folder(cfg) -> Path | None:
    if cfg is None:
        return None
    flavor = cfg.client or winpaths.detect_client()
    return Path(flavor) if flavor and Path(flavor).is_dir() else None


def client_region(client: Path | None) -> str | None:
    if client is None:
        return None
    cb = winpaths.client_build(client)
    return cb.branch.upper() if cb and cb.branch else None


def found_files(client: Path | None) -> dict[str, list[Path]]:
    return {s.name: s.files(client) for s in SOURCES}


def sync(cfg, root: Path, only: str | None = None, force: bool = False) -> Report:
    t0 = time.monotonic()
    client = client_folder(cfg)
    rep = Report(client=str(client) if client else None, region=client_region(client))
    ctx = ReadContext(region=rep.region)
    if only and only not in BY_NAME:
        raise store.StoreError(f"unknown source {only!r}; sources: {', '.join(BY_NAME)}")
    with store.connect(root) as conn:
        for src in SOURCES:
            if only and src.name != only:
                continue
            for f in src.files(client):
                _one(conn, src, f, ctx, force, rep)
        if rep.changed or force:
            rep.matched = store.match_feed(conn, FEED, [s.name for s in SOURCES if s.own_scan])
    rep.seconds = time.monotonic() - t0
    return rep


def _one(conn, src, f: Path, ctx: ReadContext, force: bool, rep: Report) -> None:
    try:
        st = f.stat()
    except OSError as exc:
        rep.failed.append({"source": src.name, "file": str(f), "error": str(exc)})
        return
    last = store.last_snapshot(conn, src.name, f)
    entry = {"source": src.name, "file": str(f)}
    if not force and last is not None and last["mtime"] == st.st_mtime and last["size"] == st.st_size:
        rep.unchanged.append(entry)
        return
    try:
        data = f.read_bytes()
    except OSError as exc:
        rep.failed.append({**entry, "error": str(exc)})
        return
    sha = hashlib.sha256(data).hexdigest()
    if not force and last is not None and last["sha256"] == sha and not last["error"]:
        store.touch_snapshot(conn, last["id"], st.st_mtime, st.st_size)
        rep.unchanged.append(entry)
        return
    try:
        batch = src.read(f, ctx)
    except (FormatError, savedvars.SavedVarsError, cbor.CBORError, UnicodeDecodeError, ValueError) as exc:
        msg = f"{type(exc).__name__}: {exc}"
        store.add_snapshot(conn, src.name, f, st.st_mtime, st.st_size, sha, None, error=msg)
        rep.failed.append({**entry, "error": msg})
        return
    snap = store.add_snapshot(conn, src.name, f, st.st_mtime, st.st_size, sha, len(batch.rows), batch.notes)
    n = store.write_batch(conn, batch, snap)
    rep.read.append({**entry, "houses": len(batch.houses), "rows": n,
                     **({"notes": batch.notes} if batch.notes else {})})
