"""Warcraft Logs v2 API client: one guarded GraphQL request at a time.

Requests go only to /api/v2/client, /api/v2/user and /oauth/token on a Warcraft
Logs host. The user endpoint takes the user's own sign-in (signin.py makes it).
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
from dataclasses import dataclass, field, replace
from typing import Callable, Mapping, Protocol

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


class NotSignedIn(ApiError):
    """The user has not signed in, or the sign-in has ended."""


class GrantRefused(ApiError):
    """/oauth/token answered 400 or 401."""


class CostRefused(ApiError):
    """The query's known cost is above what the caller allowed. Not sent."""

    def __init__(self, msg: str, estimate: float):
        super().__init__(msg)
        self.estimate = estimate


class QueryError(ValueError):
    pass


# --- query guard ----------------------------------------------------------------


def with_budget(query: str, only_user_points: bool = False) -> str:
    """`query` with the rate limit fields added to its operation, and with the
    directive that lets it spend the signed-in user's points only.

    Accepts one read operation plus any fragments; refuses a mutation, a
    subscription, several operations and unbalanced text. The definitions are
    found by reading tokens, so a word inside a string, comment, field or
    argument is never mistaken for an operation."""
    depth, kind, start, end, operations, named = 0, None, None, None, 0, False
    for m in _LEX.finditer(query):
        t = m.group()
        if t[0] in '#,\ufeff' or t.isspace() or t[0] == '"' and len(t) > 1:
            continue
        if t == '"':
            raise QueryError("unterminated string")
        if kind is None:
            named = t != "{" if t in ("{", "query") else named      # a bare { } has no word to add to
            kind = "query" if t == "{" else t
            if kind in ("mutation", "subscription"):
                raise QueryError(f"only read queries are allowed, not a {kind}")
            if kind not in ("query", "fragment"):
                raise QueryError(f"expected a query, found {t!r}")
            operations += kind == "query"
        if t in "{([":
            if t == "{" and depth == 0 and kind == "query":
                start = m.start()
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
    # On lines of their own: the text before may end in a comment.
    head = query[:start]
    if only_user_points:
        head += f"\n{'' if named else 'query '}@onlySpendUserPoints "
    return f"{head}{query[start:end]}\n{BUDGET}\n{query[end:]}"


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


@dataclass(frozen=True)
class UserToken:
    """The user's own sign-in. expires is a UTC timestamp."""
    access: str = field(repr=False)
    expires: float
    refresh: str | None = field(default=None, repr=False)


class TokenStore(Protocol):
    """Where the user's sign-in is kept, per API client ID."""
    def load(self, client_id: str) -> UserToken | None: ...
    def save(self, client_id: str, token: UserToken) -> None: ...
    def delete(self) -> bool: ...


@dataclass
class Client:
    """Public data with the client credentials flow, whose token stays in
    memory; the user's own data with the sign-in in `user`."""
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    host: str = API_HOST
    transport: Transport = field(default=post, repr=False)
    clock: Callable[[], float] = field(default=time.time, repr=False)
    ledger: ledger_mod.Ledger | None = field(default=None, repr=False)
    user: TokenStore | None = field(default=None, repr=False)
    own_reports: set[str] = field(default_factory=set, repr=False)      # codes only the user's sign-in reads
    _token: str | None = field(default=None, init=False, repr=False)
    _expires: float = field(default=0.0, init=False, repr=False)

    def __post_init__(self):
        self.host = check_host(self.host)

    def token(self) -> str:
        if self._token and self.clock() < self._expires:
            return self._token
        try:
            got = self._grant("sign-in", grant_type="client_credentials")
        except GrantRefused as exc:
            raise SignInRefused(f"sign-in: Warcraft Logs refused the client ID or secret ({exc})") from None
        self._token, self._expires = got.access, got.expires - TOKEN_MARGIN
        return got.access

    def _grant(self, what: str, **form: str) -> UserToken:
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        r = self.transport(
            f"https://{API_HOST}/oauth/token",
            {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            urllib.parse.urlencode(form).encode())
        if r.status in (400, 401):
            raise GrantRefused(f"HTTP {r.status}")
        out = _json(r, what)
        access, life, refresh = (out.get(k) for k in ("access_token", "expires_in", "refresh_token"))
        if not isinstance(access, str) or not access:
            raise ApiError(f"{what}: the answer holds no access token")
        return UserToken(access, self.clock() + (ledger_mod.number(life) or 0),
                         refresh if isinstance(refresh, str) and refresh else None)

    # --- the user's own sign-in

    def user_from_code(self, code: str, redirect_uri: str) -> UserToken:
        """Trades the code of a sign-in for tokens and stores them."""
        try:
            got = self._grant("sign-in", grant_type="authorization_code", code=code, redirect_uri=redirect_uri)
        except GrantRefused as exc:
            raise NotSignedIn(f"Warcraft Logs refused the sign-in code ({exc})") from None
        self.user.save(self.client_id, got)
        return got

    def signed_in(self) -> bool:
        return self.user is not None and self.user.load(self.client_id) is not None

    def user_token(self) -> str:
        have = self.user.load(self.client_id) if self.user else None
        if have is None:
            raise NotSignedIn("the user is not signed in to Warcraft Logs")
        if self.clock() < have.expires - TOKEN_MARGIN:
            return have.access
        if have.refresh:
            try:
                got = self._grant("renewing the sign-in", grant_type="refresh_token", refresh_token=have.refresh)
            except GrantRefused:
                # Another Claude window may have renewed it in the meantime: a refresh token works once.
                now = self.user.load(self.client_id)
                if now and now.refresh != have.refresh and self.clock() < now.expires - TOKEN_MARGIN:
                    return now.access
            else:
                self.user.save(self.client_id, got if got.refresh else replace(got, refresh=have.refresh))
                return got.access
        self.user.delete()
        raise NotSignedIn("the user's sign-in to Warcraft Logs has ended")

    def _user_refused(self) -> None:
        """The user endpoint answered 401: the next query renews the sign-in."""
        have = self.user.load(self.client_id)
        if have and have.refresh and have.expires:
            self.user.save(self.client_id, replace(have, expires=0))
            raise ApiError("query: Warcraft Logs refused the user's access token (HTTP 401); the next call renews it")
        self.user.delete()
        raise NotSignedIn("the user's sign-in to Warcraft Logs was refused (HTTP 401)")

    # --- queries

    def query(self, query: str, variables: Mapping | None = None, *, database: bool = False,
              max_points: float | None = None, user: bool = False, only_user_points: bool = False) -> Result:
        """database: the query reads a field labelled [Database Points].
        max_points: the most the caller allows, from what the query cost before.
        user: ask as the signed-in user; only_user_points: and refuse to spend
        the API client's points on any field."""
        if only_user_points and not user:
            raise ValueError("only_user_points needs user")
        body = json.dumps({"query": with_budget(query, only_user_points),
                           "variables": dict(variables or {})}).encode()
        if self.ledger:
            self._check(query, database, max_points)
        r = self.transport(f"https://{self.host}/api/v2/{'user' if user else 'client'}",
                           {"Authorization": f"Bearer {self.user_token() if user else self.token()}",
                            "Content-Type": "application/json"}, body)
        if r.status == 401 and user:
            self._user_refused()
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
