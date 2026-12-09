r"""Hotfixes from a running client: copy its locked session cache, check it for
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
administrator rights, so the copy is taken by the on-demand scheduled task `\Scryer hotfix session copy`, set up
  once from an elevated terminal with `scryer hotfix session-copy install`.
  It runs as SYSTEM a script in <Program Files>\ScryerHotfixSessionCopy\,
  a folder only administrators can create or change. The script trusts
  nothing in the client folder: no links, a running Wow*.exe of that folder,
  and a copy that parses as a DBCache file before the user can read it.
  docs/modules/extract.md "Security of the session copy" has the details.

An elevated Scryer does not copy the session, nor write or remove the copy in
WTL's caches folder: that folder is under data_root, which other accounts may
be able to change, and an administrator writing or deleting through a junction
there is a route to administrator rights.

The check compares the copy with out/<build>/hotfixes.csv, the hotfix list the
build's last extraction saved from WTL: an entry is new when its (push ID,
table, record ID) is not listed there. Only real pushes count (0 < push ID <
2^24): the client also files its own lookups in the cache (push ID -1, and
2^24 + record ID), and those are not hotfixes. Status is not compared: when
the client requests a record it fills in an entry of an old push (measured
2026-12-09: BroadcastText 324693 under push 112709 went Invalid -> Valid in
the session file), while WTL's list keeps the status it first saw, so a
status test would find that entry new on every run. Once a sync extracted a
copy, every key in it is listed, so the same copy checks as nothing new.

A status or data change under a key DBCache.bin already holds is neither
detected nor applied. WTL loads caches/*.bin before the client's DBCache.bin
and applies rows by push ID with a stable sort, so within one push the
DBCache.bin row, loaded last, wins (source-read: HotfixManager.LoadCaches,
DBCD HTFXReader.Combine). Such a change reaches the extraction only after WoW
exits and writes DBCache.bin. New pushes are applied.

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
import re
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from scryer.modules.extract import capture as cap

TASK = r"\Scryer hotfix session copy"
TASK_DIR_NAME = "ScryerHotfixSessionCopy"   # under Program Files: only administrators can create it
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
    how: str               # "task"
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
    """Fails closed, as registry.is_elevated: if the check fails, elevated."""
    from scryer.core.registry import is_elevated as _is_elevated
    return _is_elevated()


# Paths of system programs and folders come from the kernel or from HKLM, never
# from environment variables: an elevated process inherits the user's
# environment (HKCU\Environment), which a process without admin rights can
# change (the `windir` UAC bypass). Programs are started by absolute path, so
# Windows never searches the current folder or PATH for them.


def system32() -> Path:
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    if not 0 < n < len(buf):
        raise SessionError("could not read the Windows system folder")
    return Path(buf.value)


def windows_dir() -> Path:
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buf, len(buf))
    if not 0 < n < len(buf):
        raise SessionError("could not read the Windows folder")
    return Path(buf.value)


def program_files() -> Path:
    """The 64-bit Program Files folder, from HKLM (only administrators can
    change it). session_install.ps1 reads the same value."""
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
        return Path(winreg.QueryValueEx(k, "ProgramFilesDir")[0])


def task_dir() -> Path:
    return program_files() / TASK_DIR_NAME


def _exe(name: str) -> str:
    return str(system32() / name)


def task_installed() -> bool:
    r = subprocess.run([_exe("schtasks.exe"), "/query", "/tn", TASK], capture_output=True, text=True,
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


def copy_session(cfg) -> SessionCopy | None:
    """Copy the running client's session cache. None when no client is
    running; SessionError when one is and the copy cannot be taken."""
    srcs = running_sessions(cfg)
    if not srcs:
        return None
    src = srcs[0]
    written = _mtime(src.path)
    if is_elevated():
        raise SessionError(
            "WoW is running and this sync is elevated. An elevated sync does not copy the session: run "
            "`scryer sync --hotfixes` from a normal terminal, with the task from "
            "`scryer hotfix session-copy install`.")
    if task_installed():
        data, how = _copy_by_task(src.path), "task"
    else:
        raise SessionError(
            "WoW is running and its session hotfix cache is locked. Set up the copy once from an "
            "elevated terminal with `scryer hotfix session-copy install`, or exit WoW so the client "
            "writes DBCache.bin.")
    if cap.header(data) is None:
        raise SessionError(f"the copy of {src.path.name} is not a DBCache file")
    data, trimmed = whole_entries(data)
    return SessionCopy(data, src.path, written, how, trimmed)


def _copy_by_task(path: Path) -> bytes:
    out = task_dir() / "out"
    res, copy = out / TASK_RESULT, out / TASK_COPY
    before = _mtime(res)
    r = subprocess.run([_exe("schtasks.exe"), "/run", "/tn", TASK], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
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
    try:
        return copy.read_bytes()
    finally:
        # The install lets the user delete (not create) files in out\, so the
        # ~9 MB copy does not stay on disk between syncs.
        try:
            copy.unlink()
        except OSError:
            pass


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
    A table hash without a name is called Unknown_<HASH>, as WTL lists it in
    hotfixes.csv, so a listed entry of an unnamed table is not new again."""
    new, pushes, tables = [], set(), {}
    for push, table, record, status, _size, _digest, _region in cap.parse(data).entries:
        if not 0 < push < REAL_PUSH_MAX:
            continue
        name = names.get(table, f"Unknown_{table:08X}")    # WTL's name (HotfixManager.cs)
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
    if is_elevated():
        raise SessionError("an elevated Scryer does not write into WTL's caches folder")
    p = wtl_copy_path(cfg)
    cap._write_atomic(p, data)
    return p


