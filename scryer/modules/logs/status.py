"""logs_status: sign-in state, points left this hour, stored files."""
from __future__ import annotations

import time
from pathlib import Path

from scryer.core.envelope import envelope
from scryer.modules.logs import client as client_mod
from scryer.modules.logs import credentials, ledger

SET_CLIENT = "python -m scryer.modules.logs.probe set-client"
QUERY = "{ rateLimitData { limitPerHour } }"      # the client adds every field it reads
SOURCE = f"Warcraft Logs API v2 ({client_mod.API_HOST})"

_clients: dict[tuple[str, str, str], client_mod.Client] = {}     # keeps the token between calls


def shared_client(data_root: Path) -> client_mod.Client | None:
    """The process's client for the stored API client, or None when none is
    stored. Replacing or deleting the stored one drops it."""
    stored = credentials.load()
    key = stored and (*stored, str(data_root))
    for old in [k for k in _clients if k != key]:
        del _clients[old]
    if stored is None:
        return None
    if key not in _clients:
        _clients[key] = client_mod.Client(*stored, ledger=ledger.Ledger(data_root))
    return _clients[key]


def stored_files(data_root: Path) -> dict:
    folder = Path(data_root) / ledger.FILE.parent
    files = {p.name: p.stat().st_size for p in sorted(folder.glob("*")) if p.is_file()}
    return {"files": files, "bytes": sum(files.values())}


def points(r: ledger.Reading, now: float) -> dict:
    """The hour's points of a reading. After its reset nothing is known to be
    spent, so the used and left values are None."""
    over = r.resets is None or now >= r.resets

    def pool(limit, spent) -> dict:
        spent = None if over else spent
        left = None if limit is None or spent is None else round(max(limit - spent, 0), 2)
        return {"limit": limit, "spent": None if spent is None else round(spent, 2), "left": left}

    db = pool(r.db_limit, r.db_spent)
    if r.db_limit is not None:
        db["refused_from"] = ledger.DB_SHARE * r.db_limit
    return {"points": pool(r.limit, r.spent), "database_points": db,
            "resets_in_s": None if over else round(r.resets - now),
            "resets_at": None if over else ledger.clock_time(r.resets),
            "read_at": ledger.clock_time(r.taken)}


def logs_status(data_root: Path, client: client_mod.Client | None = None) -> dict:
    data = {"api_client": "stored", "signed_in": None, "access": "public reports", "live": False,
            "host": client_mod.API_HOST, "source_url": f"https://{client_mod.API_HOST}",
            "private": False, "cached": False, "points_spent": 0}
    notes: list[str] = []
    next_step = None
    clock = client.clock if client else time.time
    try:
        client = client or shared_client(data_root)
        if client is None:
            data["api_client"] = "none stored"
            next_step = (f"The user stores their own Warcraft Logs API client with `{SET_CLIENT}` "
                         "from the Scryer folder. Never ask for the ID or secret in chat.")
        else:
            result = client.query(QUERY)
            data["signed_in"] = True
            data["points_spent"] = result.points
            data["live"] = result.budget is not None
            if result.errors:
                notes.append("the API reported: " + "; ".join(result.errors))
            if result.budget is None:
                data["error"] = "the answer held no rate limit fields"
    except credentials.CredentialError as exc:
        data["api_client"], data["error"] = "unreadable", str(exc)
        next_step = f"The user stores the API client again with `{SET_CLIENT}`."
    except client_mod.LimitReached as exc:
        data["error"] = str(exc)
        next_step = "Send no more queries before the reset; tell the user when it is."
        if exc.retry_after is not None:
            data["retry_in_s"] = exc.retry_after
    except client_mod.SignInRefused as exc:
        data["signed_in"], data["error"] = False, str(exc)
        next_step = f"The user checks the API client on Warcraft Logs and stores it again with `{SET_CLIENT}`."
    except client_mod.ApiError as exc:
        data["error"] = str(exc)
    try:
        reading = ledger.Ledger(data_root).reading()
    except ledger.LedgerError as exc:
        reading = None
        notes.append(str(exc))
    if reading:
        data.update(points(reading, clock()))
        if not data["live"]:
            notes.append("the points are from the last answer Scryer had (read_at), not from now")
    else:
        notes.append("points: NOT MEASURED, no answer has been read")
    data["stored"] = stored_files(data_root)
    return envelope(data, source=SOURCE, verified="measured" if data["live"] else "unverified",
                    notes=notes, next_step=next_step)
