"""Hotfix cache captures: copies of the client's DBCache.bin, taken only when a
Scryer command runs. Nothing here runs in the background or looks at processes.

The client keeps hotfix records it received in `<client>/Cache/ADB/<locale>/
DBCache.bin`. Measured 2026-12-02 (build 71139): during a session the client
writes to `DBCache.bin<pid>.tmp`, holds that file locked and leaves
DBCache.bin unchanged, also across a logout to character select; a clean exit
rewrites DBCache.bin and deletes the session's .tmp files. A session that does
not end that way leaves its `DBCache.bin<pid>.tmp` behind, unlocked. The cache
is not append-only: between two exits entries appear, disappear and change
status under the same push ID, so every capture is kept whole.

Entry point for every trigger: capture(cfg). Callers:
- `scryer hotfix capture` (explicit), the first step of `scryer sync`;
- with scryer.toml `hotfix_auto_capture = true`: every MCP tool call and every
  other `scryer` command, through auto(cfg).

Layout under <data_root>/hotfixes/:
    captures/<flavor>/<version>/<written UTC>-<sha256[:8]>[-<locale>][-pid<pid>].bin.xz
    capture_state.json     what was seen and captured, and the pending notice

<written UTC> is the cache file's modification time: the end of the window in
which the hotfixes in it reached the client. DBCache.bin format (version 9,
measured on three files that parse to the last byte): a 44-byte header (magic
XFTH, uint32 version, uint32 build, 32-byte hash), then entries of a 32-byte
header (magic XFTH, region, push ID, unique ID, uint32 table hash, record ID,
data size, uint8 status, 3 padding bytes) and `data size` bytes of record.
Status names follow DBCD's RecordState (source-read, wowdev/DBCD
DBCD.IO/Common/HTFXStructs.cs): 0 NotSet, 1 Valid, 2 Delete, 3 Invalid,
4 NotPublic.
"""
from __future__ import annotations

import hashlib
import json
import lzma
import os
import re
import sqlite3
import struct
import sys
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from scryer.core import winpaths

MAGIC = b"XFTH"
HEADER_SIZE = 44
ENTRY = struct.Struct("<4siiiIiiB3x")
FORMATS = (9,)
STATUS = {0: "NotSet", 1: "Valid", 2: "Delete", 3: "Invalid", 4: "NotPublic"}
XZ_PRESET = 1                 # 10.2 MB -> 758 KB in 0.19 s (measured 2026-12-02)
STATE_NAME = "capture_state.json"
TMP_RE = re.compile(r"DBCache\.bin(\d+)\.tmp")
LIST_CAP = 10

_LOCK = threading.Lock()


class CaptureError(Exception):
    """No client folder, or a cache file that cannot be read or parsed."""


# --- the cache format -----------------------------------------------------------


@dataclass(frozen=True)
class Cache:
    version: int
    build: int
    entries: list          # (push, table_hash, record, status, size, digest, region)


def header(data: bytes) -> tuple[int, int] | None:
    """(format version, build) of a DBCache file, or None when it is not one."""
    if len(data) < 12 or data[:4] != MAGIC:
        return None
    return struct.unpack_from("<ii", data, 4)


def parse(data: bytes) -> Cache:
    head = header(data)
    if head is None:
        raise CaptureError("not a DBCache file (no XFTH magic)")
    version, build = head
    if version not in FORMATS:
        raise CaptureError(f"DBCache format version {version} is not parsed (known: {FORMATS})")
    off, end, out = HEADER_SIZE, len(data), []
    while off < end:
        if off + ENTRY.size > end:
            raise CaptureError(f"truncated entry header at byte {off}")
        magic, region, push, _unique, table, record, size, status = ENTRY.unpack_from(data, off)
        if magic != MAGIC or size < 0 or off + ENTRY.size + size > end:
            raise CaptureError(f"bad entry at byte {off}")
        body = data[off + ENTRY.size: off + ENTRY.size + size]
        out.append((push, table, record, status, size, hashlib.blake2b(body, digest_size=8).digest(), region))
        off += ENTRY.size + size
    return Cache(version, build, out)


def status_name(code: int) -> str:
    return STATUS.get(code, f"status {code}")


