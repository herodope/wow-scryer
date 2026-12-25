"""Warcraft Logs v2 API client: one guarded GraphQL request at a time.

Requests go only to /api/v2/client and /oauth/token on a Warcraft Logs host.
Redirects are refused, so the token never follows one. Nothing is retried.
With a ledger, a query is checked against the points left before it is sent.
Error messages never contain a token, a secret or a response body.
"""
from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Mapping

import scryer
from scryer.modules.logs import ledger as ledger_mod
from scryer.modules.logs.refs import check_host

API_HOST = "www.warcraftlogs.com"       # the one address the API documentation gives
TIMEOUT = 30
TOKEN_MARGIN = 60                       # seconds before expiry a token counts as expired
BUDGET_ALIAS = "scryerBudget"
# currentRequest is this query's own cost: total, application, user and database points.
BUDGET = (f"{BUDGET_ALIAS}: rateLimitData {{ limitPerHour pointsSpentThisHour pointsResetIn "
          "databaseLimitPerHour databasePointsSpentThisHour currentRequest }")
KEPT_HEADERS = ("cache-control", "expires", "etag", "age", "retry-after")

_LEX = re.compile(r'"""(?:\\"""|(?!""").)*"""'      # block string
                  r'|"(?:\\.|[^"\\\n])*"'           # string
                  r'|\#[^\n]*|[\s,\ufeff]+|[A-Za-z_]\w*|.', re.S)


class ApiError(Exception):
    pass


class LimitReached(ApiError):
    """The hourly points are spent. retry_after is in seconds, or None."""

    def __init__(self, msg: str, retry_after: int | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class SignInRefused(ApiError):
    pass


class CostRefused(ApiError):
    """The query's known cost is above what the caller allowed. Not sent."""

    def __init__(self, msg: str, estimate: float):
        super().__init__(msg)
        self.estimate = estimate


class QueryError(ValueError):
    pass


# --- query guard ----------------------------------------------------------------


def with_budget(query: str) -> str:
    """`query` with the rate limit fields added to its operation.

    Accepts one read operation plus any fragments; refuses a mutation, a
    subscription, several operations and unbalanced text. The definitions are
    found by reading tokens, so a word inside a string, comment, field or
    argument is never mistaken for an operation."""
    depth, kind, end, operations = 0, None, None, 0
    for m in _LEX.finditer(query):
        t = m.group()
        if t[0] in '#,\ufeff' or t.isspace() or t[0] == '"' and len(t) > 1:
            continue
        if t == '"':
            raise QueryError("unterminated string")
        if kind is None:
            kind = "query" if t == "{" else t
            if kind in ("mutation", "subscription"):
                raise QueryError(f"only read queries are allowed, not a {kind}")
            if kind not in ("query", "fragment"):
                raise QueryError(f"expected a query, found {t!r}")
            operations += kind == "query"
        if t in "{([":
            depth += 1
        elif t in "})]":
            depth -= 1
            if depth < 0:
                raise QueryError("unbalanced brackets")
            if depth == 0 and t == "}":
                if kind == "query":
                    end = m.start()
                kind = None
    if depth or kind is not None:
        raise QueryError("the query is incomplete")
    if operations != 1:
        raise QueryError(f"expected exactly one query, found {operations}")
    # On its own line: the text before may end in a comment.
    return f"{query[:end]}\n{BUDGET}\n{query[end:]}"


# --- HTTP -----------------------------------------------------------------------


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]          # lower-case names
    body: bytes


