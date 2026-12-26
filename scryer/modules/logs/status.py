"""logs_status (state of the API client and of the user's sign-in, points left this hour, stored files) and
logs_cache_purge."""
from __future__ import annotations

import time
from pathlib import Path

from scryer.core.config import DEFAULT_LOGS_CACHE_MB
from scryer.core.envelope import envelope
from scryer.modules.logs import access
from scryer.modules.logs import cache as cache_mod
from scryer.modules.logs import client as client_mod
from scryer.modules.logs import credentials, ledger, refs

QUERY = "{ rateLimitData { limitPerHour } }"      # the client adds every field it reads


USER_QUERY = "{ rateLimitData { userHasRemainingPoints userPointsResetIn } }"


def user_state(client: client_mod.Client) -> tuple[dict, float | None]:
    """The user's own sign-in, and what checking it cost."""
    if not client.signed_in():
        return {"signed_in": False, "sign_in_with": access.SIGN_IN}, 0
    r = client.query(USER_QUERY, user=True)
    limits = (r.data or {}).get("rateLimitData") or {}
    have = client.user.load(client.client_id)
    out = {"signed_in": True, "until": ledger.clock_time(have.expires) if have else None,
           "renews_itself": bool(have and have.refresh),
           "has_points_left": limits.get("userHasRemainingPoints"),
           "points_reset_in_s": limits.get("userPointsResetIn")}
    if r.errors:
        out["error"] = "; ".join(r.errors)[:300]
    return out, r.points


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


def logs_status(data_root: Path, client: client_mod.Client | None = None,
                cache_mb: int = DEFAULT_LOGS_CACHE_MB) -> dict:
    data = {"api_client": "stored", "signed_in": None, "access": "public reports", "live": False,
            "host": client_mod.API_HOST, "source_url": f"https://{client_mod.API_HOST}",
            "private": False, "cached": False, "points_spent": 0}
    notes: list[str] = []
    failed = None
    clock = client.clock if client else time.time
    try:
        client = client or access.shared_client(data_root)
        if client is None:
            raise access.NoClient("no Warcraft Logs API client is stored")
        result = client.query(QUERY)
        data |= {"signed_in": True, "points_spent": result.points, "live": result.budget is not None}
        if result.errors:
            notes.append("the API reported: " + "; ".join(result.errors))
        if result.budget is None:
            data["error"] = "the answer held no rate limit fields"
        try:
            data["user"], spent = user_state(client)
        except (credentials.CredentialError, client_mod.ApiError) as exc:
            data["user"], spent = {"signed_in": False if isinstance(exc, client_mod.NotSignedIn) else None,
                                   "error": str(exc), "sign_in_with": access.SIGN_IN}, 0
        if data["user"]["signed_in"]:
            data["access"] = "public reports and the user's own private reports"
        data["points_spent"] = (None if spent is None or data["points_spent"] is None
                                else round(data["points_spent"] + spent, 2))
    except (access.NoClient, credentials.CredentialError, client_mod.ApiError) as exc:
        failed, data["error"] = exc, str(exc)
        if isinstance(exc, access.NoClient):
            data["api_client"] = "none stored"
        elif isinstance(exc, credentials.CredentialError):
            data["api_client"] = "unreadable"
        elif isinstance(exc, client_mod.SignInRefused):
            data["signed_in"] = False
        elif isinstance(exc, client_mod.LimitReached) and exc.retry_after is not None:
            data["retry_in_s"] = exc.retry_after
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
    try:
        data["cache"] = cache_mod.Cache(data_root, cache_mb).stats()
    except cache_mod.CacheError as exc:
        notes.append(str(exc))
    data["stored"] = stored_files(data_root)
    return envelope(data, source=access.SOURCE, verified="measured" if data["live"] else "unverified",
                    notes=notes, next_step=access.next_step(failed) if failed else None)


def logs_cache_purge(data_root: Path, scope: str, cache_mb: int = DEFAULT_LOGS_CACHE_MB) -> dict:
    """scope: 'all', or the link or code of one report."""
    store = cache_mod.Cache(data_root, cache_mb)
    try:
        if scope.strip().lower() == "all":
            data = {"scope": "all", "bytes_deleted": store.purge_all()}
        else:
            code = refs.parse(scope).code
            data = {"scope": code, "entries_deleted": store.drop_report(code)}
    except (refs.RefError, cache_mod.CacheError) as exc:
        return envelope({"error": str(exc)}, source=str(cache_mod.FILE), verified="unverified",
                        next_step="scope is 'all' or a report link or code."
                        if isinstance(exc, refs.RefError) else None)
    return envelope(data, source=str(cache_mod.FILE), verified="measured", notes=[
        "answers only: the points ledger, the probe's files, the API client and the sign-in stay "
        "(probe forget-client deletes them all)"])