def diff(old: Cache, new: Cache, names: dict[int, str] | None = None) -> dict:
    """What moved between two captures of one build's cache.

    Entries are keyed on (push ID, table hash, record ID). `changed` keeps the
    key and differs in status, size or data; `added` and `removed` are keys
    present on one side only."""
    names = names or {}

    def keyed(c: Cache):
        d = defaultdict(set)
        for push, table, record, status, size, digest, _region in c.entries:
            d[(push, table, record)].add((status, size, digest))
        return d

    a, b = keyed(old), keyed(new)
    added = [k for k in b if k not in a]
    removed = [k for k in a if k not in b]
    changed = [k for k in a.keys() & b.keys() if a[k] != b[k]]
    transitions = Counter()
    for k in changed:
        before = "/".join(sorted({status_name(s) for s, _z, _d in a[k]}))
        after = "/".join(sorted({status_name(s) for s, _z, _d in b[k]}))
        transitions[f"{before} -> {after}" if before != after else f"{after}, data changed"] += 1
    old_pushes = {k[0] for k in a}
    new_pushes = sorted({k[0] for k in added if k[0] > 0 and k[0] not in old_pushes})
    tables = Counter(names.get(k[1], f"0x{k[1]:08x}") for k in added + changed)
    return {
        "entries": [len(old.entries), len(new.entries)],
        "added": len(added), "removed": len(removed), "changed": len(changed),
        "added_by_status": {status_name(s): n for s, n in sorted(
            Counter(s for k in added for s, _z, _d in b[k]).items())},
        "changed_by_status": dict(transitions.most_common()),
        "new_push_ids": new_pushes[:LIST_CAP], "new_push_count": len(new_pushes),
        "tables": dict(tables.most_common(LIST_CAP)), "table_count": len(tables),
    }


def table_names(cfg) -> dict[int, str]:
    """Table hash -> name. From the newest extraction's manifest.json
    (`tablehash`, written by extract_db2 from WTL's /dbc/info), then from WTL's
    hotfixes.db (tables that have a stored record). An unknown hash stays hex."""
    names: dict[int, str] = {}
    db = Path(cfg.data_root) / "vendor" / "wow.tools.local" / "hotfixes.db"
    if db.is_file():
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
            try:
                names.update(con.execute(
                    "SELECT DISTINCT d.tableHash, h.tableName FROM wow_hotfixes_data d JOIN wow_hotfixes h "
                    "ON h.pushID = d.pushID AND h.recordID = d.recordID").fetchall())
            finally:
                con.close()
        except sqlite3.Error:
            pass
    out = Path(cfg.data_root) / "out"
    for m in sorted(out.glob("*/manifest.json"), reverse=True)[:3] if out.is_dir() else []:
        try:
            tables = json.loads(m.read_text(encoding="utf-8")).get("tables") or {}
        except (OSError, ValueError):
            continue
        for name, t in tables.items():
            h = (t or {}).get("tablehash")
            if h:
                try:
                    names[int(h, 16)] = name
                except (TypeError, ValueError):
                    pass
    return {k & 0xFFFFFFFF: v for k, v in names.items()}


# --- files --------------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    path: Path
    locale: str
    pid: int | None        # set for a leftover DBCache.bin<pid>.tmp


def client_folder(cfg) -> Path | None:
    flavor = cfg.client if cfg is not None and cfg.client else winpaths.detect_client()
    return Path(flavor) if flavor else None


def sources(flavor: Path) -> list[Source]:
    """DBCache.bin and every DBCache.bin<pid>.tmp under <client>/Cache/ADB/<locale>/."""
    adb = flavor / "Cache" / "ADB"
    out = []
    if not adb.is_dir():
        return out
    for loc in sorted(p for p in adb.iterdir() if p.is_dir()):
        main = loc / "DBCache.bin"
        if main.is_file():
            out.append(Source(main, loc.name, None))
        for t in sorted(loc.glob("DBCache.bin*.tmp")):
            m = TMP_RE.fullmatch(t.name)
            if m:
                out.append(Source(t, loc.name, int(m.group(1))))
    return out


def read_source(path: Path) -> bytes | None:
    """The file's bytes, or None while a running client holds it locked."""
    try:
        return path.read_bytes()
    except PermissionError:
        return None


def read_capture(path: Path) -> bytes:
    data = path.read_bytes()
    return lzma.decompress(data) if path.suffix == ".xz" else data