def clear_wtl(cfg, log=None) -> bool:
    """Remove the copy from WTL's caches folder; True when one was there. An
    elevated Scryer leaves it (see the module docstring); a non-elevated sync
    removes it."""
    if is_elevated():
        return False
    try:
        wtl_copy_path(cfg).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        if log:
            log(f"  could not remove {wtl_copy_path(cfg)}: {exc}")
        return False


# --- the scheduled task -----------------------------------------------------------


# A user account's SID: local or domain (S-1-5-21-...) or Microsoft Entra
# (S-1-12-1-...). Groups such as Everyone, Users or Authenticated Users are
# refused: the task would be startable by every account on the machine.
USER_SID = re.compile(r"S-1-5-21(-[0-9]{1,10}){4}|S-1-12-1(-[0-9]{1,10}){4}")


def is_user_sid(sid: str) -> bool:
    """A user account's SID: the right shape (fullmatch, so no trailing
    newline) and LookupAccountSid says SidTypeUser, not a group such as
    Domain Users, which has the same shape."""
    if not USER_SID.fullmatch(sid):
        return False
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    adv.LookupAccountSidW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR,
                                      ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int)]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    psid = ctypes.c_void_p()
    if not adv.ConvertStringSidToSidW(sid, ctypes.byref(psid)):
        return False
    try:
        name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        n, d, use = wintypes.DWORD(256), wintypes.DWORD(256), ctypes.c_int()
        if not adv.LookupAccountSidW(None, psid, name, ctypes.byref(n), domain, ctypes.byref(d),
                                     ctypes.byref(use)):
            return False
        return use.value == 1                                   # SidTypeUser
    finally:
        k32.LocalFree(psid)


def current_sid() -> str:
    """The SID of the account this process runs as, from its own token."""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
        raise SessionError(f"could not open the process token ({ctypes.get_last_error()})")
    try:
        need = wintypes.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(need))                     # TokenUser
        buf = ctypes.create_string_buffer(need.value)
        if not adv.GetTokenInformation(token, 1, buf, need, ctypes.byref(need)):
            raise SessionError(f"could not read the process token ({ctypes.get_last_error()})")
        psid = ctypes.c_void_p.from_buffer(buf).value                                     # TOKEN_USER.User.Sid
        text = wintypes.LPWSTR()
        if not adv.ConvertSidToStringSidW(ctypes.c_void_p(psid), ctypes.byref(text)):
            raise SessionError(f"could not convert the SID ({ctypes.get_last_error()})")
        try:
            return text.value
        finally:
            k32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        k32.CloseHandle(token)


