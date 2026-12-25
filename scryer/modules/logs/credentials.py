"""The user's Warcraft Logs API client, in the Windows Credential Manager.

One store for Claude Code, Claude Desktop and the command line. Windows
encrypts it for the signed-in user; the values never enter a file, an
environment variable or a tool result.
"""
from __future__ import annotations

import ctypes
import json
from ctypes import wintypes

TARGET = "Scryer/WarcraftLogs/client"
_GENERIC, _LOCAL_MACHINE, _NOT_FOUND = 1, 2, 1168
MAX_BLOB = 2560


class CredentialError(Exception):
    pass


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


_PCRED = ctypes.POINTER(_CREDENTIAL)
_api = ctypes.WinDLL("advapi32", use_last_error=True)
_api.CredWriteW.argtypes = [_PCRED, wintypes.DWORD]
_api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_PCRED)]
_api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_api.CredFree.argtypes = [ctypes.c_void_p]
_api.CredFree.restype = None


def _fail(action: str) -> CredentialError:
    return CredentialError(f"Windows Credential Manager: {action} failed "
                           f"(error {ctypes.get_last_error()})")


def save(client_id: str, client_secret: str, target: str = TARGET) -> None:
    if not client_id or not client_secret:
        raise CredentialError("both the client ID and the client secret are needed")
    both = client_id + client_secret
    if not (both.isascii() and both.isprintable()) or " " in both:
        raise CredentialError("the client ID or secret holds a space or a character that does "
                              "not belong in it: paste it again")
    blob = json.dumps({"id": client_id, "secret": client_secret}).encode("utf-8")
    if len(blob) > MAX_BLOB:
        raise CredentialError("the client ID and secret are too long to store")
    cred = _CREDENTIAL(Type=_GENERIC, TargetName=target, Persist=_LOCAL_MACHINE,
                       UserName="Scryer", CredentialBlobSize=len(blob),
                       CredentialBlob=(ctypes.c_ubyte * len(blob)).from_buffer_copy(blob))
    if not _api.CredWriteW(ctypes.byref(cred), 0):
        raise _fail("saving")


def _read(target: str) -> bytes | None:
    p = _PCRED()
    if not _api.CredReadW(target, _GENERIC, 0, ctypes.byref(p)):
        if ctypes.get_last_error() == _NOT_FOUND:
            return None
        raise _fail("reading")
    try:
        return ctypes.string_at(p.contents.CredentialBlob, p.contents.CredentialBlobSize)
    finally:
        _api.CredFree(p)


def load(target: str = TARGET) -> tuple[str, str] | None:
    """(client ID, client secret), or None when none is stored."""
    raw = _read(target)
    if raw is None:
        return None
    try:
        d = json.loads(raw)
        return d["id"], d["secret"]
    except (ValueError, KeyError, TypeError):
        raise CredentialError(f"the stored entry {target!r} does not hold a client ID and secret "
                              "saved by set-client: run set-client to complete it") from None


def stored_secret(target: str = TARGET) -> str | None:
    """The secret already stored: by set-client, or alone as the password of an
    entry made by hand in Windows' Credential Manager (UTF-16 text)."""
    raw = _read(target)
    if not raw:
        return None
    try:
        return load(target)[1]
    except CredentialError:
        pass
    try:
        text = raw.decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    return text if text.isascii() and text.isprintable() else None


def delete(target: str = TARGET) -> bool:
    """True when an entry was deleted, False when there was none."""
    if _api.CredDeleteW(target, _GENERIC, 0):
        return True
    if ctypes.get_last_error() == _NOT_FOUND:
        return False
    raise _fail("deleting")