def utc(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def root(cfg) -> Path:
    return Path(cfg.data_root) / "hotfixes"


def captures_root(cfg) -> Path:
    return root(cfg) / "captures"


def version_label(cfg, flavor: Path, build: int) -> str:
    """The full version for a header build: the client's, else an extracted
    build's folder name, else builds.json (the data folder's, then the shipped
    one), else the bare build number."""
    cb = winpaths.client_build(flavor)
    if cb and cb.version.rsplit(".", 1)[-1] == str(build):
        return cb.version
    out = Path(cfg.data_root) / "out"
    if out.is_dir():
        for d in sorted(out.iterdir()):
            if d.is_dir() and re.fullmatch(r"\d+\.\d+\.\d+\." + str(build), d.name):
                return d.name
    from scryer.core import datamine as dm_mod
    for bj in (Path(cfg.data_root) / "builds.json", dm_mod.REPO / "builds.json"):
        try:
            entries = json.loads(bj.read_text(encoding="utf-8")).values()
        except (OSError, ValueError, AttributeError):
            continue
        for e in entries:
            if isinstance(e, dict) and e.get("buildId") == build and e.get("product") in (None, "wowf") \
                    and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", str(e.get("version", ""))):
                return e["version"]
    return str(build)


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# --- state --------------------------------------------------------------------


def load_state(cfg) -> dict:
    p = root(cfg) / STATE_NAME
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("seen", {})
    st.setdefault("captures", {})
    st.setdefault("notice", None)
    return st


def save_state(cfg, st: dict) -> None:
    _write_atomic(root(cfg) / STATE_NAME, json.dumps(st, indent=1, sort_keys=True).encode("utf-8"))


def index_existing(cfg, st: dict) -> None:
    """Add capture files the state does not list (copies made by hand, a lost
    state file) by hashing them. Files that are not DBCache data are skipped."""
    base = captures_root(cfg)
    if not base.is_dir():
        return
    listed = {c["path"] for c in st["captures"].values()}
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).as_posix()
        if not p.is_file() or rel in listed or p.name.endswith(".part"):
            continue
        try:
            data = read_capture(p)
        except (OSError, lzma.LZMAError):
            continue
        head = header(data)
        if head is None:
            continue
        sha = hashlib.sha256(data).hexdigest()
        m = re.search(r"DBCache\.bin(\d+)\.tmp|-pid(\d+)", p.name)
        pid = int(m.group(1) or m.group(2)) if m else None
        st["captures"].setdefault(sha, {
            "path": rel, "source": p.name, "flavor": rel.split("/", 1)[0], "locale": None,
            "build": head[1], "format": head[0], "kind": "leftover" if pid else "cache", "pid": pid,
            "written": iso(utc(p.stat().st_mtime)), "captured": None, "by": "found on disk"})


# --- capture --------------------------------------------------------------------


def _previous(st: dict, flavor: str, locale: str, build: int, written: str, sha: str):
    """The newest earlier capture of the same cache (flavor, locale, kind cache)."""
    best = None
    for s, c in st["captures"].items():
        if s == sha or c.get("kind") != "cache" or c.get("flavor") != flavor:
            continue
        if c.get("locale") not in (None, locale) or (c.get("written") or "") >= written:
            continue
        if best is None or c["written"] > best[1]["written"]:
            best = (s, c)
    return best


