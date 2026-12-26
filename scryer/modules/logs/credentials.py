"""The user's Warcraft Logs API client and own sign-in, in the Windows
Credential Manager.

One store for Claude Code, Claude Desktop and the command line. Windows
encrypts it for the signed-in user; the values never enter a file, an
environment variable or a tool result.
"""
from __future__ import annotations

import ctypes
import json
from ctypes import wintypes

from scryer.modules.logs.client import UserToken

TARGET = "Scryer/WarcraftLogs/client"
USER_TARGET = "Scryer/WarcraftLogs/user"        # the access token; the refresh token has an entry of its own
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
    _write(target, blob)


def _write(target: str, blob: bytes) -> None:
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


class UserStore:
    """The user's sign-in, tied to the API client it was made with. An entry
    holds at most MAX_BLOB bytes, so each token has its own; either is of use
    alone, so a reader between two writes sees a usable sign-in."""

    def __init__(self, target: str = USER_TARGET):
        self.access, self.refresh = target, f"{target}-refresh"

    @staticmethod
    def _entry(target: str, client_id: str) -> dict:
        raw = _read(target)
        try:
            d = json.loads(raw) if raw else {}
            return d if d.get("client") == client_id and isinstance(d.get("token"), str) else {}
        except (ValueError, AttributeError):
            return {}

    def load(self, client_id: str) -> UserToken | None:
        a, r = self._entry(self.access, client_id), self._entry(self.refresh, client_id)
        if not a and not r:
            return None
        expires = a.get("expires")
        return UserToken(a.get("token", ""), expires if isinstance(expires, (int, float)) else 0, r.get("token"))

    def save(self, client_id: str, token: UserToken) -> None:
        def blob(**d) -> bytes:
            return json.dumps({"client": client_id, **d}, separators=(",", ":")).encode("utf-8")

        access = blob(token=token.access, expires=token.expires)
        refresh = blob(token=token.refresh) if token.refresh else b""
        if len(access) > MAX_BLOB:
            raise CredentialError("the sign-in token is too long for the Windows Credential Manager")
        if refresh and len(refresh) <= MAX_BLOB:
            _write(self.refresh, refresh)
        else:                           # then the user signs in again when the access token ends
            delete(self.refresh)
        _write(self.access, access)

    def delete(self) -> bool:
        gone = [delete(self.access), delete(self.refresh)]
        return any(gone)
