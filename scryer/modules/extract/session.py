"""Hotfixes from a running client: copy its locked session cache, check it for
new pushes, and hand the copy to WTL for `scryer sync --hotfixes`.

While WoW runs, the hotfixes it receives go to
`<client>/Cache/ADB/<locale>/DBCache.bin<pid>.tmp`. The client opens that file
without read sharing, so a plain read fails with a sharing violation (WinError
32), while its size and modification time stay readable. DBCache.bin itself is
rewritten only when the client exits. Measured 2026-12-09, build 71346: the
session file starts as a copy of DBCache.bin and grows as pushes arrive; a
one-record push added about 150 bytes.

A Volume Shadow Copy snapshot reads the file anyway:
`esentutl /y <file> /vss /d <dest>`, in 2 to 3 seconds (measured). VSS needs
administrator rights, so the copy is taken one of two ways:
- Scryer itself runs elevated: esentutl directly.
- Otherwise the on-demand scheduled task `\\Scryer hotfix session copy`, set up
  once from an elevated terminal with `scryer hotfix session-copy install`.
  It runs as SYSTEM a script in %ProgramData%\\ScryerHotfixSessionCopy\\ that
  only administrators can change; the client folder is fixed at install, the
  only file it copies is the session cache of a running process under that
  folder, and the only place it writes is that folder's out\\. The installing
  user may start the task without elevation.

The check compares the copy with out/<build>/hotfixes.csv, the hotfix list the
build's last extraction saved from WTL: an entry is new when its (push ID,
table, record ID) is not listed there. Only real pushes count (0 < push ID <
2^24): the client also files its own lookups in the cache (push ID -1, and
2^24 + record ID), and those are not hotfixes. Status is not compared: when
the client requests a record it fills in an entry of an old push (measured
2026-12-09: BroadcastText 324693 under push 112709 went Invalid -> Valid in
the session file), while WTL's list keeps the status it first saw, so a
status test would find that entry new on every run. Once a sync extracted a
copy, every key in it is listed, so the same copy checks as nothing new. Not
checked: a status or data change under a listed key.

WTL loads every `caches/*.bin` under its working folder on startup and on
/dbc/reloadHotfixes, besides the client's DBCache.bin (HotfixManager.LoadCaches,
source-read; measured 2026-12-09: "Loaded hotfixes for build 71346 from
directory caches"). sync writes the copy there as COPY_NAME before its reload
and removes it when the sync ends, so a later reload never reads a stale
session over a newer DBCache.bin.
"""
from __future__ import annotations

import csv
import ctypes
import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from scryer.modules.extract import capture as cap

TASK = r"\Scryer hotfix session copy"
TASK_DIR_NAME = "ScryerHotfixSessionCopy"
COPY_NAME = "DBCache-scryer-session.bin"
TASK_RESULT = "result.json"   # what session_copy.ps1 writes into <task dir>/out
TASK_COPY = "session.bin"
TASK_TIMEOUT = 90          # seconds to wait for the task's result
REAL_PUSH_MAX = 1 << 24
NO_WINDOW = 0x08000000     # CREATE_NO_WINDOW
HERE = Path(__file__).resolve().parent


class SessionError(Exception):
    """The running client's session cache could not be copied."""


@dataclass(frozen=True)
class SessionCopy:
    data: bytes            # whole entries only
    source: Path
    written: float         # the session file's modification time (epoch)
    how: str               # "elevated" or "task"
    trimmed: int           # bytes of a partly written last entry left out


# --- finding and copying ------------------------------------------------------


def running_sessions(cfg) -> list[cap.Source]:
    """Session caches a running client holds locked, newest first. A
    DBCache.bin<pid>.tmp that reads normally is a leftover of a crashed
    session, not a running one; capture.py stores those."""
    flavor = cap.client_folder(cfg)
    if flavor is None:
        return []
    out = []
    for src in cap.sources(flavor):
        if src.pid is None:
            continue
        try:
            with open(src.path, "rb"):
                pass
        except PermissionError:
            out.append(src)
        except OSError:
            continue
    return sorted(out, key=lambda s: _mtime(s.path), reverse=True)


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def task_dir() -> Path:
    return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / TASK_DIR_NAME