def capture(cfg, *, trigger: str) -> dict:
    """Store every changed, readable cache file that is not stored yet.

    Returns {"stored": [...], "unchanged": n, "locked": n, "notice": dict|None,
    "client": str}. Files whose size and modification time match the last look
    are not read again."""
    flavor = client_folder(cfg)
    if flavor is None:
        raise CaptureError("no WoW Forever client folder (scryer.toml client, or auto-detect)")
    srcs = sources(flavor)
    st = load_state(cfg)
    stored, unchanged, locked, notice = [], 0, 0, None
    indexed = dirty = False
    for src in srcs:
        key = str(src.path)
        try:
            s = src.path.stat()
        except OSError:
            continue
        seen = st["seen"].get(key)
        if seen and seen.get("size") == s.st_size and seen.get("mtime_ns") == s.st_mtime_ns:
            unchanged += 1
            continue
        data = read_source(src.path)
        if data is None:
            locked += 1
            continue
        dirty = True
        head = header(data)
        if head is None or len(data) <= HEADER_SIZE:
            st["seen"][key] = {"size": s.st_size, "mtime_ns": s.st_mtime_ns, "sha256": None}
            continue
        if not indexed:
            index_existing(cfg, st)
            indexed = True
        sha = hashlib.sha256(data).hexdigest()
        st["seen"][key] = {"size": s.st_size, "mtime_ns": s.st_mtime_ns, "sha256": sha}
        if sha in st["captures"]:
            unchanged += 1
            continue
        fmt, build = head
        written = utc(s.st_mtime)
        version = version_label(cfg, flavor, build)
        name = f"{written.strftime('%Y%m%dT%H%M%SZ')}-{sha[:8]}"
        if src.locale.lower() != "enus":
            name += f"-{src.locale}"
        if src.pid is not None:
            name += f"-pid{src.pid}"
        dest = captures_root(cfg) / flavor.name / version / f"{name}.bin.xz"
        _write_atomic(dest, lzma.compress(data, preset=XZ_PRESET))
        entry = {"path": dest.relative_to(captures_root(cfg)).as_posix(), "source": src.path.name,
                 "flavor": flavor.name, "locale": src.locale, "build": build, "version": version,
                 "format": fmt, "kind": "leftover" if src.pid is not None else "cache", "pid": src.pid,
                 "written": iso(written), "captured": iso(datetime.now(timezone.utc).replace(microsecond=0)),
                 "by": trigger, "bytes": len(data)}
        st["captures"][sha] = entry
        stored.append(entry)
        if src.pid is None:
            notice = _notice(cfg, st, entry, sha, data) or notice
    leftovers = [e for e in stored if e["kind"] == "leftover"]
    if leftovers and notice is None:
        notice = {"kind": "leftover", "client_cache": None}
    if notice is not None:
        notice["leftovers"] = [{"file": e["source"], "version": e["version"], "written": e["written"]}
                               for e in leftovers]
        notice["shown"] = False
        st["notice"] = notice
    if dirty or notice is not None:
        save_state(cfg, st)
    return {"client": str(flavor), "files": len(srcs), "stored": stored, "unchanged": unchanged,
            "locked": locked, "notice": notice}


def _notice(cfg, st, entry, sha, data) -> dict | None:
    head = {"version": entry["version"], "written": entry["written"], "file": entry["source"]}
    prev = _previous(st, entry["flavor"], entry["locale"], entry["build"], entry["written"], sha)
    if prev is None:
        return {"kind": "first_capture", "client_cache": head}
    pcap = prev[1]
    if pcap["build"] != entry["build"]:
        return {"kind": "new_build", "client_cache": head,
                "previous": {"version": pcap.get("version") or str(pcap["build"]), "written": pcap["written"]}}
    try:
        old = parse(read_capture(captures_root(cfg) / pcap["path"]))
        new = parse(data)
    except (OSError, lzma.LZMAError, CaptureError) as exc:
        return {"kind": "changed", "client_cache": head, "previous": {"written": pcap["written"]},
                "diff": f"NOT MEASURED: {exc}"}
    d = diff(old, new, table_names(cfg))
    if not (d["added"] or d["removed"] or d["changed"]):
        return None
    return {"kind": "changed", "client_cache": head, "previous": {"written": pcap["written"]}, "diff": d}


def take_notice(cfg) -> dict | None:
    """The pending notice, once: it is marked shown when returned."""
    st = load_state(cfg)
    n = st.get("notice")
    if not n or n.get("shown"):
        return None
    n["shown"] = True
    save_state(cfg, st)
    return n


def auto(cfg) -> dict | None:
    """The opt-in capture on every Scryer call. Never raises: a failure is
    logged to stderr and the call goes on. Returns a notice to show, once."""
    if cfg is None or not getattr(cfg, "hotfix_auto_capture", False):
        return None
    with _LOCK:
        try:
            capture(cfg, trigger="auto")
            return take_notice(cfg)
        except Exception as exc:  # noqa: BLE001 - a capture never breaks the call it rides on
            print(f"scryer: hotfix auto-capture skipped: {exc}", file=sys.stderr)
            return None


