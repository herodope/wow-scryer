"""One tool call's reads of the API: the cache first, then a query.

Keeps what the call cost and how old its data is, and turns every refusal
into the error answer the tools return.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Mapping

from scryer.core.envelope import envelope
from scryer.modules.logs import cache as cache_mod
from scryer.modules.logs import client as client_mod
from scryer.modules.logs import credentials, ledger, refs

SET_CLIENT = "python -m scryer.modules.logs.probe set-client"
SIGN_IN = "python -m scryer.modules.logs.probe sign-in"
SOURCE = f"Warcraft Logs API v2 ({client_mod.API_HOST})"

_clients: dict[tuple[str, str, str], client_mod.Client] = {}     # keeps the token between calls


class NoClient(Exception):
    pass


class LogsError(Exception):
    """A refusal the caller can act on."""

    def __init__(self, msg: str, next_step: str | None = None, **data):
        super().__init__(msg)
        self.next_step, self.data = next_step, data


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
        _clients[key] = client_mod.Client(*stored, ledger=ledger.Ledger(data_root),
                                           user=credentials.UserStore())
    return _clients[key]


class Api:
    def __init__(self, data_root: Path, cache_mb: int, client: client_mod.Client | None = None,
                 clock: Callable[[], float] | None = None):
        self.root = Path(data_root)
        self.cache = cache_mod.Cache(self.root, cache_mb)
        self._client = client
        self.clock = clock or (client.clock if client else time.time)
        self.points: float | None = 0       # None: an answer did not say what it cost
        self.sent = 0
        self.as_user = False                # queries go out with the user's own sign-in
        self.read_at: float | None = None   # the oldest answer used

    def key(self, query: str, variables: Mapping, revision: int | None = None) -> str:
        return cache_mod.key(client_mod.API_HOST, query, variables, revision)

    def _seen(self, ts: float) -> None:
        self.read_at = ts if self.read_at is None else min(self.read_at, ts)

    def kept(self, key: str):
        hit = self.cache.get(key, self.clock())
        if hit is None:
            return None
        self._seen(hit.stored)
        return hit.value

    @property
    def client(self) -> client_mod.Client:
        if self._client is None:
            self._client = shared_client(self.root)
            if self._client is None:
                raise NoClient("no Warcraft Logs API client is stored")
        return self._client

    def query(self, query: str, variables: Mapping, max_points: float | None = None) -> client_mod.Result:
        r = self.client.query(query, variables, max_points=max_points, user=self.as_user)
        self.sent += 1
        self.points = None if self.points is None or r.points is None else round(self.points + r.points, 2)
        self._seen(self.clock())
        return r

    def facts(self) -> dict:
        """What every answer states about its data."""
        return {"cached": self.sent == 0, "points_spent": self.points,
                "read_at": ledger.clock_time(self.read_at)}


def next_step(exc: Exception) -> str | None:
    if isinstance(exc, LogsError):
        return exc.next_step
    if isinstance(exc, NoClient):
        return (f"The user stores their own Warcraft Logs API client with `{SET_CLIENT}` from the "
                "Scryer folder. Never ask for the ID or secret in chat.")
    if isinstance(exc, credentials.CredentialError):
        return f"The user stores the API client again with `{SET_CLIENT}`."
    if isinstance(exc, client_mod.NotSignedIn):
        return f"The user signs in again with `{SIGN_IN}` from the Scryer folder."
    if isinstance(exc, client_mod.LimitReached):
        return "Send no more queries before the reset; tell the user when it is."
    if isinstance(exc, client_mod.CostRefused):
        return "Tell the user what it costs and pass max_points only when they agree."
    if isinstance(exc, client_mod.SignInRefused):
        return (f"The user checks the API client on Warcraft Logs and stores it again with "
                f"`{SET_CLIENT}`.")
    return None


ERRORS = (LogsError, NoClient, credentials.CredentialError, client_mod.ApiError, refs.RefError,
          cache_mod.CacheError)


def error(exc: Exception, api: Api | None = None) -> dict:
    data = {"error": str(exc), **(exc.data if isinstance(exc, LogsError) else {})}
    if isinstance(exc, client_mod.LimitReached) and exc.retry_after is not None:
        data["retry_in_s"] = exc.retry_after
    if isinstance(exc, client_mod.CostRefused):
        data["estimate"] = exc.estimate
    if api and api.sent:
        data["points_spent"] = api.points
    return envelope(data, source=SOURCE, verified="unverified", next_step=next_step(exc))