Transport = Callable[[str, Mapping[str, str], bytes], Response]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post(url: str, headers: Mapping[str, str], body: bytes) -> Response:
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "User-Agent": f"scryer/{scryer.__version__}", "Accept": "application/json", **headers})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as r:
            return Response(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
    except urllib.error.HTTPError as exc:
        with exc:
            return Response(exc.code, {k.lower(): v for k, v in exc.headers.items()}, b"")
    except (urllib.error.URLError, OSError) as exc:
        why = getattr(exc, "reason", None) or type(exc).__name__
        raise ApiError(f"no answer from {urllib.parse.urlsplit(url).hostname}: {why}") from None


def _json(r: Response, what: str) -> dict:
    if r.status == 429:
        after = r.headers.get("retry-after", "")
        raise LimitReached(f"{what}: rate limit reached (HTTP 429)",
                           int(after) if after.isdigit() else None)
    if r.status != 200:
        raise ApiError(f"{what}: HTTP {r.status}")
    try:
        out = json.loads(r.body)
    except ValueError:
        out = None
    if not isinstance(out, dict):
        raise ApiError(f"{what}: the answer is not a JSON object")
    return out


@dataclass(frozen=True)
class Result:
    data: dict | None
    errors: list[str]
    budget: dict | None                 # the fields of BUDGET
    headers: dict[str, str]             # KEPT_HEADERS only

    @property
    def points(self) -> float | None:
        """What this query cost, or None when the answer does not say."""
        request = (self.budget or {}).get("currentRequest")
        return ledger_mod.number(request.get("total")) if isinstance(request, dict) else None


@dataclass
class Client:
    """Public data with the client credentials flow. The token stays in memory."""
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    host: str = API_HOST
    transport: Transport = field(default=post, repr=False)
    clock: Callable[[], float] = field(default=time.time, repr=False)
    ledger: ledger_mod.Ledger | None = field(default=None, repr=False)
    _token: str | None = field(default=None, init=False, repr=False)
    _expires: float = field(default=0.0, init=False, repr=False)

    def __post_init__(self):
        self.host = check_host(self.host)

    def token(self) -> str:
        if self._token and self.clock() < self._expires:
            return self._token
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        r = self.transport(
            f"https://{API_HOST}/oauth/token",
            {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            b"grant_type=client_credentials")
        if r.status == 401:
            raise SignInRefused("sign-in: Warcraft Logs refused the client ID or secret (HTTP 401)")
        out = _json(r, "sign-in")
        token, life = out.get("access_token"), out.get("expires_in")
        if not isinstance(token, str) or not token:
            raise ApiError("sign-in: the answer holds no access token")
        self._token = token
        self._expires = self.clock() + (life if isinstance(life, (int, float)) else 0) - TOKEN_MARGIN
        return token

    def query(self, query: str, variables: Mapping | None = None, *, database: bool = False,
              max_points: float | None = None) -> Result:
        """database: the query reads a field labelled [Database Points].
        max_points: the most the caller allows, from what the query cost before."""
        body = json.dumps({"query": with_budget(query), "variables": dict(variables or {})}).encode()
        if self.ledger:
            self._check(query, database, max_points)
        r = self.transport(f"https://{self.host}/api/v2/client",
                           {"Authorization": f"Bearer {self.token()}",
                            "Content-Type": "application/json"}, body)
        if r.status == 401:
            self._token = None              # the next query signs in again
            raise ApiError("query: Warcraft Logs refused the access token (HTTP 401)")
        try:
            out = _json(r, "query")
        except LimitReached as exc:
            if self.ledger and exc.retry_after:
                self._ledger(self.ledger.block, exc.retry_after, self.clock())
            raise
        data = out.get("data")
        budget = data.pop(BUDGET_ALIAS, None) if isinstance(data, dict) else None
        budget = budget if isinstance(budget, dict) else None
        if self.ledger and budget:
            self._ledger(self.ledger.record, query, budget, self.clock())
        errors = [str(e.get("message", "unknown error")) if isinstance(e, dict) else str(e)
                  for e in out.get("errors") or []]
        return Result(data, errors, budget,
                      {k: r.headers[k] for k in KEPT_HEADERS if k in r.headers})

    def _check(self, query: str, database: bool, max_points: float | None) -> None:
        now = self.clock()
        try:
            self.ledger.check(query, now, database=database, max_points=max_points)
        except ledger_mod.Spent as exc:
            raise LimitReached(f"not sent: {exc}", None if exc.resets is None
                               else max(0, round(exc.resets - now))) from None
        except ledger_mod.TooDear as exc:
            raise CostRefused(f"not sent: {exc}", exc.estimate) from None
        except ledger_mod.LedgerError as exc:
            raise ApiError(f"not sent: {exc}") from None

    @staticmethod
    def _ledger(write, *args) -> None:
        try:
            write(*args)
        except ledger_mod.LedgerError as exc:
            raise ApiError(f"the query was sent, but its points were not recorded: {exc}") from None