# --- reporting ------------------------------------------------------------------


def notice_line(n: dict) -> str:
    """One line for a person or an agent."""
    cc = n.get("client_cache") or {}
    where = f"build {cc.get('version')}, cache written {cc.get('written')}" if cc else ""
    kind = n.get("kind")
    if kind == "first_capture":
        text = f"First capture of the client's hotfix cache ({where}); later captures are compared with it."
    elif kind == "new_build":
        p = n.get("previous") or {}
        text = (f"The client's hotfix cache now holds {where}; the previous capture was build "
                f"{p.get('version')} ({p.get('written')}).")
    elif kind == "changed":
        d = n.get("diff")
        if isinstance(d, dict):
            tables = ", ".join(f"{t} {c}" for t, c in d["tables"].items())
            text = (f"New hotfix data in the client cache ({where}) since the capture of "
                    f"{(n.get('previous') or {}).get('written')}: {d['added']} entries added, {d['removed']} "
                    f"removed, {d['changed']} changed; {d['new_push_count']} push ID(s) not in the "
                    f"previous capture; "
                    f"{d['table_count']} table(s): {tables}.")
        else:
            text = f"New hotfix data in the client cache ({where}); entry diff {d}."
    else:
        text = "Captured hotfix data a client session left behind."
    left = n.get("leftovers") or []
    if left:
        text += " Leftover session file(s): " + ", ".join(
            f"{x['file']} (build {x['version']}, {x['written']})" for x in left) + "."
    return text


NEXT_STEP = ("Tell the user about the new hotfix data in one or two lines (see notes) and ask whether "
             "they want the full report: they run `scryer sync --hotfixes` themselves (WTL running; WoW "
             "closed, or open with `scryer hotfix session-copy install` done once), then ask for hotfix_diff since=<that day's date>. Do not run sync for them.")


def status(cfg) -> dict:
    """Capture status for doctor, extract_status and hotfix_diff. Reads the
    cache files' size and time (and their bytes when those changed); writes
    nothing."""
    flavor = client_folder(cfg)
    out = {"auto_capture": bool(getattr(cfg, "hotfix_auto_capture", False))}
    if flavor is None:
        out["state"] = "NOT MEASURED: no client folder"
        return out
    st = load_state(cfg)
    files, indexed = [], False
    for src in sources(flavor):
        try:
            s = src.path.stat()
        except OSError:
            continue
        seen = st["seen"].get(str(src.path))
        if seen and seen.get("size") == s.st_size and seen.get("mtime_ns") == s.st_mtime_ns:
            done = seen.get("sha256") is None or seen["sha256"] in st["captures"]
        else:
            data = read_source(src.path)
            if data is None:
                continue                     # a running session's file: not reported
            if header(data) is None or len(data) <= HEADER_SIZE:
                continue
            sha = hashlib.sha256(data).hexdigest()
            if sha not in st["captures"] and not indexed:
                index_existing(cfg, st)          # in memory only: status writes nothing
                indexed = True
            done = sha in st["captures"]
        files.append({"file": src.path.name, "locale": src.locale, "written": iso(utc(s.st_mtime)),
                      "captured": done})
    caps = [c for c in st["captures"].values() if c.get("kind") == "cache"]
    last = max(caps, key=lambda c: c.get("written") or "", default=None)
    out["files"] = files
    out["captures"] = len(st["captures"])
    out["last_capture"] = ({"version": last.get("version") or str(last.get("build")),
                            "written": last.get("written"), "captured": last.get("captured")}
                           if last else None)
    pending = [f for f in files if not f["captured"]]
    if not files:
        out["state"] = f"no hotfix cache under {flavor / 'Cache' / 'ADB'}"
    else:
        out["state"] = ("not captured: " + ", ".join(f["file"] for f in pending)) if pending else "captured"
    return out


def reminder(s: dict) -> str | None:
    """The option-2 reminder text, or None when everything is captured."""
    if not s.get("files") or s.get("state") == "captured":
        return None
    pend = [f for f in s["files"] if not f["captured"]]
    return (f"The client's hotfix cache was written at {pend[0]['written']} and is not captured: run "
            "`scryer hotfix capture`" + ("" if s.get("auto_capture") else
                                         " (or set hotfix_auto_capture = true in scryer.toml)") + ".")