def _system_env() -> dict[str, str]:
    """The environment for the elevated PowerShell: system folders only. The
    user's PATH and PSModulePath are left out, so no command or module the
    install script uses can be picked up from a folder the user can write."""
    sys32, win = system32(), windows_dir()
    ps_home = sys32 / "WindowsPowerShell" / "v1.0"
    return {"SystemRoot": str(win), "windir": str(win), "SystemDrive": win.drive,
            "ComSpec": str(sys32 / "cmd.exe"), "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            "PATH": ";".join(map(str, (sys32, win, sys32 / "Wbem", ps_home))),
            "PSModulePath": str(ps_home / "Modules"),
            "TEMP": str(win / "Temp"), "TMP": str(win / "Temp")}


def _code_paths() -> list[str]:
    """Folders this Python loads code from: the interpreter's, its prefixes
    and every existing sys.path entry (the current folder too, for
    `python -m`). session_install.ps1 refuses when other accounts can change
    them or any folder above them."""
    seen, out = set(), []
    for p in (Path(sys.executable).parent, Path(sys.base_prefix), Path(sys.prefix),
              *(Path(e) for e in sys.path if e)):
        # Both as given and resolved: a junction in a folder others can change
        # would otherwise be checked only at its target.
        try:
            forms = (str(p.absolute()), str(p.resolve()))
        except OSError:
            continue
        for r in forms:
            if r.lower() not in seen and Path(r).exists():
                seen.add(r.lower())
                out.append(r)
    return out


def _powershell(script: Path, *args: str) -> subprocess.CompletedProcess:
    ps = system32() / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", str(script), *args], capture_output=True, text=True,
                          env=_system_env(), cwd=str(system32()))


def install(cfg, sid: str | None = None) -> str:
    if not is_elevated():
        raise SessionError("run this from an elevated terminal (Run as administrator): the task runs as "
                           "SYSTEM, and only an administrator can register it")
    flavor = cap.client_folder(cfg)
    if flavor is None or not (flavor / "Cache" / "ADB").is_dir():
        raise SessionError(f"no client hotfix cache folder under {flavor or 'the configured client'}")
    hijack = [k for k in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE",
                          "PYTHONPYCACHEPREFIX")
              if os.environ.get(k)]
    if hijack and not sys.flags.ignore_environment:
        raise SessionError(f"{', '.join(hijack)} is set: an elevated Python would load code from it. Clear "
                           r"it (HKCU\Environment too) and run install again")
    sid = sid or current_sid()
    if not is_user_sid(sid):
        raise SessionError(f"{sid} is not a user account's SID (S-1-5-21-... or S-1-12-1-...)")
    client = os.path.realpath(flavor)                     # long, final path, as Wow.exe's own
    r = _powershell(HERE / "session_install.ps1", "-Client", client, "-UserSid", sid,
                    "-Template", str(HERE / "session_copy.ps1"), "-TaskPath", TASK,
                    "-Package", str(HERE.parent.parent), "-CodePaths", "|".join(_code_paths()))
    if r.returncode != 0:
        raise SessionError(f"install failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout.strip()


def uninstall() -> str:
    if not is_elevated():
        raise SessionError("run this from an elevated terminal (Run as administrator)")
    r = _powershell(HERE / "session_uninstall.ps1", "-TaskPath", TASK)
    if r.returncode != 0:
        raise SessionError(f"uninstall failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout.strip()


def status(cfg) -> dict:
    srcs = running_sessions(cfg)
    return {"task": TASK if task_installed() else None, "task_dir": str(task_dir()),
            "elevated": is_elevated(),
            "running_session": srcs[0].path.name if srcs else None,
            "wtl_copy": str(wtl_copy_path(cfg)) if wtl_copy_path(cfg).is_file() else None}