def task_installed() -> bool:
    r = subprocess.run(["schtasks", "/query", "/tn", TASK], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
    return r.returncode == 0


def whole_entries(data: bytes) -> tuple[bytes, int]:
    """The copy up to its last complete entry, and the bytes left out. The
    client may be writing an entry while the snapshot is taken."""
    off, end = cap.HEADER_SIZE, len(data)
    while off + cap.ENTRY.size <= end:
        magic, _r, _p, _u, _t, _rec, size, _s = cap.ENTRY.unpack_from(data, off)
        if magic != cap.MAGIC or size < 0 or off + cap.ENTRY.size + size > end:
            break
        off += cap.ENTRY.size + size
    return data[:off], end - off


def copy_session(cfg, log=print) -> SessionCopy | None:
    """Copy the running client's session cache. None when no client is
    running; SessionError when one is and the copy cannot be taken."""
    srcs = running_sessions(cfg)
    if not srcs:
        return None
    src = srcs[0]
    written = _mtime(src.path)
    if is_elevated():
        data, how = _copy_elevated(src.path), "elevated"
    elif task_installed():
        data, how = _copy_by_task(src.path), "task"
    else:
        raise SessionError(
            "WoW is running and its session hotfix cache is locked. Set up the copy once from an "
            "elevated terminal with `scryer hotfix session-copy install`, run this from an elevated "
            "terminal, or exit WoW so the client writes DBCache.bin.")
    if cap.header(data) is None:
        raise SessionError(f"the copy of {src.path.name} is not a DBCache file")
    data, trimmed = whole_entries(data)
    return SessionCopy(data, src.path, written, how, trimmed)


def _copy_elevated(path: Path) -> bytes:
    import tempfile
    with tempfile.TemporaryDirectory(prefix="scryer-session-") as d:
        dest = Path(d) / "session.bin"
        esentutl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "esentutl.exe"
        r = subprocess.run([str(esentutl), "/y", str(path), "/vss", "/d", str(dest), "/o"],
                           capture_output=True, text=True, creationflags=NO_WINDOW, timeout=TASK_TIMEOUT)
        if r.returncode != 0 or not dest.is_file():
            raise SessionError(f"esentutl exit {r.returncode}: {(r.stdout or r.stderr).strip()[:300]}")
        return dest.read_bytes()


def _copy_by_task(path: Path) -> bytes:
    out = task_dir() / "out"
    res, copy = out / TASK_RESULT, out / TASK_COPY
    before = _mtime(res)
    r = subprocess.run(["schtasks", "/run", "/tn", TASK], capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise SessionError(f"could not start {TASK}: {(r.stderr or r.stdout).strip()}")
    deadline = time.monotonic() + TASK_TIMEOUT
    while _mtime(res) <= before:
        if time.monotonic() > deadline:
            raise SessionError(f"{TASK} did not finish in {TASK_TIMEOUT}s")
        time.sleep(1)
    time.sleep(0.3)
    try:
        info = json.loads(res.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SessionError(f"unreadable task result {res}: {exc}") from exc
    if not info.get("ok"):
        raise SessionError(f"{TASK}: {info.get('error')}")
    if Path(info.get("source", "")).name != path.name:
        raise SessionError(f"{TASK} copied {info.get('source')}, not {path.name}")
    return copy.read_bytes()


# --- the check ------------------------------------------------------------------


def listed(hotfixes_csv: Path) -> dict[tuple[int, str, int], set[int]] | None:
    """(push ID, table, record ID) -> statuses in a build's hotfixes.csv, or
    None when the build has no list. check() reads only the keys."""
    try:
        f = hotfixes_csv.open(encoding="utf-8", newline="")
    except OSError:
        return None
    out: dict[tuple[int, str, int], set[int]] = {}
    with f:
        for row in csv.DictReader(f):
            try:
                key = (int(row["pushID"]), row["tableName"], int(row["recordID"]))
                out.setdefault(key, set()).add(int(row["status"]))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def check(data: bytes, known: dict, names: dict[int, str]) -> dict:
    """Real-push entries of a session copy that the extraction does not list.
    An entry whose table hash has no name is counted as new."""
    new, pushes, tables = [], set(), {}
    for push, table, record, status, _size, _digest, _region in cap.parse(data).entries:
        if not 0 < push < REAL_PUSH_MAX:
            continue
        name = names.get(table, f"0x{table:08x}")
        if (push, name, record) in known:
            continue
        new.append((push, name, record, status))
        pushes.add(push)
        tables[name] = tables.get(name, 0) + 1
    return {"new": len(new), "pushes": sorted(pushes),
            "tables": dict(sorted(tables.items(), key=lambda kv: -kv[1])),
            "entries": new[:cap.LIST_CAP]}


def check_line(c: dict) -> str:
    if not c["new"]:
        return "no entry under a real push that the extraction does not already list"
    return (f"{c['new']} entr{'y' if c['new'] == 1 else 'ies'} not in the extraction: push "
            + ", ".join(map(str, c["pushes"][:cap.LIST_CAP]))
            + (f" (+{len(c['pushes']) - cap.LIST_CAP} more)" if len(c["pushes"]) > cap.LIST_CAP else "")
            + "; " + ", ".join(f"{t} {n}" for t, n in list(c["tables"].items())[:cap.LIST_CAP]))


# --- WTL ------------------------------------------------------------------------


def wtl_copy_path(cfg) -> Path:
    return Path(cfg.data_root) / "vendor" / "wow.tools.local" / "caches" / COPY_NAME


def give_wtl(cfg, data: bytes) -> Path:
    p = wtl_copy_path(cfg)
    cap._write_atomic(p, data)
    return p


def clear_wtl(cfg) -> bool:
    """Remove the copy from WTL's caches folder; True when one was there."""
    try:
        wtl_copy_path(cfg).unlink()
        return True
    except FileNotFoundError:
        return False


# --- the scheduled task -----------------------------------------------------------


def current_sid() -> str:
    r = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
    row = next(csv.reader([r.stdout.strip()]), [])
    if r.returncode != 0 or len(row) < 2 or not row[1].startswith("S-1-"):
        raise SessionError(f"could not read the current user's SID: {(r.stderr or r.stdout).strip()}")
    return row[1]


def _powershell(script: Path, *args: str) -> subprocess.CompletedProcess:
    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", str(script), *args], capture_output=True, text=True)


def install(cfg, sid: str | None = None) -> str:
    if not is_elevated():
        raise SessionError("run this from an elevated terminal (Run as administrator): the task runs as "
                           "SYSTEM, and only an administrator can register it")
    flavor = cap.client_folder(cfg)
    if flavor is None or not (flavor / "Cache" / "ADB").is_dir():
        raise SessionError(f"no client hotfix cache folder under {flavor or 'the configured client'}")
    sid = sid or current_sid()
    r = _powershell(HERE / "session_install.ps1", "-Client", str(flavor), "-UserSid", sid,
                    "-Template", str(HERE / "session_copy.ps1"), "-TaskPath", TASK, "-Dir", str(task_dir()))
    if r.returncode != 0:
        raise SessionError(f"install failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout.strip()


def uninstall() -> str:
    if not is_elevated():
        raise SessionError("run this from an elevated terminal (Run as administrator)")
    r = _powershell(HERE / "session_uninstall.ps1", "-TaskPath", TASK, "-Dir", str(task_dir()))
    if r.returncode != 0:
        raise SessionError(f"uninstall failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout.strip()


def status(cfg) -> dict:
    srcs = running_sessions(cfg)
    return {"task": TASK if task_installed() else None, "task_dir": str(task_dir()),
            "elevated": is_elevated(),
            "running_session": srcs[0].path.name if srcs else None,
            "wtl_copy": str(wtl_copy_path(cfg)) if wtl_copy_path(cfg).is_file() else None}
