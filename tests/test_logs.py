"""logs module: report links, the query guard, the API client, stored
credentials, the sign-in, the point ledger, the tools, the combat log index, logs_local_parse and logs_vs_sim. No live API calls, no sim runs; every combat log line
is synthetic."""
from __future__ import annotations

import contextlib
import ctypes
import importlib
import io
import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scryer.core import registry
from scryer.modules.logs import client as C
from scryer.modules import logs
from scryer.modules.logs import access, buffs, cache, combatlog, credentials, events, formats, ledger, localparse, names, people, probe, rankings, refs, reports, rotation, signin, status, tables, versus

CODE = "aBcDeFgH12345678"
SECRET, TOKEN = "s3cr3t-value", "t0ken-value"


class TestModule(unittest.TestCase):
    def test_active(self):
        reg = registry.discover()
        registry.collect_tools(reg, SimpleNamespace(config=None, config_error=None))
        self.assertEqual((reg.modules["logs"].state, reg.modules["logs"].reason), ("active", ""))

    def test_register(self):
        host = registry.ToolHost("logs", SimpleNamespace(config=None, config_error="no config"))
        logs.register(host)
        self.assertEqual([(t.name, t.read_only, t.open_world, t.destructive) for t in host.tools],
                         [("logs_status", True, True, False), ("logs_report", True, True, False),
                          ("logs_table", True, True, False), ("logs_events", True, True, False),
                          ("logs_rankings", True, True, False), ("logs_character", True, True, False),
                          ("logs_guild", True, True, False), ("logs_local_parse", True, False, False),
                          ("logs_vs_sim", True, True, False),
                          ("logs_cache_purge", False, False, True)])
        self.assertEqual(host.tools[0].fn()["data"], {"error": "no config"})


class TestRefs(unittest.TestCase):
    def test_links_and_codes(self):
        base = f"https://forever.warcraftlogs.com/reports/{CODE}"
        for text, fight in ((CODE, None), (base, None), (base + "/", None), (base + "#fight=7", 7),
                            (base + "?fight=7&type=damage-done", 7),
                            (base + "#fight=last&type=healing", "last"),
                            (base.removeprefix("https://"), None)):
            with self.subTest(text):
                r = refs.parse(text)
                self.assertEqual((r.code, r.host, r.fight), (CODE, refs.DEFAULT_HOST, fight))
        self.assertEqual(refs.parse(base + "#fight=7").url, base + "#fight=7")

    def test_refused(self):
        for text in ("", "short", f"https://example.com/reports/{CODE}",
                     f"https://warcraftlogs.com.example.com/reports/{CODE}",
                     f"https://evilwarcraftlogs.com/reports/{CODE}",
                     f"https://warcraftlogs.com@example.com/reports/{CODE}",
                     f"ftp://www.warcraftlogs.com/reports/{CODE}",
                     "https://www.warcraftlogs.com/character/us/x/y",
                     f"https://www.warcraftlogs.com/reports/{CODE}#fight=x"):
            with self.subTest(text), self.assertRaises(refs.RefError):
                refs.parse(text)


class TestQueryGuard(unittest.TestCase):
    def test_budget_goes_into_the_operation(self):
        frag = "fragment F on Report { title }"
        for q in ("{ a }", "query Q($v: [Int!] = [1], $o: In = {a: 1}) @d(x: 1) { a(b: $v) }",
                  "{ a # }\n}", '{ a(b: "}") }', '{ a(b: """ } " \\""" """) }'):
            for text in (q, f"{q} {frag}", f"{frag} {q}"):
                with self.subTest(text):
                    out = C.with_budget(text)
                    self.assertEqual(out.replace(f"\n{C.BUDGET}\n", ""), text)
                    self.assertNotIn(C.BUDGET, out[out.find(frag):][:len(frag)] if frag in out else "")

    def test_user_points_directive(self):
        frag = "fragment F on Report { title }"
        for q, want in (("{ a }", "query @onlySpendUserPoints { a }"),
                        ("query($v: Int) { a }", "query($v: Int) @onlySpendUserPoints { a }"),
                        ("query Q($o: In = {a: 1}) { a }", "query Q($o: In = {a: 1}) @onlySpendUserPoints { a }"),
                        ("# {\nquery { a }", "# {\nquery @onlySpendUserPoints { a }"),
                        (f"{frag} {{ a }}", f"{frag} query @onlySpendUserPoints {{ a }}")):
            with self.subTest(q):
                got = C.with_budget(q, True).replace(C.BUDGET, "")
                self.assertEqual(got.split(), want.split())

    def test_words_are_not_operations(self):
        C.with_budget('query mutation { mutation(subscription: "mutation { x }") } # mutation')

    def test_refused(self):
        for q in ("", "mutation { a }", "# c\nmutation M { a }", "{ a } mutation { b }",
                  "subscription { a }", "{ a } { b }", "fragment F on X { a }", "{ a", "{ a } }",
                  '{ a(b: "x) }', "type X { a: Int }"):
            with self.subTest(q), self.assertRaises(C.QueryError):
                C.with_budget(q)


class Fake:
    """A transport that answers sign-in, then the queued responses."""

    def __init__(self, *responses, life=3600):
        self.queue, self.calls, self.life = list(responses), [], life

    def __call__(self, url, headers, body):
        self.calls.append((url, dict(headers), body))
        if url.endswith("/oauth/token"):
            return C.Response(200, {}, json.dumps({"access_token": TOKEN, "expires_in": self.life}).encode())
        return self.queue.pop(0)


def answer(data, headers=None, **extra):
    return C.Response(200, headers or {}, json.dumps({"data": data, **extra}).encode())


class TestClient(unittest.TestCase):
    def client(self, *responses, now=None, **kw):
        self.fake = Fake(*responses, **kw)
        return C.Client("id", SECRET, transport=self.fake, clock=lambda: now[0] if now else 0)

    def test_query(self):
        budget = {"limitPerHour": 1000, "pointsSpentThisHour": 2, "pointsResetIn": 60}
        c = self.client(answer({"a": 1, C.BUDGET_ALIAS: budget},
                               {"cache-control": "no-cache, private", "set-cookie": "x"}),
                        answer(None, errors=[{"message": "bad field"}]))
        r = c.query("{ a }")
        self.assertEqual((r.data, r.budget, r.errors), ({"a": 1}, budget, []))
        self.assertEqual(r.headers, {"cache-control": "no-cache, private"})
        self.assertEqual(c.query("{ b }").errors, ["bad field"])
        self.assertEqual([u for u, _, _ in self.fake.calls], [
            "https://www.warcraftlogs.com/oauth/token",
            "https://www.warcraftlogs.com/api/v2/client",
            "https://www.warcraftlogs.com/api/v2/client"])

    def test_token_renewed_near_expiry(self):
        now = [0]
        c = self.client(now=now, life=100)
        c.token()
        now[0] = 100 - C.TOKEN_MARGIN - 1
        c.token()
        self.assertEqual(len(self.fake.calls), 1)
        now[0] += 1
        c.token()
        self.assertEqual(len(self.fake.calls), 2)

    def test_failures_stop_and_leak_nothing(self):
        leaky = f"{TOKEN} {SECRET}".encode()
        for resp, exc in ((C.Response(429, {"retry-after": "90"}, leaky), C.LimitReached),
                          (C.Response(500, {}, leaky), C.ApiError),
                          (C.Response(302, {"location": "https://example.com"}, b""), C.ApiError),
                          (C.Response(200, {}, leaky), C.ApiError)):
            c = self.client(resp)
            with self.subTest(resp.status), self.assertRaises(exc) as cm:
                c.query("{ a }")
            self.assertEqual(len(self.fake.calls), 2, "no retry")
            for text in (str(cm.exception), repr(c)):
                self.assertNotIn(TOKEN, text)
                self.assertNotIn(SECRET, text)
            if exc is C.LimitReached:
                self.assertEqual(cm.exception.retry_after, 90)

    def test_refused_token_is_dropped(self):
        c = self.client(C.Response(401, {}, TOKEN.encode()), answer({"a": 1}))
        with self.assertRaisesRegex(C.ApiError, "access token"):
            c.query("{ a }")
        self.assertEqual(c.query("{ a }").data, {"a": 1})
        self.assertEqual(sum(u.endswith("/oauth/token") for u, _, _ in self.fake.calls), 2)

    def test_other_hosts_refused(self):
        with self.assertRaises(refs.RefError):
            C.Client("id", SECRET, host="example.com")

    def test_probe_keeps_no_secret_and_no_report(self):
        report = {"title": "Private raid", "fights": [{"name": "Some Boss"}] * 3,
                  "zone": {"id": 7, "name": "Raid"}}
        c = self.client(answer({"x": 1}), answer({"worldData": {"zones": [{"name": "Some Zone"}]}}),
                        answer({"reportData": {"report": report}}),
                        answer({"worldData": {"zone": {"id": 7}}}), answer({"__schema": {}}))
        with tempfile.TemporaryDirectory() as tmp:
            found = probe.run(c, Path(tmp), refs.parse(CODE))
            text = "".join(p.read_text(encoding="utf-8") for p in Path(tmp).iterdir())
            (Path(tmp) / "formats.json").write_text("{}", encoding="utf-8")
            self.assertEqual(probe.forget(Path(tmp)), list(probe.FILES))
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual((len(found["zones"]["worldData"]["zones"]), found["fight_count"]), (1, 3))
        self.assertEqual((found["report_zone"]["id"], found["zone_by_id"]), (7, {"id": 7}))
        self.assertEqual(json.loads(self.fake.calls[4][2])["variables"], {"id": 7})
        for word in (TOKEN, SECRET, CODE, "Private raid", "Some Boss"):
            self.assertNotIn(word, text)

    def test_probe_reports_a_failed_call(self):
        c = self.client(answer({"x": 1}), answer({}), C.Response(403, {}, b""))
        with tempfile.TemporaryDirectory() as tmp:
            found = probe.run(c, Path(tmp), None)
        self.assertIn("failed", found["calls"]["schema"])
        self.assertEqual(found["zones"], {})

    def test_probe_stops_at_a_refused_sign_in(self):
        calls = []

        def refuse(url, headers, body):
            calls.append(url)
            return C.Response(401, {}, SECRET.encode())

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(C.ApiError, "refused the client ID or secret") as cm:
                probe.run(C.Client("id", SECRET, transport=refuse), Path(tmp), None)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(len(calls), 1)
        self.assertNotIn(SECRET, str(cm.exception))

    def test_special_keys_at_the_hidden_prompt(self):
        for raw in (SECRET, f"\xe0H{SECRET}", f"\xe0H\xe0R{SECRET}\x00;", f" {SECRET} "):
            with self.subTest(raw):
                self.assertEqual(probe.typed(raw), SECRET)

    def test_client_id_is_not_shown(self):
        self.assertNotIn("my-client", repr(C.Client("my-client", SECRET)))


USER, REFRESH = "us3r-token", "r3fresh-token"


class Store:
    """A sign-in store in memory."""

    def __init__(self, token=None):
        self.token = token

    def load(self, client_id):
        return self.token

    def save(self, client_id, token):
        self.token = token

    def delete(self):
        had, self.token = self.token is not None, None
        return had


def grant(access=USER, life=1000, refresh=REFRESH, status=200):
    return C.Response(status, {}, json.dumps({"access_token": access, "expires_in": life,
                                              "refresh_token": refresh}).encode())


class TestUserToken(unittest.TestCase):
    def client(self, store, *responses):
        """Every response is queued, the token endpoint's too."""
        self.calls, queue = [], list(responses)

        def send(url, headers, body):
            self.calls.append((url.rsplit("/", 1)[1], headers, body))
            got = queue.pop(0)
            return got() if callable(got) else got

        return C.Client("id", SECRET, transport=send, clock=lambda: T0, user=store)

    def form(self, i=0):
        return dict(urllib.parse.parse_qsl(self.calls[i][2].decode()))

    def test_code_is_traded_and_stored(self):
        c = self.client(Store(), grant())
        c.user_from_code("the code&x", "http://localhost/cb")
        self.assertEqual(c.user.token, C.UserToken(USER, T0 + 1000, REFRESH))
        self.assertEqual(self.form(), {"grant_type": "authorization_code", "code": "the code&x",
                                       "redirect_uri": "http://localhost/cb"})
        self.assertTrue(self.calls[0][1]["Authorization"].startswith("Basic "))
        for text in (repr(c), repr(c.user.token)):
            for word in (USER, REFRESH, SECRET):
                self.assertNotIn(word, text)

    def test_user_endpoint(self):
        c = self.client(Store(C.UserToken(USER, T0 + 1000)), answer({"a": 1}))
        c.query("{ a }", user=True)
        self.assertEqual((self.calls[0][0], self.calls[0][1]["Authorization"]), ("user", f"Bearer {USER}"))
        self.assertNotIn(b"onlySpend", self.calls[0][2])
        with self.assertRaises(ValueError):
            c.query("{ a }", only_user_points=True)

    def test_renewed_near_its_end(self):
        for new, kept in (("r2", "r2"), (None, REFRESH)):
            c = self.client(Store(C.UserToken("old", T0 + C.TOKEN_MARGIN, REFRESH)), grant("new", refresh=new),
                            answer({}))
            with self.subTest(new):
                c.query("{ a }", user=True)
                self.assertEqual(self.form(), {"grant_type": "refresh_token", "refresh_token": REFRESH})
                self.assertEqual(self.calls[1][1]["Authorization"], "Bearer new")
                self.assertEqual(c.user.token, C.UserToken("new", T0 + 1000, kept))

    def test_another_window_renewed_it(self):
        store = Store(C.UserToken("old", T0, REFRESH))

        def refuse():
            store.token = C.UserToken("theirs", T0 + 1000, "r2")
            return grant(status=400)

        c = self.client(store, refuse, answer({}))
        c.query("{ a }", user=True)
        self.assertEqual(self.calls[1][1]["Authorization"], "Bearer theirs")

    def test_ended(self):
        for token, *responses in ((None,), (C.UserToken(USER, T0),),
                                  (C.UserToken(USER, T0, REFRESH), grant(status=401)),
                                  (C.UserToken(USER, T0 + 1000), C.Response(401, {}, USER.encode()))):
            c = self.client(Store(token), *responses)
            with self.subTest(token), self.assertRaises(C.NotSignedIn) as cm:
                c.query("{ a }", user=True)
            self.assertFalse(c.signed_in())
            self.assertIn("sign-in", access.next_step(cm.exception))
            for word in (USER, REFRESH, SECRET):
                self.assertNotIn(word, str(cm.exception))

    def test_a_failed_renewal_keeps_the_sign_in(self):
        c = self.client(Store(C.UserToken(USER, T0, REFRESH)), C.Response(503, {}, b""))
        with self.assertRaises(C.ApiError):
            c.query("{ a }", user=True)
        self.assertTrue(c.signed_in())

    def test_a_refused_token_is_renewed_by_the_next_query(self):
        c = self.client(Store(C.UserToken(USER, T0 + 1000, REFRESH)), C.Response(401, {}, b""), grant("new"),
                        answer({"a": 1}))
        with self.assertRaisesRegex(C.ApiError, "renews"):
            c.query("{ a }", user=True)
        self.assertEqual(len(self.calls), 1, "no retry")
        self.assertEqual(c.query("{ a }", user=True).data, {"a": 1})


class TestSignIn(unittest.TestCase):
    def setUp(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://localhost:{self.port}/cb"

    def get(self, query, path="/cb", host="127.0.0.1"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://{host}:{self.port}{path}?{query}", timeout=5) as r:
                return r.status, r.read().decode(), r.headers
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode(), exc.headers

    def wait(self, *visits, wait=5.0):
        self.seen, threads = [], []

        def go():
            for v in visits:
                self.seen.append(self.get(*v))

        def start():
            threads.append(threading.Thread(target=go))
            threads[0].start()

        try:
            return signin.wait_for_code(signin.redirect(self.url), "st", start, wait)
        finally:
            threads[0].join()

    def test_redirect_urls(self):
        for url, hosts, port, path in (("http://localhost", ("127.0.0.1", "::1"), 80, "/"),
                                       (signin.REDIRECT, ("127.0.0.1", "::1"), 47615, "/callback"),
                                       ("http://127.0.0.1:81/a/b", ("127.0.0.1",), 81, "/a/b"),
                                       ("http://[::1]:81", ("::1",), 81, "/")):
            self.assertEqual(signin.redirect(url), signin.Redirect(url, hosts, port, path))
        for url in ("", "localhost", "https://localhost/", "http://example.com/", "http://localhost.example.com/",
                    "http://localhost@example.com/", "http://x@localhost/", "http://localhost:0/", "http://localhost:x/",
                    "http://localhost:99999/", "http://localhost/?a=1", "http://localhost/#a", "http://0.0.0.0/"):
            with self.subTest(url), self.assertRaises(signin.SignInError):
                signin.redirect(url)

    def test_only_our_answer_counts(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = self.wait(("code=evil&state=no",), ("code=evil",), ("code=evil&state=st&state=st",),
                             ("code=evil&state=%C3%A9",), ("code=evil&state=st", "/other"), ("code=c%2F1&state=st",))
        self.assertEqual(code, "c/1")
        self.assertEqual([s for s, _, _ in self.seen], [400, 400, 400, 400, 404, 200])
        self.assertEqual(self.seen[-1][2]["Cache-Control"], "no-store")
        self.assertEqual(err.getvalue(), "")
        for _, body, _ in self.seen:
            for word in ("evil", "c/1", "st&"):
                self.assertNotIn(word, body)

    def test_not_allowed(self):
        with self.assertRaisesRegex(signin.SignInError, "not allowed"):
            self.wait(("error=access_denied&state=st",))

    def test_no_answer(self):
        with self.assertRaisesRegex(signin.SignInError, "no answer"):
            self.wait(wait=0.3)
        with socket.socket() as s:                  # the port is free again
            s.bind(("127.0.0.1", self.port))

    def test_port_in_use(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", self.port))
            s.listen()
            with self.assertRaisesRegex(signin.SignInError, "--redirect"):
                signin.wait_for_code(signin.redirect(self.url), "st", self.fail)

    def test_sign_in(self):
        opened, threads, sent = [], [], []

        def browser(url):
            opened.append(url)
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            threads.append(threading.Thread(target=self.get, args=(f"code=abc&state={q['state']}",)))
            threads[0].start()
            return True

        c = C.Client("my-client", SECRET, clock=lambda: T0, user=Store(),
                     transport=lambda u, h, b: sent.append((u, b)) or grant())
        got = signin.sign_in(c, self.url, browser, 5)
        threads[0].join()
        self.assertEqual(got, c.user.token)
        url = urllib.parse.urlsplit(opened[0])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", C.API_HOST, "/oauth/authorize"))
        q = dict(urllib.parse.parse_qsl(url.query))
        self.assertGreater(len(q.pop("state")), 40)
        self.assertEqual(q, {"client_id": "my-client", "redirect_uri": self.url, "response_type": "code",
                             "scope": "view-user-profile view-private-reports"})
        self.assertNotIn(SECRET, opened[0])
        self.assertIn(b"code=abc", sent[0][1])

    def test_command_shows_no_token(self):
        c = C.Client("my-client", SECRET, clock=lambda: T0, user=Store())
        out = io.StringIO()
        with (mock.patch.object(probe.config_mod, "load", return_value=SimpleNamespace(data_root=".")),
              mock.patch.object(access, "shared_client", return_value=c),
              mock.patch.object(signin, "sign_in", return_value=C.UserToken(USER, T0, REFRESH)),
              contextlib.redirect_stdout(out)):
            self.assertEqual(probe.main(["sign-in"]), 0)
        self.assertIn("Signed in until", out.getvalue())
        for word in (USER, REFRESH, SECRET, "my-client"):
            self.assertNotIn(word, out.getvalue())


T0 = 1.8e9         # Windows cannot turn times near 0 into local time


def budget(spent=1, total=1, limit=1000, db_limit=250, db_spent=0, database=None, left=600):
    request = {"application": 0, "total": total}
    if database is not None:
        request["database"] = database
    return {"limitPerHour": limit, "pointsSpentThisHour": spent, "pointsResetIn": left,
            "databaseLimitPerHour": db_limit, "databasePointsSpentThisHour": db_spent,
            "currentRequest": request}


class TestLedger(unittest.TestCase):
    Q, OTHER = "{ a }", "{ b }"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = [T0]
        self.ledger = ledger.Ledger(self.root)

    def client(self, *responses):
        self.fake = Fake(*responses)
        return C.Client("id", SECRET, transport=self.fake, clock=lambda: self.now[0],
                        ledger=self.ledger)

    def test_app_points(self):
        for spent, sent in ((0, True), (790, True), (810, True), (999, True), (999.5, False),
                            (1000, False)):
            with self.subTest(spent):
                self.ledger.record(self.Q, budget(spent), T0)
                if sent:
                    self.ledger.check(self.OTHER, T0)
                    continue
                with self.assertRaises(ledger.Spent) as cm:
                    self.ledger.check(self.OTHER, T0)
                self.assertEqual(cm.exception.resets, T0 + 600)
                self.ledger.check(self.OTHER, T0 + 600)     # the hour is over

    def test_database_points(self):
        for spent, sent in ((0, True), (199, True), (200, False), (250, False)):
            with self.subTest(spent):
                self.ledger.record(self.Q, budget(db_spent=spent), T0)
                self.ledger.check(self.OTHER, T0)     # the other points still work
                if sent:
                    self.ledger.check(self.OTHER, T0, database=True)
                else:
                    with self.assertRaisesRegex(ledger.Spent, "database points"):
                        self.ledger.check(self.OTHER, T0, database=True)

    def test_a_query_that_cost_database_points_counts_as_one(self):
        self.ledger.record(self.Q, budget(db_spent=195, database=5), T0)
        with self.assertRaises(ledger.Spent):
            self.ledger.check(self.Q, T0)

    def test_own_cost_is_added_to_the_reading(self):
        # The live answers: 7.22 read by a query that cost 2.21, then 9.43 by the next one.
        self.ledger.record(self.Q, budget(7.22, 2.21), T0)
        self.assertAlmostEqual(self.ledger.reading().spent, 9.43 - ledger.MIN_COST)

    def test_dear_query(self):
        self.assertIsNone(self.ledger.estimate(self.Q))
        self.ledger.check(self.Q, T0, max_points=1)   # its cost is not known yet
        self.ledger.record(self.Q, budget(1, 150), T0)
        self.ledger.record(self.Q, budget(150, 120), T0)
        self.assertEqual(self.ledger.estimate("{\n  a }"), 150)
        for allowed in (None, 149):
            with self.subTest(allowed), self.assertRaises(ledger.TooDear) as cm:
                self.ledger.check(self.Q, T0, max_points=allowed)
            self.assertEqual(cm.exception.estimate, 150)
        self.ledger.check(self.Q, T0, max_points=150)

    def test_refused_query_is_not_sent(self):
        c = self.client(answer({C.BUDGET_ALIAS: budget(1000)}))
        self.assertEqual(c.query(self.Q).points, 1)
        sent = len(self.fake.calls)
        with self.assertRaisesRegex(C.LimitReached, "not sent") as cm:
            c.query(self.OTHER)
        self.assertEqual((cm.exception.retry_after, len(self.fake.calls)), (600, sent))

    def test_dear_query_is_not_sent(self):
        c = self.client(answer({C.BUDGET_ALIAS: budget(1, 150)}), answer({C.BUDGET_ALIAS: budget(151, 150)}))
        c.query(self.Q)
        with self.assertRaises(C.CostRefused):
            c.query(self.Q)
        self.assertEqual(c.query(self.Q, max_points=200).points, 150)

    def test_a_429_stops_every_window(self):
        with self.assertRaises(C.LimitReached):
            self.client(C.Response(429, {"retry-after": "90"}, b"")).query(self.Q)
        other = self.client(answer({C.BUDGET_ALIAS: budget()}))
        with self.assertRaises(C.LimitReached) as cm:
            other.query(self.Q)
        self.assertEqual((cm.exception.retry_after, self.fake.calls), (90, []))
        self.now[0] += 90
        other.query(self.Q)
        self.assertIsNone(self.ledger.reading().blocked_until)

    def test_answer_without_rate_limit_fields(self):
        c = self.client(answer(None, errors=[{"message": "x"}]), answer({C.BUDGET_ALIAS: {"currentRequest": 3}}))
        self.assertIsNone(c.query(self.Q).points)
        self.assertIsNone(self.ledger.reading())
        self.assertIsNone(c.query(self.Q).points)
        self.ledger.check(self.Q, T0, database=True)

    def test_no_query_or_variables_in_the_file(self):
        self.client(answer({C.BUDGET_ALIAS: budget()})).query("{ secretField }", {"code": CODE})
        raw = (self.root / ledger.FILE).read_bytes()
        for word in (CODE, "secretField", SECRET, TOKEN):
            self.assertNotIn(word.encode(), raw)

    def test_unusable_file(self):
        self.ledger.path.parent.mkdir()
        self.ledger.path.write_bytes(b"not a database, but long enough to be read as one" * 20)
        with self.assertRaisesRegex(C.ApiError, "ledger"):
            self.client().query(self.Q)
        self.assertEqual(self.fake.calls, [])

    def test_forget_deletes_it(self):
        self.ledger.record(self.Q, budget(), T0)
        folder = self.ledger.path.parent
        self.assertEqual(probe.forget(folder), [ledger.FILE.name])
        self.assertEqual(list(folder.iterdir()), [])


class TestStatus(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def status(self, *responses, now=T0, transport=None):
        self.fake = transport or Fake(*responses)
        c = C.Client("my-client", SECRET, transport=self.fake, clock=lambda: now,
                     ledger=ledger.Ledger(self.root))
        out = status.logs_status(self.root, c)
        for word in (SECRET, TOKEN, "my-client"):
            self.assertNotIn(word, json.dumps(out))
        return out

    def test_live(self):
        out = self.status(answer({C.BUDGET_ALIAS: budget(11.44, limit=3600)}))
        d = out["data"]
        self.assertEqual((out["verified"], d["live"], d["signed_in"], d["points_spent"]),
                         ("measured", True, True, 1))
        self.assertEqual(d["points"], {"limit": 3600, "spent": 11.44, "left": 3588.56})
        self.assertEqual(d["database_points"], {"limit": 250, "spent": 0, "left": 250, "refused_from": 200})
        self.assertEqual(d["resets_in_s"], 600)
        self.assertEqual(list(d["stored"]["files"]), [ledger.FILE.name])
        self.assertGreater(d["stored"]["bytes"], 0)

    def test_limit_spent_shows_the_last_reading(self):
        self.status(answer({C.BUDGET_ALIAS: budget(1000)}))
        out = self.status(now=T0 + 100)
        d = out["data"]
        self.assertEqual((self.fake.calls, d["live"], d["retry_in_s"], d["points"]["left"]),
                         ([], False, 500, 0))
        self.assertEqual((out["verified"], d["points_spent"]), ("unverified", 0))

    def test_an_old_reading_is_not_shown_as_use(self):
        self.status(answer({C.BUDGET_ALIAS: budget(500)}))
        d = self.status(C.Response(500, {}, b""), now=T0 + 8000)["data"]
        self.assertEqual(d["points"], {"limit": 1000, "spent": None, "left": None})
        self.assertIsNone(d["resets_at"])

    def test_user_sign_in(self):
        limits = {"userHasRemainingPoints": True, "userPointsResetIn": 50}
        for token, resp, want, spent in (
                (None, None, {"signed_in": False, "sign_in_with": access.SIGN_IN}, 1),
                (C.UserToken(USER, T0 + 1000, REFRESH), answer({"rateLimitData": limits, C.BUDGET_ALIAS: budget()}),
                 {"signed_in": True, "until": ledger.clock_time(T0 + 1000), "renews_itself": True,
                  "has_points_left": True, "points_reset_in_s": 50}, 2),
                (C.UserToken(USER, T0 + 1000), C.Response(401, {}, USER.encode()),
                 {"signed_in": False, "error": "the user's sign-in to Warcraft Logs was refused (HTTP 401)",
                  "sign_in_with": access.SIGN_IN}, 1)):
            fake = Fake(answer({C.BUDGET_ALIAS: budget()}), resp)
            c = C.Client("my-client", SECRET, transport=fake, clock=lambda: T0, ledger=ledger.Ledger(self.root),
                         user=Store(token))
            out = status.logs_status(self.root, c)
            with self.subTest(want):
                self.assertEqual((out["data"]["user"], out["data"]["points_spent"]), (want, spent))
                self.assertEqual("own private" in out["data"]["access"], want["signed_in"])
                for word in (USER, REFRESH, SECRET, "my-client"):
                    self.assertNotIn(word, json.dumps(out))

    def test_refused_sign_in(self):
        out = self.status(transport=lambda *a: C.Response(401, {}, SECRET.encode()))
        self.assertIs(out["data"]["signed_in"], False)
        self.assertNotIn("points", out["data"])
        self.assertIn("NOT MEASURED", out["notes"][0])

    def test_nothing_stored(self):
        with mock.patch.object(credentials, "load", return_value=None):
            out = status.logs_status(self.root)
        self.assertEqual((out["data"]["api_client"], out["data"]["stored"]["bytes"]), ("none stored", 0))
        self.assertIn("set-client", out["next_step"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_shared_client_follows_the_stored_one(self):
        self.addCleanup(access._clients.clear)
        with mock.patch.object(credentials, "load", return_value=("id", SECRET)):
            first = access.shared_client(self.root)
            self.assertIs(access.shared_client(self.root), first)
        with mock.patch.object(credentials, "load", return_value=("id", "new")):
            self.assertIsNot(access.shared_client(self.root), first)
        with mock.patch.object(credentials, "load", return_value=None):
            self.assertIsNone(access.shared_client(self.root))
        self.assertEqual(access._clients, {})


def fight(ident, name, start, end, **kw):
    return {"id": ident, "name": name, "encounterID": 0, "originalEncounterID": None, "difficulty": 3,
            "kill": None, "startTime": start, "endTime": end, "inProgress": False,
            "completeRaid": False, "size": 10, "bossPercentage": None, "fightPercentage": None,
            "friendlyPlayers": [1, 2], **kw}


def report(age_s=9000.0, **kw):
    """A report whose last event is age_s before T0."""
    end = (T0 - age_s) * 1000
    return {"code": CODE, "title": "Raid", "visibility": "public", "revision": 1,
            "startTime": end - 3e6, "endTime": end, "archiveStatus": {"isArchived": False, "isAccessible": True},
            "zone": {"id": 7, "name": "Den"},
            "fights": [fight(1, "Rats", 0, 9000),
                       fight(2, "First Boss", 10000, 70000, encounterID=11, kill=False, bossPercentage=40.5,
                             fightPercentage=40.5),
                       fight(3, "First Boss", 80000, 170000, encounterID=11, kill=True),
                       fight(4, "Second Boss", 200000, 230000, originalEncounterID=12, kill=False)],
            "masterData": {"abilities": [{"gameID": 116, "name": "Frostbolt"}, {"gameID": 205, "name": "Frostbolt"},
                                         {"gameID": 133, "name": "Fireball"}],
                           "actors": [
                {"id": 1, "gameID": 9, "name": "Ann", "type": "Player", "subType": "Mage", "petOwner": None,
                 "server": "Here"},
                {"id": 2, "gameID": 8, "name": "Bob", "type": "Player", "subType": "Hunter", "petOwner": None,
                 "server": None},
                {"id": 3, "gameID": 77, "name": "Cat", "type": "Pet", "subType": "Pet", "petOwner": 2,
                 "server": None},
                {"id": 4, "gameID": 500, "name": "Rat", "type": "NPC", "subType": "NPC", "petOwner": None,
                 "server": None},
                {"id": 5, "gameID": 501, "name": "First Boss", "type": "NPC", "subType": "Boss",
                 "petOwner": None, "server": None}]}, **kw}


def report_answer(r, cost=1.01, **extra):
    return answer({"reportData": {"report": r}, C.BUDGET_ALIAS: budget(1, cost)}, **extra)


def table_answer(table, revision=1, visibility="public"):
    return report_answer({"revision": revision, "visibility": visibility, "table": {"data": table}}, 2)


class LogsCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = [T0]
        self.cfg = SimpleNamespace(data_root=self.root, logs_cache_mb=5)
        # No client data here: the names are the report's own.
        p = mock.patch("scryer.modules.logs.names.builds_mod.source",
                       side_effect=names.builds_mod.BuildError("none"))
        p.start()
        self.addCleanup(p.stop)

    def api(self, *responses, cache_mb=5):
        self.fake = Fake(*responses)
        return access.Api(self.root, cache_mb, C.Client("id", SECRET, transport=self.fake,
                                                        clock=lambda: self.now[0]))

    @property
    def queries(self):
        return sum(u.endswith("/api/v2/client") for u, _, _ in self.fake.calls)


class TestCache(LogsCase):
    def store(self, cap_mb=5):
        return cache.Cache(self.root, cap_mb)

    def test_expiry(self):
        c = self.store()
        c.put("a", {"x": 1}, T0, report="r", revision=1, ttl=300)
        c.put("b", [2], T0, report="r", revision=1, ttl=None)
        self.assertEqual(c.get("a", T0 + 299), cache.Hit({"x": 1}, T0))
        self.assertIsNone(c.get("a", T0 + 300))
        self.assertEqual(c.get("b", T0 + 1e9).value, [2])

    def test_least_recently_used_goes_first(self):
        c = self.store(1)
        for i, k in enumerate("abc"):
            c.put(k, os.urandom(200_000).hex(), T0 + i, report=k, revision=1, ttl=None)
        c.get("a", T0 + 5)
        for i, k in enumerate("defg"):
            c.put(k, os.urandom(200_000).hex(), T0 + 6 + i, report=k, revision=1, ttl=None)
        self.assertIsNone(c.get("b", T0 + 20))
        self.assertIsNotNone(c.get("g", T0 + 20))
        self.assertLessEqual(c.stats()["bytes"], c.cap)

    def test_zero_keeps_nothing(self):
        c = self.store(0)
        self.assertFalse(c.put("a", 1, T0, report="r", revision=1, ttl=None))
        self.assertFalse(c.path.exists())

    def test_dropped_report_leaves_no_bytes(self):
        c = self.store()
        with mock.patch.object(cache.zlib, "compress", side_effect=lambda b: b):
            c.put("a", "find-me" * 50, T0, report="r1", revision=1, ttl=None)
            c.put("b", "other", T0, report="r2", revision=1, ttl=None)
        self.assertIn(b"find-me", c.path.read_bytes())
        self.assertEqual(c.drop_report("r1"), 1)
        self.assertNotIn(b"find-me", c.path.read_bytes())
        self.assertEqual(c.stats()["entries"], 1)

    def test_key_parts(self):
        base = cache.key("h", "{ a }", {"x": 1}, 1)
        self.assertEqual(base, cache.key("h", "{\n a }", {"x": 1}, 1))
        for other in (("g", "{ a }", {"x": 1}, 1), ("h", "{ b }", {"x": 1}, 1), ("h", "{ a }", {"x": 2}, 1),
                      ("h", "{ a }", {"x": 1}, 2), ("h", "{ a }", {"x": 1}, 1, "user")):
            self.assertNotEqual(base, cache.key(*other))

    def test_purge(self):
        c = self.store()
        for r in (CODE, "b" * 16):
            c.put(r, 1, T0, report=r, revision=1, ttl=None)
        out = status.logs_cache_purge(self.root, f"https://www.warcraftlogs.com/reports/{CODE}")
        self.assertEqual((out["data"]["entries_deleted"], c.stats()["entries"]), (1, 1))
        self.assertIn("error", status.logs_cache_purge(self.root, "everything")["data"])
        self.assertGreater(status.logs_cache_purge(self.root, "all")["data"]["bytes_deleted"], 0)
        self.assertFalse(c.path.exists())
        self.assertEqual(status.logs_cache_purge(self.root, "all")["data"]["bytes_deleted"], 0)


class TestReport(LogsCase):
    def report(self, *responses, link=CODE, cache_mb=5, **kw):
        out = reports.logs_report(self.cfg, link, api=self.api(*responses, cache_mb=cache_mb), **kw)
        for word in (SECRET, TOKEN):
            self.assertNotIn(word, json.dumps(out))
        return out

    def test_report(self):
        out = self.report(report_answer(report()))
        d = out["data"]
        self.assertEqual((d["source_url"], d["private"], d["cached"], d["points_spent"]),
                         (f"https://forever.warcraftlogs.com/reports/{CODE}", False, False, 1.01))
        self.assertEqual([(f["id"], f.get("kill"), f["duration_s"]) for f in d["fights"]],
                         [(2, False, 60), (3, True, 90), (4, False, 30)])
        self.assertEqual(d["fights"][0]["boss_health_pct"], 40.5)
        self.assertEqual((d["fights"][2]["encounter_id"], d["fights"][2]["counted_as_trash"]), (12, True))
        self.assertEqual(d["trash_fights_left_out"], 1)
        self.assertEqual(d["players"][0], {"id": 1, "name": "Ann", "class": "Mage", "server": "Here"})
        self.assertEqual(d["pets"], [{"id": 3, "name": "Cat", "owner": "Bob"}])
        self.assertEqual([n["name"] for n in d["npcs"]], ["First Boss", "Rat"])

    def test_old_report_is_kept(self):
        self.report(report_answer(report()))
        self.now[0] += 1e7
        d = self.report()["data"]
        self.assertEqual((d["cached"], d["points_spent"], self.queries, len(d["fights"])), (True, 0, 0, 3))
        self.assertEqual(d["read_at"], ledger.clock_time(T0))
        d = self.report(report_answer(report()), refresh=True)["data"]
        self.assertEqual((d["cached"], self.queries), (False, 1))

    def test_live_report_is_kept_for_minutes(self):
        busy = report()
        busy["fights"][-1]["inProgress"] = True
        for r in (report(age_s=60), busy):
            with self.subTest(r["endTime"]):
                self.report(report_answer(r), refresh=True)
                self.now[0] += reports.LIVE_TTL - 1
                self.assertTrue(self.report()["data"]["cached"])
                self.now[0] += 1
                self.assertFalse(self.report(report_answer(r))["data"]["cached"])

    def test_not_kept(self):
        for r, mb in ((report(visibility="private"), 5), (report(), 0)):
            with self.subTest(mb):
                self.report(report_answer(r), cache_mb=mb)
                self.assertFalse(self.report(report_answer(r), cache_mb=mb)["data"]["cached"])

    def test_unlisted_is_marked(self):
        out = self.report(report_answer(report(visibility="unlisted")))
        self.assertTrue(out["data"]["private"])
        self.assertIn(reports.UNLISTED_NOTE, out["notes"])

    def own(self, responses, token=C.UserToken(USER, T0 + 1000), client=None, call=None):
        api = self.api(*responses)
        if client:
            client.transport = self.fake
            api._client = client
        api._client.user = Store(token)
        out = call(api) if call else reports.logs_report(self.cfg, CODE, api=api)
        for word in (SECRET, TOKEN, USER, REFRESH):
            self.assertNotIn(word, json.dumps(out))
        self.paths = [u.rsplit("/", 1)[1] for u, _, _ in self.fake.calls if "/api/" in u]
        self.c = api._client
        return out

    @staticmethod
    def own_answer(owner=5, me=5, **kw):
        return answer({"userData": {"currentUser": {"id": me}}, C.BUDGET_ALIAS: budget(1, 1.01),
                       "reportData": {"report": report(owner={"id": owner}, **{"visibility": "private", **kw})}})

    NONE = {"reportData": {"report": None}, C.BUDGET_ALIAS: budget()}
    REFUSED = [{"message": "You do not have permission to view this report."}]

    def test_own_private_report(self):
        out = self.own([answer(self.NONE, errors=self.REFUSED), self.own_answer()])
        d = out["data"]
        self.assertEqual((self.paths, d["private"], d["visibility"], d["cached"], d["points_spent"]),
                         (["client", "user"], True, "private", False, 2.01))
        self.assertIn(reports.UNLISTED_NOTE, out["notes"])
        self.assertNotIn("owner", json.dumps(d["fights"]) + str(d.keys()))
        # From now on the public API is not asked, and the table is read as the user too.
        got = self.own([self.own_answer(), table_answer({"entries": [], "totalTime": 1}, visibility="private")],
                       client=self.c, call=lambda api: tables.logs_table(self.cfg, CODE, fights="3", api=api))
        self.assertEqual((self.paths, got["data"]["private"], got["data"]["points_spent"]),
                         (["user", "user"], True, 3.01))
        self.assertEqual(cache.Cache(self.root, 5).stats()["entries"], 0)

    def test_private_reports_of_others_are_refused(self):
        for owner, me in ((6, 5), (6, None), (None, None)):
            with self.subTest((owner, me)):
                out = self.own([answer(self.NONE, errors=self.REFUSED), self.own_answer(owner, me)])
                self.assertIn("not uploaded by the signed-in user", out["data"]["error"])
                for word in ("Raid", "Ann", "First Boss"):
                    self.assertNotIn(word, json.dumps(out))
                self.assertEqual(self.c.own_reports, set())

    def test_nobody_can_read_it(self):
        out = self.own([answer(self.NONE), answer(self.NONE)])
        self.assertIn("also not to the signed-in user", out["data"]["error"])
        out = self.own([answer(self.NONE)], token=None)
        self.assertIn(access.SIGN_IN, out["next_step"])
        self.assertEqual(self.paths, ["client"])

    def test_public_reports_do_not_use_the_sign_in(self):
        self.own([report_answer(report())])
        self.assertEqual(self.paths, ["client"])

    def test_probe_user_points(self):
        api = self.api(self.own_answer())
        api._client.user = Store(C.UserToken(USER, T0 + 1000))
        out = probe.user_points(api._client, refs.parse(CODE))
        self.assertEqual((out["report_read"], out["own_report"], out["cost"]["total"]), (True, True, 1.01))
        self.assertIn(b"@onlySpendUserPoints", self.fake.calls[0][2])
        self.assertNotIn("Raid", json.dumps(out))

    def test_a_report_gone_private_leaves_the_cache(self):
        self.report(report_answer(report()))
        out = self.report(report_answer(None, errors=[{"message": "You do not have permission"}]), refresh=True)
        self.assertIn("permission", out["data"]["error"])
        self.assertEqual(cache.Cache(self.root, 5).stats()["entries"], 0)

    def test_new_revision_drops_the_old_answers(self):
        self.report(report_answer(report()))
        cache.Cache(self.root, 5).put("t", 1, T0, report=CODE, revision=1, ttl=None)
        self.report(report_answer(report(revision=2)), refresh=True)
        self.assertIsNone(cache.Cache(self.root, 5).get("t", T0))

    def test_errors(self):
        self.assertIn("error", self.report(link="nonsense")["data"])
        self.assertEqual(self.queries, 0)
        out = self.report(C.Response(429, {"retry-after": "9"}, b""))
        self.assertEqual(out["data"]["retry_in_s"], 9)
        with mock.patch.object(credentials, "load", return_value=None):
            out = reports.logs_report(self.cfg, CODE)
        self.assertIn("set-client", out["next_step"])

    def test_name_labels(self):
        n = names.Names(self.cfg)
        n._con, n.client = True, lambda kind, ident: {116: "Frostbolt", 1: "Old Spell"}.get(ident)
        for args, want in ((("spell", 116, "Frostbolt (Rank 1)"), {}), (("spell", 1, "Melee"), {}),
                           (("spell", -32, "Melee"), {}), (("spell", 9, "New"), {"name_from": "report"}),
                           (("spell", 116, "Icebolt"), {"client_name": "Frostbolt"}),
                           (("npc", 1, "Rat"), {"client_name": "Old Spell"})):
            with self.subTest(args):
                self.assertEqual(n.label(*args), want)

    def test_client_names(self):
        class Db(names.Names):
            def __init__(self, cfg):
                super().__init__(cfg)
                self._con, self.build = True, "1.2.3.4"

            def client(self, kind, ident):
                return {("encounter", 11): "First Boss", ("npc", 500): "Big Rat"}.get((kind, ident))

        with mock.patch.object(reports, "Names", Db):
            d = self.report(report_answer(report()))["data"]
        self.assertNotIn("name_from", d["fights"][0])
        self.assertEqual(d["fights"][2]["name_from"], "report")
        self.assertEqual({n["name"]: n.get("client_name") for n in d["npcs"]},
                         {"First Boss": None, "Rat": "Big Rat"})


class TestPick(unittest.TestCase):
    def ids(self, text, link=None):
        return [f["id"] for f in reports.pick_fights(report(), text, link)]

    def test_fights(self):
        for text, want in (("kills", [3]), ("wipes", [2, 4]), ("encounters", [2, 3, 4]), ("last", [4]),
                           ("all", [1, 2, 3, 4]), ("3, 1", [1, 3]), (" 2 ", [2])):
            with self.subTest(text):
                self.assertEqual(self.ids(text), want)
        self.assertEqual((self.ids("", 3), self.ids("", "last"), self.ids("2", 3)), ([3], [4], [2]))

    def test_fights_refused(self):
        for text in ("", "9", "2;3", "boss"):
            with self.subTest(text), self.assertRaises(access.LogsError):
                self.ids(text)

    def test_actors_and_abilities(self):
        r = report()
        self.assertEqual((reports.actor_id(r, "ann"), reports.actor_id(r, "4")), (1, 4))
        self.assertEqual((reports.ability_id(r, "fireball"), reports.ability_id(r, "205")), (133, 205))
        with self.assertRaises(access.LogsError) as cm:
            reports.ability_id(r, "Frostbolt")
        self.assertEqual(len(cm.exception.data["matches"]), 2)
        with self.assertRaises(access.LogsError) as cm:
            reports.actor_id(r, "boss")
        self.assertEqual(cm.exception.data["similar"], [{"name": "First Boss", "id": 5}])


class TestTables(LogsCase):
    def fetch(self, *responses, r=None, fights="3", **variables):
        r = r or report()
        self.a = self.api(*responses)
        return tables.fetch(self.a, refs.parse(CODE), r, reports.pick_fights(r, fights),
                            {**tables.DEFAULTS, **variables})

    def test_kept_by_its_arguments(self):
        self.assertEqual(self.fetch(table_answer({"entries": [1]})), {"entries": [1]})
        self.assertEqual(self.fetch(), {"entries": [1]})
        self.assertEqual(self.a.facts()["points_spent"], 0)
        self.fetch(table_answer({"entries": [2]}), filter="ability.id = 116")
        sent = json.loads(self.fake.calls[-1][2])["variables"]
        self.assertEqual((sent["filter"], sent["fights"]), ("ability.id = 116", [3]))

    def test_not_kept(self):
        busy = report()
        busy["fights"][2]["inProgress"] = True
        self.fetch(table_answer({"entries": []}), r=busy)
        self.fetch(table_answer({"entries": []}, visibility="private"), type="Casts")
        self.assertEqual(cache.Cache(self.root, 5).stats()["entries"], 0)

    def test_refused_answers(self):
        for resp in (table_answer({}, revision=2), report_answer({"revision": 1, "table": [1]}),
                     report_answer(None), report_answer({"revision": 1, "table": {"data": {}}},
                                                        errors=[{"message": "bad filter"}])):
            with self.assertRaises(access.LogsError):
                self.fetch(resp)
        self.assertEqual(cache.Cache(self.root, 5).stats()["entries"], 0)

    def table(self, data, kind="DamageDone", **kw):
        a = self.api(report_answer(report()), table_answer(data))
        a.cache.purge_all()
        out = tables.logs_table(self.cfg, CODE, kind, kw.pop("fights", "3"), api=a, **kw)
        if self.fake.calls:
            self.sent = json.loads(self.fake.calls[-1][2])["variables"]
        return out

    ANN = {"name": "Ann", "id": 1, "guid": 9, "type": "Mage", "icon": "Mage-Frost", "itemLevel": 60,
           "total": 9000, "activeTime": 45000, "gear": [{"id": 1}],
           "abilities": [{"guid": 116, "name": "Frostbolt (Rank 1)", "total": 5000, "type": 16}],
           "targets": [{"name": "First Boss", "total": 9000, "type": "Boss"}]}
    BOB = {"name": "Bob", "id": 2, "guid": 8, "type": "Hunter", "icon": "Hunter", "total": 27000,
           "totalReduced": 26000, "activeTime": 90000, "abilities": []}

    def test_actor_rows(self):
        d = self.table({"entries": [self.ANN, self.BOB, {**self.BOB, "id": 3, "total": 0}],
                        "totalTime": 90000})["data"]
        self.assertEqual(d["totals"], {"rows": 36000})
        self.assertEqual([r["name"] for r in d["rows"]], ["Bob", "Ann"])
        self.assertEqual(d["rows"][0], {"name": "Bob", "id": 2, "type": "Hunter", "total": 27000,
                                        "per_second": 300.0, "share_pct": 75.0, "total_reduced": 26000,
                                        "active_pct": 100.0})
        self.assertEqual(d["rows"][1]["top_abilities"],
                         [{"name": "Frostbolt (Rank 1)", "spell_id": 116, "total": 5000}])
        self.assertEqual((d["rows"][1]["spec"], d["points_spent"], d["source_url"][-8:]), ("Frost", 3.01, "#fight=3"))

    def test_counts_have_no_rate(self):
        d = self.table({"entries": [self.ANN], "totalTime": 90000}, "Casts")["data"]
        self.assertNotIn("per_second", d["rows"][0])

    def test_spell_rows(self):
        row = {"name": "Frostbolt (Rank 1)", "guid": 116, "actorName": "Ann", "total": 100, "uses": 4,
               "hitCount": 3, "critHitCount": 1, "missCount": 1, "uptime": 1500,
               "missdetails": [{"type": "Resist", "count": 1, "total": 0}],
               "hitdetails": [{"type": "Hit", "count": 2}, {"type": "Critical Hit", "count": 1}]}
        d = self.table({"entries": [row], "totalTime": 1000}, view="ability")["data"]
        self.assertEqual(d["rows"], [{
            "name": "Frostbolt (Rank 1)", "spell_id": 116, "actor": "Ann", "total": 100, "per_second": 100.0,
            "share_pct": 100.0, "uses": 4, "hits": 3, "crits": 1, "misses": 1, "miss_kinds": {"Resist": 1},
            "hit_kinds": {"Hit": 2, "Critical Hit": 1}, "uptime_s": 1.5}])
        self.assertEqual(self.sent["view"], "Ability")

    def test_auras_deaths_threat(self):
        aura = {"name": "Chill", "guid": 6136, "totalUptime": 45000, "totalUses": 2, "bands": [{}]}
        d = self.table({"auras": [aura], "totalTime": 90000}, "debuffs")["data"]
        self.assertEqual(d["rows"], [{"name": "Chill", "spell_id": 6136, "uptime_pct": 50.0,
                                      "uptime_s": 45.0, "uses": 2}])
        self.assertNotIn("totals", d)
        death = {"name": "Ann", "id": 1, "type": "Mage", "icon": "Mage-Frost", "timestamp": 100500, "fight": 3,
                 "damage": {"total": 50, "abilities": [], "sources": [{"name": "First Boss", "total": 50}]},
                 "healing": {"total": 0}, "deathWindow": 2000, "overkill": 7,
                 "killingBlow": {"name": "Melee", "guid": 1}}
        d = self.table({"entries": [death]}, "Deaths")["data"]["rows"][0]
        self.assertEqual((d["at_s"], d["killing_blow"], d["damage_taken"], d["top_sources"]),
                         (20.5, {"name": "Melee", "spell_id": 1}, 50, [{"name": "First Boss", "total": 50}]))
        t = {"name": "Ann", "id": 1, "type": "Mage", "totalUptime": 3000,
             "targets": [{"name": "Rat", "id": 4, "totalUptime": 3000, "bands": []}]}
        d = self.table({"threat": [t], "totalTime": 9}, "Threat")["data"]["rows"][0]
        self.assertEqual((d["uptime_s"], d["targets"]), (3.0, [{"name": "Rat", "id": 4, "uptime_s": 3.0}]))

    def test_dispels(self):
        row = {"name": "Blight", "guid": 9, "spellsBegun": 5, "spellsCompleted": 2, "spellsInterrupted": 3,
               "missedCasts": [{}], "details": [
                   {"name": "Ann", "id": 1, "total": 1, "actors": [{"name": "Bob", "total": 1}],
                    "abilities": [{"name": "Cleanse", "total": 1}]},
                   {"name": "Bob", "id": 2, "total": 2, "actors": [], "abilities": []}]}
        out = self.table({"entries": [{"entries": [row]}], "totalTime": 9}, "Dispels")
        self.assertEqual(out["data"]["rows"], [{
            "name": "Blight", "spell_id": 9, "total": 3, "begun": 5, "completed": 2, "by": [
                {"name": "Bob", "id": 2, "total": 2, "with": {}, "on": {}},
                {"name": "Ann", "id": 1, "total": 1, "with": {"Cleanse": 1}, "on": {"Bob": 1}}]}])
        self.assertEqual(out["data"]["totals"], {"rows": 3})
        self.assertIn(tables.STOPPED_NOTE, out["notes"])
        d = self.table({"entries": [{"entries": []}], "totalTime": 9}, "Interrupts")["data"]
        self.assertEqual((d["rows"], d.get("error")), ([], None))

    def test_summary(self):
        ann = {k: self.ANN[k] for k in ("name", "id", "type", "icon", "total")}
        d = self.table({"totalTime": 90000, "composition": [{**ann, "specs": [{"spec": "Frost", "role": "dps"}]}],
                        "damageDone": [ann], "healingDone": [], "damageTaken": [{"name": "Melee", "guid": 1, "total": 90}],
                        "deathEvents": [{**ann, "deathTime": 1000, "ability": {"name": "Melee", "guid": 1}}]},
                       "Summary")["data"]
        self.assertEqual((d["players"][0]["role"], d["damage_done"][0]["per_second"]), ("dps", 100.0))
        self.assertEqual((d["damage_taken_by_ability"][0]["total"], d["deaths"][0]["at_s"]), (90, 1.0))

    def test_unknown_formats_show_no_numbers(self):
        for kind, data in (("DamageDone", {}), ("DamageDone", {"entries": [{"name": "Ann", "id": 1}]}),
                           ("DamageDone", {"entries": ["x"]}), ("Buffs", {"auras": [{"name": "A"}]}),
                           ("Resources", {"resources": [{"name": "Mana"}]}), ("Interrupts", {"entries": [{}]}),
                           ("Survivability", {"actortotals": [1]}), ("Threat", {"entries": []}),
                           ("Summary", {"composition": [{"name": "Ann", "specs": 3}]}),
                           ("Deaths", {"entries": [{"name": "Ann", "timestamp": 1, "fight": 99}]})):
            with self.subTest(kind=kind, data=data):
                d = self.table(data, kind)["data"]
                self.assertIn("not in a format", d["error"])
                self.assertNotIn("rows", d)

    def test_arguments(self):
        d = self.table({"entries": [], "totalTime": 1}, source="ann", target="4", ability="fireball",
                       enemies=True, filter_=" type = 'cast' ", source_auras="1,2", until_deaths=2,
                       fights="kills")["data"]
        self.assertEqual((d["rows"], d["totals"]), ([], {}))
        want = {"side": "Enemies", "source": 1, "target": 4, "ability": 133, "filter": "type = 'cast'",
                "sourceAuras": "1,2", "deaths": 2}
        self.assertEqual(d["filters"], want)
        self.assertEqual({k: self.sent[k] for k in want}, want)

    def test_refused_before_the_table_is_asked_for(self):
        for kw in ({"fights": ""}, {"source": "Nobody"}, {"view": "sideways"}):
            with self.subTest(kw):
                self.assertIn("error", self.table({}, **kw)["data"])
                self.assertLessEqual(self.queries, 1)
        a = self.api(report_answer(report(archiveStatus={"isArchived": True, "isAccessible": False})))
        a.cache.purge_all()
        self.assertIn("archived", tables.logs_table(self.cfg, CODE, fights="3", api=a)["data"]["error"])

    def test_long_table_is_cut(self):
        rows = [{**self.ANN, "id": i, "total": i} for i in range(1, 51)]
        out = self.table({"entries": rows, "totalTime": 1})
        self.assertEqual((out["truncated"], len(out["data"]["rows"]), out["data"]["rows_in_all"]),
                         (True, tables.ROWS, {"rows": 50}))
        self.assertEqual(out["data"]["totals"]["rows"], sum(range(1, 51)))
        self.assertEqual(len(self.table({"entries": rows, "totalTime": 1}, full=True)["data"]["rows"]), 50)

    def test_probe_reads_every_kind_once(self):
        n = len(tables.TYPES) + 2
        api = self.api(report_answer(report()), *[table_answer({"entries": [1], "totalTime": 5})] * n)
        rows = probe.read_tables(api, refs.parse(CODE), "")
        self.assertEqual((len(rows), rows[1]["points"], rows[1]["keys"]),
                         (n + 1, 2, {"entries": "list[1]", "totalTime": "int"}))
        self.assertEqual(self.queries, n + 1)

    def test_probe_formats(self):
        who = {"id": 70, "name": "Ann Ace", "classID": 4, "hidden": False, "guilds": [{"id": 90}],
               "server": {"slug": "here", "region": {"slug": "US"}}}
        page = lambda after: {"reportData": {"report": {"events": {  # noqa: E731
            "data": [{"timestamp": 80005, "type": "cast", "sourceID": 1}], "nextPageTimestamp": after}}}}
        api = self.api(
            report_answer(report()),
            answer({"worldData": {"encounter": {"characterRankings": {"rankings": [
                {"name": "Ann Ace", "class": "Mage", "spec": "Frost", "amount": 5.5}]}}},
                C.BUDGET_ALIAS: budget(1, 3)}),
            *[answer({})] * 3, answer(None, errors=[{"message": "no classes"}]),
            answer({"reportData": {"report": {"guild": None, "rankedCharacters": [{**who, "id": 69, "hidden": True},
                                                                                  who]}}}),
            *[answer({})] * 5,
            answer({"guildData": {"guild": {"name": "Us", "server": who["server"]}}}),
            *[answer({})] * 5, answer(page(80100)), answer(page(None)), answer({}))
        got = formats.run(api, refs.parse(CODE), "3")
        self.assertEqual(self.fake.queue, [])
        sent = [json.loads(b)["variables"] for u, _, b in self.fake.calls[2:]]
        self.assertEqual((sent[1]["class"], sent[1]["spec"]), ("Mage", "Frost"))
        self.assertEqual(sent[6], {"a": "Ann Ace", "b": "Ann-Ace", "c": "AnnAce", "server": "here", "region": "US"})
        self.assertEqual([v["id"] for v in sent if "id" in v], [70] * 4 + [90] * 5)
        self.assertEqual([v["start"] for v in sent if "start" in v], [80000, 80100, 80000])
        self.assertEqual(got["calls"]["top"]["cost"]["total"], 3)
        self.assertEqual(got["calls"]["classes"]["errors"], ["no classes"])
        self.assertNotIn("Ann", json.dumps(got))

    def test_probe_formats_stops_and_skips(self):
        out = formats.run(self.api(report_answer(report()), answer({"worldData": None, C.BUDGET_ALIAS: budget(1, 50)})),
                          refs.parse(CODE), "3")
        self.assertIn("points are spent", out["stopped"])
        self.assertEqual(self.queries, 2)
        # No ranked character, no guild: what needs one is not asked for.
        out = formats.run(self.api(*[answer({})] * 9), refs.parse(CODE), "1")
        self.assertIn("skipped", out["calls"]["guild"])
        self.assertIn("skipped", out["calls"]["top"])
        api = self.api(report_answer(report(visibility="unlisted")))
        api.cache.purge_all()
        with self.assertRaises(access.LogsError):
            formats.run(api, refs.parse(CODE))

    def test_shape(self):
        self.assertEqual(formats.shape([{"a": 1, "name": "Ann"}, {"a": None, "type": "x"}]),
                         {"a": "int 1 | null", "name?": "str", "type?": 'str "x"'})
        self.assertEqual(formats.shape([[], [{"type": "a", "n": 1}, {"type": "b"}]]),
                         {"list of 0 to 2": {"a x1": {"type": 'str "a"', "n": "int 1"}, "b x1": {"type": 'str "b"'}}})

    def test_probe_call(self):
        for bad in (("logs_nothing", []), ("logs_report", ["link=x"]), ("logs_report", ["report"])):
            with self.subTest(bad), self.assertRaises(ValueError):
                probe.call(self.cfg, *bad)
        with mock.patch.object(reports, "logs_report", return_value={}) as f:
            probe.call(self.cfg, "logs_report", [f"report={CODE}", "trash=true"])
        f.assert_called_once_with(self.cfg, CODE, True, False, False)


def variables(fake, i=-1):
    return json.loads(fake.calls[i][2])["variables"]


class TestEvents(LogsCase):
    def page(self, *rows, after=None, revision=1):
        return report_answer({"revision": revision, "visibility": "public",
                              "events": {"data": list(rows), "nextPageTimestamp": after}}, 1)

    def ask(self, *responses, **kw):
        self.last = self.api(*responses)
        return events.logs_events(self.cfg, CODE, api=self.last, **{"fight": "3", **kw})

    HIT = {"timestamp": 81500, "type": "damage", "sourceID": 1, "targetID": 5, "abilityGameID": 116, "fight": 3,
           "hitType": 2, "amount": 50, "unmitigatedAmount": 60, "isAoE": False, "sourceMarker": 6}

    def test_rows(self):
        out = self.ask(report_answer(report()), self.page(
            self.HIT, {"timestamp": 82000, "type": "cast", "sourceID": 2, "targetID": -1, "abilityGameID": 999},
            {"timestamp": 83000, "type": "absorbed", "sourceID": 2, "targetID": 2, "attackerID": 5, "amount": 7,
             "abilityGameID": 133, "extraAbilityGameID": 116, "odd": {"x": 1}}))
        d = out["data"]
        self.assertEqual(d["events"], [
            {"at_s": 1.5, "event": "damage", "source": "Ann", "target": "First Boss", "ability": "Frostbolt",
             "spell_id": 116, "hit": "crit", "amount": 50, "unmitigated_amount": 60},
            {"at_s": 2.0, "event": "cast", "source": "Bob", "ability": "spell 999", "spell_id": 999},
            {"at_s": 3.0, "event": "absorbed", "source": "Bob", "target": "Bob", "attacker": "First Boss",
             "ability": "Fireball", "spell_id": 133, "extra_ability": "Frostbolt", "extra_ability_id": 116, "amount": 7}])
        self.assertEqual((d["events_read_by_type"], d["source_url"][-8:]), ({"damage": 1, "cast": 1, "absorbed": 1},
                                                                            "#fight=3"))
        self.assertTrue(any("not shown: odd" in n for n in out["notes"]))
        self.assertNotIn("truncated", out)

    def test_paging(self):
        many = [{**self.HIT, "timestamp": 80000 + i} for i in range(150)]
        out = self.ask(report_answer(report()), self.page(*many, after=80150))
        self.assertEqual((len(out["data"]["events"]), out["data"]["next_offset"], out["data"]["next_from_s"],
                          out["truncated"]), (100, 100, 0.15, True))
        # The rest of a page is read from the kept answer.
        out = self.ask(offset=100)["data"]
        self.assertEqual((len(out["events"]), out["cached"], "next_offset" in out), (50, True, False))
        out = self.ask(self.page(), from_s=0.15)["data"]
        self.assertEqual((variables(self.fake)["start"], variables(self.fake)["end"], out["events"]), (80150, 170000, []))

    def test_window_and_filters(self):
        self.ask(report_answer(report()), self.page(), type_="damage taken", from_s=10, to_s=500, target="Ann",
                 filter_=" x = 1 ")
        got = variables(self.fake)
        self.assertEqual((got["type"], got["start"], got["end"], got["target"], got["filter"]),
                         ("DamageTaken", 90000, 170000, 1, "x = 1"))
        for bad in ({"from_s": 5, "to_s": 4}, {"from_s": 91}, {"offset": -1}, {"fight": "all"}, {"type_": "x"}):
            with self.subTest(bad):
                self.assertIn("error", self.ask(**bad)["data"])
                self.assertEqual(self.queries, 0)

    def test_refused(self):
        self.assertIn("format", self.ask(report_answer(report()), self.page({"type": "cast"}))["data"]["error"])
        self.last.cache.purge_all()
        self.assertIn("exported again", self.ask(report_answer(report()), self.page(revision=2))["data"]["error"])
        self.last.cache.purge_all()
        shut = report(archiveStatus={"isArchived": True, "isAccessible": False})
        self.assertIn("archived", self.ask(report_answer(shut))["data"]["error"])

    def test_combatants(self):
        out = self.ask(report_answer(report()), self.page(
            {"timestamp": 80001, "type": "combatantinfo", "fight": 3, "sourceID": 1, "specID": 9, "stamina": 204,
             "dodge": 0, "gear": [{"id": 18723, "itemLevel": 62, "permanentEnchant": 1510}, {"id": 0}],
             "auras": [{"source": 2, "ability": 5, "stacks": 1, "name": "Spirit"}], "talentTree": [{"id": 1}]}),
            type_="CombatantInfo")["data"]["events"][0]
        self.assertEqual(out, {"at_s": 0.001, "event": "combatantinfo", "source": "Ann", "stats": {"stamina": 204},
                               "gear": [{"slot": "head", "item_id": 18723, "item_level": 62, "enchant_id": 1510}],
                               "buffs": [{"name": "Spirit", "spell_id": 5, "from": "Bob"}]})


SERVER = {"name": "PvP", "slug": "pvp", "region": {"slug": "US"}}
ANN_ACE = {"id": 70, "name": "Ann Ace", "level": 60, "classID": 4, "hidden": False, "guildRank": 2,
       "faction": {"name": "Horde"}, "server": SERVER, "guilds": [{"id": 90, "name": "Us"}]}
CLASSES = [{"id": 4, "name": "Mage", "slug": "Mage", "specs": [{"id": 1, "name": "Frost", "slug": "Frost"}]},
           {"id": 5, "name": "Priest", "slug": "Priest", "specs": [{"id": 1, "name": "Holy", "slug": "Holy"}]}]


def classes_answer():
    return answer({"gameData": {"classes": CLASSES}})


def character_answer(**fields):
    return answer({"characterData": {"character": fields}, C.BUDGET_ALIAS: budget(1, 1, database=1)})


def links_answer(*who, guild=None):
    return report_answer({"region": {"slug": "US"}, "guild": guild, "rankedCharacters": list(who)})


class TestPeople(LogsCase):
    def test_references(self):
        W, site = refs.Who, "https://forever.warcraftlogs.com"
        for text, want in (("70", W(ident=70)), (f"{site}/character/id/70", W(ident=70)),
                           (f"{site}/character/us/king's-row/Ann%20Ace", W(name="Ann Ace", server="kings-row", region="US")),
                           ("Ann Ace", W(name="Ann Ace", server="kings-row", region="US"))):
            with self.subTest(text):
                self.assertEqual(refs.who("character", text, "King's Row", "us"), want)
        for bad in ("", f"{site}/guild/id/70", "https://example.com/character/id/70", f"{site}/character/us/x"):
            with self.subTest(bad), self.assertRaises(refs.RefError):
                refs.who("character", bad)

    def test_by_name(self):
        got = {"a": None, "b": ANN_ACE, "c": ANN_ACE}
        api = self.api(answer({"characterData": got}))
        self.assertEqual(people.find_character(api, "Ann Ace", "PvP", "us")["id"], 70)
        self.assertEqual(variables(self.fake), {"a": "Ann Ace", "b": "Ann-Ace", "c": "AnnAce", "server": "pvp",
                                                "region": "US"})
        for third, want in (({**ANN_ACE, "id": 71}, "several"), (None, "did not find")):
            with self.subTest(want), self.assertRaisesRegex(access.LogsError, want):
                people.find_character(self.api(answer({"characterData": {**got, "b": third and ANN_ACE, "c": third}})),
                                      "Bob Boe" if third else "Cat Coe", "PvP", "us")
        with self.assertRaisesRegex(access.LogsError, "server and region"):
            people.find_character(self.api(), "Ann Ace")

    def test_in_a_report(self):
        api = self.api(report_answer(report()), links_answer({**ANN_ACE, "name": "ann"}))
        self.assertEqual(people.find_character(api, "Ann", report=CODE)["id"], 70)
        # Bob has no ranked kill: asked for by name, on the server given.
        api = self.api(answer({"characterData": {"a": {**ANN_ACE, "id": 72}, "b": None, "c": None}}))
        self.assertEqual(people.find_character(api, "Bob", "Here", report=CODE)["id"], 72)
        self.assertEqual((variables(self.fake)["server"], variables(self.fake)["region"]), ("here", "US"))
        with self.assertRaisesRegex(access.LogsError, "no player"):
            people.find_character(self.api(), "Zed", report=CODE)

    def test_character(self):
        pages = {"data": [{"code": CODE, "title": "Raid", "startTime": T0 * 1000, "endTime": T0 * 1000 + 6e6,
                           "visibility": v, "zone": {"name": "Den"}} for v in ("public", "unlisted")]}
        api = self.api(character_answer(**ANN_ACE), classes_answer(), character_answer(recentReports=pages))
        d = people.logs_character(self.cfg, "70", api=api)["data"]
        self.assertEqual((d["name"], d["class"], d["faction"], d["guild_rank"]), ("Ann Ace", "Mage", "Horde", 2))
        self.assertEqual([(r["title"], r["duration_min"]) for r in d["recent_reports"]], [("Raid", 100)])
        self.assertEqual(people.logs_character(self.cfg, "70", api=self.api())["data"]["cached"], True)
        # Kept for hours, not for good.
        self.now[0] += access.KEPT_FOR + 1
        api = self.api(answer({"characterData": {"character": None}}))
        self.assertIn("no character", people.logs_character(self.cfg, "70", api=api)["data"]["error"])

    def test_spent_database_points_leave_the_reports_out(self):
        api = self.api(character_answer(**ANN_ACE), answer({"gameData": {"classes": CLASSES},
                                                        C.BUDGET_ALIAS: budget(1, 1, db_spent=200)}))
        api.client.ledger = ledger.Ledger(self.root)
        out = people.logs_character(self.cfg, "70", api=api)
        self.assertEqual((out["data"]["name"], out["data"]["recent_reports"]), ("Ann Ace", None))
        self.assertTrue(any("left out" in n for n in out["notes"]))
        # Rankings are refused, and nothing is sent.
        sent = len(self.fake.calls)
        out = rankings.logs_rankings(self.cfg, character="70", zone=7, api=api)["data"]
        self.assertIn("database points", out["error"])
        self.assertGreater(out["retry_in_s"], 0)
        self.assertEqual(len(self.fake.calls), sent)

    def test_guild(self):
        guild = {"id": 90, "name": "Us", "server": SERVER, "faction": {"name": "Horde"}, "description": "",
                 "stealthMode": True, "tags": [], "teams": []}
        night = lambda *who: {"code": CODE, "startTime": T0 * 1000, "zone": {"name": "Den"}, "players": [  # noqa: E731
            {"name": n, "type": "Mage", "presence": p} for n, p in who]}
        api = self.api(
            report_answer(report()), links_answer(guild={"id": 90, "name": "Us"}),
            answer({"guildData": {"guild": guild}}),
            answer({"guildData": {"guild": {"zoneRanking": {"progress": {"worldRank": {"number": 5}}, "speed": None}}}}),
            answer({"reportData": {"reports": {"data": []}}}),
            answer({"guildData": {"guild": {"attendance": {"data": [night(("Ann", 1), ("Bob", 2)), night(("Ann", 1))]}}}}),
            classes_answer(),
            answer({"guildData": {"guild": {"members": {"total": 1, "has_more_pages": False, "data": [
                {"id": 70, "name": "Ann", "classID": 4, "level": 60, "guildRank": 1}]}}}}))
        out = people.logs_guild(self.cfg, report=CODE, zone=7, nights=2, members=True, api=api)
        d = out["data"]
        self.assertEqual(d["ranks"]["progress"], {"world": 5, "region": None, "server": None})
        self.assertEqual(d["attendance"]["players"], [
            {"name": "Ann", "class": "Mage", "present": 2, "missed": []},
            {"name": "Bob", "class": "Mage", "present": 0, "bench": 1, "missed": [2]}])
        self.assertEqual((d["members"][0]["class"], d["member_total"]), ("Mage", 1))
        self.assertTrue(any("stealth" in n for n in out["notes"]))
        self.assertIn("nights", people.logs_guild(self.cfg, "90", nights=26, api=self.api())["data"]["error"])


class TestRankings(LogsCase):
    def ask(self, *responses, **kw):
        return rankings.logs_rankings(self.cfg, api=self.api(*responses), **kw)

    @staticmethod
    def parses(healer, damage):
        one = lambda name, pct: {"id": 1, "name": name, "class": "Mage", "spec": "Frost", "amount": 5.55,  # noqa: E731
                                 "rankPercent": pct, "rank": "~9", "totalParses": 80, "bracketData": 62}
        return {"data": [{"fightID": 3, "duration": 90000, "deaths": 1, "speed": {"rankPercent": 90, "rank": 3},
                          "execution": None, "roles": {"tanks": {"characters": []},
                                                       "healers": {"characters": [one("Heal", healer)]},
                                                       "dps": {"characters": [one("Hit", damage)]}}}]}

    def test_report(self):
        out = self.ask(report_answer(report()), report_answer({"dps": self.parses(1, 50), "hps": self.parses(88, 2)}),
                       report=CODE)
        fight = out["data"]["fights"][0]
        self.assertEqual([(p["name"], p["metric"], p["percentile"]) for p in fight["players"]],
                         [("Heal", "hps", 88), ("Hit", "dps", 50)])
        self.assertEqual((fight["speed"], fight["duration_s"], "execution" in fight),
                         ({"percentile": 90, "rank": 3}, 90, False))
        self.assertEqual(variables(self.fake)["fights"], [3])
        out = self.ask(report_answer({"rankings": self.parses(1, 50)}), report=CODE, metric="dps", fights="3")
        self.assertEqual([p["percentile"] for p in out["data"]["fights"][0]["players"]], [50, 1])
        # A purge of the report takes its rankings with it.
        self.assertEqual(cache.Cache(self.root, 5).drop_report(CODE), 3)

    def test_report_refused(self):
        self.assertIn("only kills", self.ask(report_answer(report()), report=CODE, fights="2")["data"]["error"])
        out = self.ask(report_answer({"dps": {"data": []}, "hps": {"data": []}}), report=CODE)["data"]
        self.assertTrue(out["fights"][0]["not_ranked"])
        cache.Cache(self.root, 5).drop_report(CODE)
        for got, want in (({"dps": {"error": "no zone"}, "hps": None}, "no zone"), ({"dps": {"data": 1}, "hps": {}}, "format")):
            with self.subTest(want):
                out = self.ask(report_answer(report()), report_answer(got), report=CODE)["data"]
                self.assertIn(want, out["error"])
                cache.Cache(self.root, 5).drop_report(CODE)

    def test_character_zone(self):
        zone = {"bestPerformanceAverage": 67.65, "medianPerformanceAverage": 60, "metric": "dps", "difficulty": 3,
                "allStars": [{"spec": "Frost", "points": 9.5, "possiblePoints": 20, "rank": 4, "total": 80}],
                "rankings": [{"encounter": {"id": 11, "name": "First Boss"}, "rankPercent": 85.72, "medianPercent": 80,
                              "totalKills": 1, "fastestKill": 102461, "bestAmount": 671.67, "spec": "Frost",
                              "allStars": {"points": 9, "rank": 4, "serverRank": 1, "total": 80}},
                             {"encounter": {"id": 12, "name": "Second Boss"}, "rankPercent": None, "medianPercent": None,
                              "totalKills": 0, "fastestKill": 0, "bestAmount": 0, "spec": None, "allStars": None}]}
        out = self.ask(character_answer(**ANN_ACE), classes_answer(), character_answer(zoneRankings=zone), character="70",
                       zone=7, spec="frost")
        d = out["data"]
        self.assertEqual(d["encounters"][0]["percentile"], 85.7)
        self.assertEqual(d["encounters"][1], {"encounter": "Second Boss", "encounter_id": 12, "kills": 0})
        self.assertEqual((d["metric"], variables(self.fake)["spec"]), ("dps", "Frost"))
        self.assertTrue(any("metric=hps" in n for n in out["notes"]))
        self.assertIn("which raid", self.ask(character="70")["data"]["error"])

    def test_character_encounter(self):
        kill = {"rankPercent": 86.77, "todayPercent": 84.4, "amount": 499.7, "duration": 264755, "startTime": T0 * 1000,
                "spec": "Frost", "report": {"code": CODE, "fightID": 42}, "guild": None}
        got = {"totalKills": 1, "metric": "hps", "difficulty": 3, "ranks": [kill]}
        out = self.ask(report_answer(report()), links_answer({**ANN_ACE, "name": "Ann"}),
                       character_answer(encounterRankings=got), report=CODE, character="Ann", encounter="first boss")
        self.assertEqual(variables(self.fake)["encounter"], 11)
        row = out["data"]["ranked_kills"][0]
        self.assertEqual((row["percentile"], row["source_url"][-9:]), (86.8, "#fight=42"))
        self.assertFalse(any("metric=hps" in n for n in out["notes"]))
        out = self.ask(character_answer(**ANN_ACE), character_answer(encounterRankings={"error": "Invalid encounter"}),
                       character="70", encounter="99")
        self.assertIn("Invalid encounter", out["data"]["error"])

    def test_top(self):
        row = {"name": "Ann", "class": "Mage", "spec": "Frost", "amount": 897.2, "duration": 233017, "startTime": T0 * 1000,
               "report": {"code": CODE, "fightID": 12}, "server": {"name": "PvP", "region": "US"}, "bracketData": 62}
        top = {"id": 11, "name": "First Boss", "zone": {"id": 7, "name": "Den"},
               "characterRankings": {"page": 2, "hasMorePages": True, "rankings": [row] * 30}}
        out = self.ask(classes_answer(), answer({"worldData": {"encounter": top}}), encounter="11", page=2,
                       player_class="mage", spec="frost", region="us")
        self.assertEqual((len(out["data"]["rankings"]), out["data"]["rankings"][0]["place"], out["truncated"]),
                         (25, 101, True))
        self.assertEqual({k: variables(self.fake)[k] for k in ("class", "spec", "region")},
                         {"class": "Mage", "spec": "Frost", "region": "US"})
        for bad in ({}, {"encounter": "First Boss"}, {"encounter": "11", "spec": "frost"}, {"encounter": "11", "page": 0},
                    {"encounter": "11", "player_class": "mage", "spec": "holy"}, {"encounter": "11", "metric": "x"}):
            with self.subTest(bad):
                self.assertIn("error", self.ask(**bad)["data"])
                self.assertEqual(self.queries, 0)


class TestCredentials(unittest.TestCase):
    def test_round_trip(self):
        target = f"Scryer/test/{uuid.uuid4()}"      # never the user's own entry
        self.addCleanup(credentials.delete, target)
        self.assertIsNone(credentials.load(target))
        credentials.save("id", SECRET, target)
        self.assertEqual(credentials.load(target), ("id", SECRET))
        self.assertTrue(credentials.delete(target))
        self.assertFalse(credentials.delete(target))

    def test_user_store(self):
        store = credentials.UserStore(f"Scryer/test/{uuid.uuid4()}")
        self.addCleanup(store.delete)
        self.assertIsNone(store.load("id"))
        long = "x" * 2000
        for token in (C.UserToken(long, T0 + 0.5, long), C.UserToken("a", T0)):
            store.save("id", token)
            self.assertEqual(store.load("id"), token)
        self.assertIsNone(store.load("other client"))
        store.save("id", C.UserToken("a", T0, "x" * 3000))      # too long to keep
        self.assertEqual(store.load("id"), C.UserToken("a", T0))
        with self.assertRaises(credentials.CredentialError) as cm:
            store.save("id", C.UserToken("y" * 3000, T0))
        self.assertNotIn("yyy", str(cm.exception))
        self.assertTrue(store.delete())
        self.assertFalse(store.delete())
        self.assertIsNone(store.load("id"))

    def test_entry_made_by_hand(self):
        target = f"Scryer/test/{uuid.uuid4()}"
        self.addCleanup(credentials.delete, target)
        self.assertIsNone(credentials.stored_secret(target))
        blob = SECRET.encode("utf-16-le")
        cred = credentials._CREDENTIAL(
            Type=1, TargetName=target, Persist=2, UserName="x", CredentialBlobSize=len(blob),
            CredentialBlob=(ctypes.c_ubyte * len(blob)).from_buffer_copy(blob))
        self.assertTrue(credentials._api.CredWriteW(ctypes.byref(cred), 0))
        with self.assertRaisesRegex(credentials.CredentialError, "run set-client") as cm:
            credentials.load(target)
        self.assertNotIn(SECRET, str(cm.exception))
        self.assertEqual(credentials.stored_secret(target), SECRET)
        credentials.save("id", credentials.stored_secret(target), target)
        self.assertEqual(credentials.load(target), ("id", SECRET))
        self.assertEqual(credentials.stored_secret(target), SECRET)

    def test_a_mangled_paste_is_refused(self):
        for bad in ("a b", "\x16", "\xe0Habc"):
            with self.subTest(bad), self.assertRaises(credentials.CredentialError):
                credentials.save("id", bad, "Scryer/test/never")

    def test_both_parts_needed(self):
        with self.assertRaises(credentials.CredentialError):
            credentials.save("id", "", "Scryer/test/never")


HEAD = "COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,1.60.1,PROJECT_ID,18"


def line(clock: str, rest: str) -> str:
    return f"12/22/2026 {clock}-5  {rest}\r\n"


class TestCombatLog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, text: str, name="WoWCombatLog-122226_210118.txt") -> Path:
        p = self.root / name
        p.write_bytes(text.encode("utf-8"))
        return p

    def test_index(self):
        start = line("21:03:55.321", 'ENCOUNTER_START,1,"Boss, the First",9,40,249')
        end = line("21:08:36.987", 'ENCOUNTER_END,1,"Boss, the First",9,40,1,281664')
        text = (line("21:01:18.329", HEAD) + start
                + line("21:03:49.651", HEAD)            # a restart, out of time order
                + end + line("21:10:00.000", "ENCOUNTER_START,broken")
                + line("21:20:00.000", 'ENCOUNTER_START,2,"Second",9,40,249')
                + "12/22/2026 21:30:00.000-5  ENCOUNTER_END,2,\"Sec")
        p = self.write(text)
        ix = combatlog.index(p)
        self.assertEqual((ix.version, ix.known, ix.advanced, ix.build, ix.project),
                         (22, True, True, "1.60.1", 18))
        first, second = ix.encounters
        self.assertEqual((first.name, first.kill, first.duration_ms, first.group_size, first.map_id),
                         ("Boss, the First", True, 281664, 40, 249))
        self.assertEqual(first.started.isoformat(), "2026-12-22T21:03:55.321000-05:00")
        part = p.read_bytes()[first.start:first.end].decode()
        self.assertTrue(part.startswith(start) and part.endswith(end))
        self.assertEqual((second.id, second.kill, second.end), (2, None, None))
        self.assertEqual(ix.bad_marks, 1)

    def test_not_a_log(self):
        for text in ("", "hello\r\n", line("21:00:00.000", "ZONE_CHANGE,1,\"X\",0")):
            with self.subTest(text), self.assertRaises(combatlog.LogError):
                combatlog.index(self.write(text))

    def test_newest_file_first(self):
        logs = self.root / "Logs"
        logs.mkdir()
        for name, t in (("WoWCombatLog-123126_200000.txt", 100), ("WoWCombatLog-010127_200000.txt", 200)):
            (logs / name).write_text("x")
            os.utime(logs / name, (t, t))
        self.assertEqual([p.name for p in combatlog.files(self.root)],
                         ["WoWCombatLog-010127_200000.txt", "WoWCombatLog-123126_200000.txt"])

    def test_headers_and_owners(self):
        off = HEAD.replace("LOG_ENABLED,1", "LOG_ENABLED,0")
        first = line("21:00:00.000", HEAD)
        text = (first + line("21:00:01.000", f"SPELL_SUMMON,{ANN},{TOTEM},1,\"Totem\",0x4")
                + line("21:00:02.000", off) + line("21:00:03.000", 'ZONE_CHANGE,1,"X",0'))
        ix = combatlog.index(self.write(text))
        self.assertEqual(ix.summons, {guid(TOTEM): guid(ANN)})
        self.assertEqual((ix.started.second, ix.ended.second), (0, 3))
        self.assertTrue(ix.readable(0, len(first)))
        self.assertFalse(ix.readable(0, ix.size))           # advanced logging went off inside
        self.assertFalse(ix.readable(ix.size - 5, ix.size))  # and stays off

    def test_times(self):
        for text, want in (("1/2/2027 3:04:05.6-5", "2027-01-02T03:04:05.600000-05:00"),
                           ("12/22/2026 21:03:55.321+5.5", "2026-12-22T21:03:55.321000+05:30")):
            self.assertEqual(combatlog.when(f"{text}  X,1\r\n".encode()).isoformat(), want)
        for text in ("", "x  Y", "13/40/2026 21:00:00.000-5  X", "12/22/2026 25:00:00.000-5  X"):
            with self.subTest(text), self.assertRaises(combatlog.LogError):
                combatlog.when(text.encode())


# --- logs_local_parse: a unit is `guid,"name",flags,raid flags` -----------------------

ANN = 'Player-1-000A,"Ann-Lee-Realm-US",0x512,0x80000000'
BOB = 'Player-1-000B,"Bob-Ray-Realm-US",0x514,0x80000000'
CHARMED = 'Player-1-000B,"Bob-Ray-Realm-US",0x1248,0x80000000'
RIVAL = 'Player-1-000C,"Rival-Foe-Realm-US",0x548,0x80000000'
PET = 'Pet-0-1-2-3-77-0001,"Rex",0x1114,0x80000000'
TOTEM = 'Creature-0-1-2-3-88-0001,"Fire Totem",0x2114,0x80000000'
BOSS = 'Creature-0-1-2-3-500-0001,"Boss",0x10a48,0x80000000'
ADD = 'Creature-0-1-2-3-501-000{},"Add",0xa48,0x80000000'
NONE = "0000000000000000,nil,0x80000000,0x80000000"


def guid(unit: str) -> str:
    return unit.partition(",")[0]


def info(unit: str, owner: str = "0000000000000000") -> str:
    return f"{guid(unit)},{owner}" + ",1" * 17


def amounts(amount, overkill=-1, absorbed=0, crit="nil"):
    return f"{amount},{amount},{overkill},1,0,0,{absorbed},{crit},nil,nil"


def swing(src, dst, amount, event="SWING_DAMAGE_LANDED", owner="0000000000000000", **kw):
    who = info(src, owner) if event == "SWING_DAMAGE" else info(dst)
    return f"{event},{src},{dst},{who},{amounts(amount, **kw)}"


def spell(src, dst, ident, name, amount, event="SPELL_DAMAGE", **kw):
    return f'{event},{src},{dst},{ident},"{name}",0x1,{info(dst)},{amounts(amount, **kw)},ST'


def heal(src, dst, ident, name, amount, over=0, event="SPELL_HEAL"):
    return f'{event},{src},{dst},{ident},"{name}",0x2,{info(dst)},{amount},{amount},{over},0,nil'


def cast(src, dst, ident, name, owner="0000000000000000"):
    return f'SPELL_CAST_SUCCESS,{src},{dst},{ident},"{name}",0x1,{info(src, owner)}'


def died(unit, feigned=0):
    return f"UNIT_DIED,{NONE},{unit},{feigned}"


class TestLocalParse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Logs").mkdir()
        self.cfg = SimpleNamespace(client=self.root)
        p = mock.patch("scryer.modules.logs.names.builds_mod.source",
                       side_effect=names.builds_mod.BuildError("none"))
        p.start()
        self.addCleanup(p.stop)

    def write(self, *events, name="WoWCombatLog-122226_210000.txt", before=(), head=HEAD):
        """A log with one 10 s boss fight at 21:01:00; an event is its text or
        (second of the fight, text)."""
        rows = [line("21:00:00.000", head), *(line("21:00:30.000", e) for e in before),
                line("21:01:00.000", 'ENCOUNTER_START,9,"Boss",3,10,1')]
        for e in events:
            at, text = e if isinstance(e, tuple) else (1, e)
            rows.append(line(f"21:01:{at:06.3f}", text))
        rows.append(line("21:01:59.000", 'ENCOUNTER_END,9,"Boss",3,10,1,10000'))
        path = self.root / "Logs" / name
        path.write_bytes("".join(rows).encode("utf-8"))
        return path

    def ask(self, **kw):
        kw.setdefault("fights", "last")
        return localparse.logs_local_parse(self.cfg, **{"type_" if k == "type" else k: v for k, v in kw.items()})

    def rows(self, **kw):
        return {r["name"]: r for r in self.ask(**kw)["data"]["rows"]}

    def test_listing(self):
        self.write(name="WoWCombatLog-122126_210000.txt")
        newest = self.write()
        os.utime(newest, (2e9, 2e9))
        out = self.ask(fights="")
        d = out["data"]
        self.assertEqual([(f["id"], f["name"], f["encounter_id"], f["kill"], f["duration_s"]) for f in d["fights"]],
                         [(1, "Boss", 9, True, 10.0)])
        self.assertEqual((d["log"], len(d["newest_logs"])), (newest.name, 2))
        self.assertIn("fights=", out["next_step"])

    def test_damage_done(self):
        self.write(swing(ANN, BOSS, 100, "SWING_DAMAGE"), swing(ANN, BOSS, 100),        # one hit, two lines
                   spell(ANN, BOSS, 116, "Bolt", 300, overkill=50, crit=1),             # overkill is left out
                   spell(ANN, BOSS, 116, "Bolt", 30, "SPELL_PERIODIC_DAMAGE"),
                   f'SPELL_MISSED,{ANN},{BOSS},116,"Bolt",0x1,PARRY,nil,ST',
                   f"SWING_MISSED,{ANN},{BOSS},BLOCK,nil,1",
                   cast(ANN, BOSS, 116, "Bolt"),
                   spell(ANN, BOB, 116, "Bolt", 999),                                   # friendly fire
                   spell(BOSS, ANN, 7, "Smash", 999),
                   spell(BOB, ADD.format(1), 8, "Shot", 20), spell(BOB, ADD.format(2), 8, "Shot", 40))
        out = self.ask(type="DamageDone")
        self.assertEqual(out["data"]["totals"], {"total": 440})
        ann, bob = out["data"]["rows"]
        self.assertEqual((ann["name"], ann["total"], ann["per_second"], ann["share_pct"]), ("Ann Lee", 380, 38.0, 86.4))
        self.assertEqual(bob["top_targets"], [{"name": "Add", "total": 60}])            # one kind of NPC
        bolt, melee = self.ask(type="DamageDone", source="ann lee")["data"]["rows"]
        self.assertEqual({k: bolt[k] for k in ("spell_id", "total", "hits", "crits", "ticks", "misses", "miss_kinds",
                                               "casts")},
                         {"spell_id": 116, "total": 280, "hits": 1, "crits": 1, "ticks": 1, "misses": 1,
                          "miss_kinds": {"parry": 1}, "casts": 1})
        self.assertEqual((melee["name"], melee["hits"], melee.get("misses")), ("Melee", 2, None))
        self.assertEqual(set(self.rows(type="DamageDone", view="Target")), {"Boss", "Add"})
        self.assertEqual(self.ask(type="DamageDone", target="501", ability="Shot")["data"]["totals"], {"total": 60})

    def test_pets_and_totems_count_for_their_owner(self):
        # Before the fight, from a swing after its first hit, and from a cast.
        self.write(spell(TOTEM, BOSS, 5, "Burn", 10), spell(PET, BOSS, 6, "Bite", 20),
                   swing(PET, BOSS, 7, "SWING_DAMAGE", owner=guid(BOB)), swing(PET, BOSS, 7),
                   heal(PET, ANN, 4, "Lick", 9), cast(PET, BOSS, 6, "Bite"),
                   before=[f'SPELL_SUMMON,{ANN},{TOTEM},1,"Totem",0x4', cast(BOB, BOB, 3, "Whistle")])
        rows = self.rows()
        self.assertEqual({n: r["damage_done"] for n, r in rows.items()}, {"Bob Ray": 27, "Ann Lee": 10})
        self.assertEqual((rows["Bob Ray"]["healing"], rows["Bob Ray"]["casts"]), (9, 0))
        self.assertEqual({r["name"]: r["pet"] for r in self.ask(type="DamageDone", source="Bob Ray")["data"]["rows"]},
                         {"Bite": "Rex", "Melee": "Rex"})

    def test_taken_and_absorbed(self):
        self.write(f'SPELL_ABSORBED,{BOSS},{ANN},{BOB},17,"Shield",0x2,30,130,nil',
                   swing(BOSS, ANN, 100, absorbed=30, overkill=5),                      # overkill stays in
                   f'SPELL_MISSED,{BOSS},{ANN},7,"Smash",0x1,ABSORB,nil,40,40,nil,ST',
                   f'SPELL_ABSORBED,{BOSS},{ANN},7,"Smash",0x1,{BOB},17,"Shield",0x2,40,40,nil',
                   spell(BOSS, PET, 7, "Smash", 500),                                   # pets are left out
                   f"ENVIRONMENTAL_DAMAGE,{NONE},{ANN},{info(ANN)},Falling,{amounts(8)}",
                   heal(BOB, ANN, 2, "Mend", 50, 20),
                   f'SPELL_ABSORBED,{ANN},{BOSS},116,"Bolt",0x1,{BOSS},18,"Shell",0x2,60,60,nil')
        out = self.ask()
        self.assertEqual({k: v for k, v in out["data"]["totals"].items() if v}, {"damage_taken": 178, "healing": 100})
        self.assertTrue(any("absorbed_by_target" in n for n in out["notes"]))
        rows = self.rows(type="DamageTaken", target="Ann-Lee-Realm-US")
        self.assertEqual({n: r["total"] for n, r in rows.items()},
                         {"Melee": 130, "Smash": 40, "Falling (environment)": 8})
        self.assertEqual((rows["Melee"]["absorbed"], rows["Smash"]["fully_absorbed"]), (30, 1))
        rows = self.rows(type="Healing", source="Bob Ray")
        self.assertEqual({n: (r["total"], r.get("overheal")) for n, r in rows.items()},
                         {"Shield": (70, None), "Mend": (30, 20)})
        self.assertEqual(self.rows(type="DamageDone")["Ann Lee"], {"name": "Ann Lee", "type": "Player", "total": 0,
                                                                   "absorbed_by_target": 60})

    def test_absorbed_share_without_a_line_of_its_own(self):
        shield = f'SPELL_ABSORBED,{BOSS},{ANN},7,"Smash",0x1,{ANN},17,"Shield",0x2,30,130,nil'
        self.write((1, shield), (1.1, spell(BOSS, ANN, 7, "Smash", 100, absorbed=30)),
                   (5, spell(BOSS, ANN, 7, "Smash", 100, absorbed=20)),                 # Soul Link
                   (5, spell(ANN, PET, 9, "Soul Link", 20, "DAMAGE_SPLIT")))
        d = self.ask(type="DamageTaken")["data"]
        self.assertEqual((d["rows"][0]["total"], d["rows"][0]["absorbed"]), (250, 50))
        self.assertEqual(self.ask()["data"]["totals"]["healing"], 30)

    def test_charmed_players_stay_on_the_raids_side(self):
        self.write(spell(ANN, CHARMED, 116, "Bolt", 100), spell(CHARMED, BOSS, 8, "Shot", 7),
                   spell(ANN, RIVAL, 116, "Bolt", 30), heal(ANN, CHARMED, 2, "Mend", 5))
        out = self.ask()
        self.assertTrue(any(n.startswith("100 damage hit charmed") for n in out["notes"]))
        self.assertEqual({k: v for k, v in out["data"]["totals"].items() if v},
                         {"damage_done": 37, "damage_taken": 100, "healing": 5})

    def test_deaths(self):
        self.write((1, spell(BOSS, ANN, 7, "Smash", 11)), (14, spell(BOSS, ANN, 7, "Smash", 50)),
                   (15, heal(BOB, ANN, 2, "Mend", 30)), (16, swing(BOSS, ANN, 90, overkill=40)),
                   (16.01, spell(BOSS, ANN, 7, "Smash", 5)), (16.02, died(ANN)),
                   (17, died(BOB, feigned=1)), (18, died(PET)), (31.02, died(ANN)))
        out = self.ask(type="Deaths")
        self.assertEqual(out["data"]["totals"], {"deaths": 1})
        d = out["data"]["rows"][0]
        self.assertEqual((d["name"], d["fight"], d["at_s"], d["damage_last_10s"], d["healing_last_10s"]),
                         ("Ann Lee", 1, 16.0, 145, 30))
        self.assertEqual((d["killing_blow"]["name"], d["killing_blow"]["overkill"]), ("Melee", 40))
        self.assertEqual([h["amount"] for h in d["last_hits"]], [50, 90, 5])
        self.assertEqual(sum("feigned" in n or "second death" in n for n in out["notes"]), 2)

    def test_death_written_when_the_spirit_ends(self):
        self.write((10, spell(BOSS, ANN, 7, "Smash", 50, overkill=9)), (25, died(ANN)))
        d = self.ask(type="Deaths")["data"]["rows"][0]
        self.assertEqual((d["at_s"], d["killing_blow"]["name"]), (10.0, "Smash"))

    def test_parts_of_a_log(self):
        self.write(spell(ANN, BOSS, 116, "Bolt", 100), (40, spell(ANN, BOSS, 116, "Bolt", 1)),
                   before=[spell(ANN, BOSS, 116, "Bolt", 7)])
        for kw, total, seconds in (({}, 101, 10.0), ({"fights": "all"}, 108, None),
                                   ({"fights": "", "time": "21:00-21:01:30"}, 107, 90.0)):
            with self.subTest(kw):
                d = self.ask(**kw)["data"]
                self.assertEqual((d["totals"]["damage_done"], d["time_s"]), (total, seconds))
        self.assertEqual("dps" in self.ask(fights="all")["data"]["rows"][0], False)
        for kw in ({"time": "21:00-21:01"}, {"fights": "", "time": "late"}, {"fights": "", "time": "22:00-22:10"},
                   {"fights": "2"}, {"type": "Buffs"}, {"source": "Ann"}, {"ability": "Bol"}, {"view": "Source"}):
            with self.subTest(kw):
                out = self.ask(**{"type": "DamageDone"} | kw if "view" not in kw else kw)
                self.assertIn("error", out["data"])
        self.assertEqual(self.ask(source="Ann", type="DamageDone")["data"]["similar"], ["Ann Lee"])

    def test_time_past_midnight(self):
        at = lambda *a: datetime(2026, 12, *a, tzinfo=timezone.utc)     # noqa: E731
        for began, ended, text, a, b in (
                (at(22, 21), at(23, 2), "23:50-0:10", at(22, 23, 50), at(23, 0, 10)),
                (at(22, 21), at(23, 2), "1:00-1:05", at(23, 1), at(23, 1, 5)),
                (at(22, 0, 5), at(22, 2), "23:50-0:10", at(21, 23, 50), at(22, 0, 10)),
                (at(22, 21, 0, 30), at(22, 23), "21:00-21:05", at(22, 21), at(22, 21, 5))):
            with self.subTest(text, began=began):
                ix = SimpleNamespace(started=began, ended=ended)
                self.assertEqual(localparse.time_window(ix, text), (a, b))

    def test_encounter_without_an_end(self):
        path = self.write(spell(ANN, BOSS, 116, "Bolt", 100))
        data = path.read_bytes()
        path.write_bytes(data[:data.rfind(b"12/22/2026")] + b"12/22/2026 21:01:0")     # still being written
        d = self.ask()["data"]
        self.assertEqual((d["totals"]["damage_done"], d["fights"][0]["unfinished"], d["fights"][0]["duration_s"]),
                         (100, True, 1.0))

    def test_unmeasured_formats_show_no_numbers(self):
        hit = spell(ANN, BOSS, 116, "Bolt", 100)
        for text, kw in ((hit + ",1", {}), (hit, {"head": HEAD.replace("VERSION,22", "VERSION,23")}),
                         (hit, {"head": HEAD.replace("ENABLED,1", "ENABLED,0")})):
            with self.subTest(text[-20:], **kw):
                self.write(text, **kw)
                out = self.ask()["data"]
                self.assertIn("error", out)
                self.assertNotIn("totals", out)
        self.write(*[hit] * 200, hit + ",1", f"SPELL_BUILDING_DAMAGE,{ANN},{BOSS}")
        out = self.ask()
        self.assertEqual(out["data"]["totals"]["damage_done"], 20000)
        self.assertTrue(any("SPELL_BUILDING_DAMAGE" in n for n in out["notes"]))
        self.assertTrue(any("1 lines could not be read" in n for n in out["notes"]))

    def test_which_log(self):
        path = self.write(spell(ANN, BOSS, 116, "Bolt", 100))
        self.write(name="WoWCombatLog-122126_210000.txt")
        for log in ("122226", str(path)):
            self.assertEqual(self.ask(log=log)["data"]["log"], path.name)
        other = self.root / "secret.txt"
        other.write_text("x")
        for log in ("1221_none", "210000", str(other), str(path.with_name("WoWCombatLog-0.txt")),
                    r"\\server\share\WoWCombatLog-1.txt"):
            with self.subTest(log):
                self.assertIn("error", self.ask(log=log)["data"])
        self.cfg.client = self.root / "none"
        self.assertIn("/combatlog", self.ask()["next_step"])


# --- logs_vs_sim --------------------------------------------------------------------


def worn(*items) -> str:
    """19 inventory slots, the given (slot, "id,level,(enchants),(bonuses),()") filled."""
    slots = dict(items)
    return ",".join(f"({slots.get(i, '0,0,(),(),()')})" for i in range(1, 20))


def pull(unit: str, spec=9, talents="(900,901,5),(902,903,1)", gear=worn((1, "50,60,(7,8,0),(),()"), (9, "51,60,(),(77,12),()"))):
    return (f"COMBATANT_INFO,{guid(unit)},0" + ",1" * 22 + f",{spec},[{talents}],(0,0,0,0),[{gear}],"
            f"[{guid(unit)},61,1,0000000000000000,62,1],1,0,0,0")


def aura(unit: str, spell_id: int, what: str) -> str:
    return f'SPELL_AURA_{what},{ANN},{unit},{spell_id},"Aura",0x1,BUFF'


# The sim's consumables: a flask, two foods of one buff, an elixir, a bomb, an oil, a poison.
DRINKS = {i: {"id": i, "type": kind, "itemEffects": [{"buffId": buff}], "unitStats": {"stats": [strength]}, **more}
          for i, kind, buff, strength, more in (
              (1, 2, 101, 0, {}), (2, 3, 102, 5, {}), (3, 3, 103, 9, {}), (4, 11, 104, 0, {}), (5, 5, 105, 0, {}),
              (6, 6, 106, 0, {"temporaryEnchant": {"effectId": 60}}), (7, 13, 107, 0, {"temporaryEnchant": {"effectId": 70}}),
              (8, 7, 108, 0, {}))}


class TestAtPull(LogsCase):
    write = TestLocalParse.write

    def read(self, before, *events):
        (self.root / "Logs").mkdir(exist_ok=True)
        path = self.write(*events, before=before)
        ix = combatlog.index(path)
        e = ix.encounters[0]
        return combatlog.at_pull(path, e.start, e.end, guid(ANN), 300)

    def test_auras(self):
        got = self.read([aura(ANN, 1, "APPLIED"), aura(ANN, 2, "APPLIED"), aura(ANN, 2, "REMOVED"), aura(BOB, 3, "APPLIED"),
                         aura(ANN, 4, "APPLIED"), aura(ANN, 9, "APPLIED").replace("BUFF", "DEBUFF")],
                        aura(ANN, 5, "REMOVED"), aura(ANN, 6, "REFRESH"), aura(ANN, 7, "APPLIED"), aura(ANN, 7, "REMOVED"),
                        aura(ANN, 4, "APPLIED"), aura(BOB, 8, "REMOVED"))
        self.assertEqual(got.auras, {1, 5, 6})      # 4 and 7 came after the pull

    def test_summons(self):
        totem = f'SPELL_SUMMON,{BOB},{PET},%d,"Totem",0x8'
        self.assertEqual(self.read([totem % 10], totem % 11, totem.replace(BOB, BOSS) % 12).summoned, {10, 11})


class TestCasts(LogsCase):
    write = TestLocalParse.write

    def test_a_players_casts(self):
        (self.root / "Logs").mkdir()
        path = self.write(cast(ANN, BOSS, 1, "One"), (2.5, cast(ANN, BOSS, 2, "Two")), (3, cast(BOB, BOSS, 3, "Three")),
                          (4, cast(ANN, BOSS, 4, "Four").replace("SUCCESS", "FAILED")), before=[cast(ANN, BOSS, 5, "Long before")])
        text = path.read_bytes()
        path.write_bytes(text.replace(
            line("21:01:00.000", 'ENCOUNTER_START,9,"Boss",3,10,1').encode(),
            line("21:00:56.000", cast(ANN, BOSS, 6, "Just before")).encode()
            + line("21:01:00.000", 'ENCOUNTER_START,9,"Boss",3,10,1').encode()) + line(
            "21:02:10.000", cast(ANN, BOSS, 7, "After")).encode())
        e = combatlog.index(path).encounters[0]
        got = combatlog.casts(path, e.start, e.end, guid(ANN), 10)
        self.assertEqual([(c.at_s, c.spell, c.name) for c in got], [(-4.0, 6, "Just before"), (1.0, 1, "One"), (2.5, 2, "Two")])


SIM_DB = mock.Mock(spells={10: "Bolt", 11: "Bolt", 12: "Slam", 13: "Spark"}, consumables={50: {"name": "Potion"}})
SIM_RUN = {"Seconds": 60.0, "Actions": [
    {"Spell": 10, "Pressed": True, "Casts": 6, "Damage": 600, "Threat": 60},
    {"Spell": 11, "Casts": 6, "Damage": 60, "Threat": 6},                   # what the bolt sets off
    {"Spell": 12, "Pressed": True, "Casts": 3, "Damage": 0, "Threat": 30},
    {"Spell": 13, "Casts": 9, "Damage": 90, "Threat": 9},
    {"Item": 50, "Pressed": True, "Casts": 1, "Damage": 0, "Threat": 0},
    {"Other": 3, "Casts": 30, "Damage": 300, "Threat": 30},
    {"Spell": 12, "Pet": "Rex", "Casts": 5, "Damage": 50, "Threat": 5}],
    "Log": "\n".join((
        "[-2.00] [ (#1)] Casting {ItemID: 50} (Cost = 0.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s) APL: prepull 1",
        "[0.00] [ (#1)] Casting {SpellID: 10} (Cost = 5.000, Cast Time = 1.5s, GCD = 1.5s, Effective Time = 1.5s) APL: priority 2",
        "[0.10] [ (#1)] Casting {SpellID: 12, Tag: 1} (Cost = 0.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s) APL: priority 3",
        "[0.90] [ (#1)] Casting {SpellID: 12} (Cost = 15.000, Cast Time = 0s, GCD = 0s, Effective Time = 0s) APL: priority 3"))}


class TestRotation(unittest.TestCase):
    def compare(self, *logged, run=SIM_RUN):
        names_ = mock.Mock(client=lambda kind, i: None, used=lambda item: {500} if item == 50 else set())
        with mock.patch("scryer.modules.sim.casts.db", lambda: SIM_DB):
            return rotation.compare([combatlog.Cast(*c) for c in logged], 120, run, names_)

    def test_per_minute_and_opener(self):
        got = self.compare((-3, 500, "Quaff"), (1, 10, "Bolt"), (2, 9, "Bolt"), (2.1, 11, "Bolt"), (3, 13, "Spark"),
                           (4, 99, "Kick"), (5, 75, "Auto Shot"))
        # 9 is a rank the sim does not play; 11 and 13 the sim does not cast itself.
        self.assertEqual(got["per_minute"], [
            {"ability": "Bolt", "logged": 1.0, "sim": 6}, {"ability": "Slam", "logged": 0.0, "sim": 3},
            {"ability": "Quaff", "logged": 0.0, "sim": 1}, {"ability": "Kick", "logged": 0.5, "sim": 0}])
        self.assertEqual(got["not_compared"], ["Bolt", "Spark"])
        self.assertEqual(got["opener"], {"logged": ["-3.0 Quaff", "1.0 Bolt", "2.0 Bolt", "4.0 Kick"],
                                         "sim": ["-2.0 Potion", "0.9 Slam", "1.5 Bolt"]})

    def test_rows_are_capped(self):
        got = self.compare(*((1, 1000 + i, f"Spell {i}") for i in range(30)))
        self.assertEqual((len(got["per_minute"]), got["more_abilities"], len(got["opener"]["logged"])),
                         (rotation.ROWS, 33 - rotation.ROWS, rotation.OPENER))

    def test_an_older_sim(self):
        self.assertIsNone(self.compare((1, 10, "Bolt"), run={"Dps": 1}))


class TestBuffs(unittest.TestCase):
    PRESET = {"raid": {"buffs": {"battleShout": 1, "windfuryTotem": True, "markOfTheWild": True}, "debuffs": {"sunderArmor": True},
                       "parties": [{"buffs": {"manaSpringTotem": "TristateEffectImproved", "darkInspiration": 5}, "players": [
                           {"buffs": {"greaterBlessingOfMight": 1}, "consumables": {
                               "flaskId": 1, "foodId": 2, "elixirIds": [4], "extraIds": [8, 5], "mhImbueId": 6,
                               "mhWeaponImbueId": 7, "offensivePotId": 9}}]}]}}

    def seen(self, auras=(), summoned=(), imbues=(0, 0)):
        return buffs.as_seen(self.PRESET, set(auras), set(summoned), imbues, DRINKS,
                             lambda spell: {500} if spell in (102, 103) else set())

    def test_nothing_seen(self):
        before = json.dumps(self.PRESET)
        raid = self.seen()["raid"]
        party = raid["parties"][0]
        self.assertEqual((raid["buffs"], party["buffs"], raid["debuffs"], party["players"][0]),
                         ({}, {"darkInspiration": 5}, {"sunderArmor": True}, {"buffs": {}, "consumables": {
                             "flaskId": 0, "foodId": 0, "elixirIds": [], "extraIds": [5], "mhImbueId": 0, "ohImbueId": 0,
                             "mhWeaponImbueId": 7, "offensivePotId": 9}}))
        self.assertEqual(json.dumps(self.PRESET), before)

    def test_all_seen_is_the_preset(self):
        got = self.seen({11551, 21850, 19838, 101, 500, 104, 108}, {10614, 10497}, (60, 0))
        self.assertEqual(got["raid"]["parties"][0]["players"][0]["consumables"].pop("ohImbueId"), 0)
        self.assertEqual(got, self.PRESET)

    def test_other_ranks_and_food(self):
        got = self.seen({25289, 25916, 500}, {25359}, (0, 60))["raid"]
        player = got["parties"][0]["players"][0]
        self.assertEqual((got["buffs"], player["buffs"], player["consumables"]["foodId"], player["consumables"]["ohImbueId"]),
                         ({"battleShout": 2, "graceOfAirTotem": 2}, {"greaterBlessingOfMight": 2}, 2, 6))
        self.assertEqual(buffs.consumed({500}, [], DRINKS, lambda s: {500} if s in (102, 103) else set()), {3: [3]})

    def test_presets(self):
        """Every buff a shipped preset turns on is judged, or named as kept."""
        from scryer.modules.sim.paths import PRESETS_DIR
        known = {(where, key) for where, key, _ in buffs.AURAS + buffs.TOTEMS}
        for path in sorted(PRESETS_DIR.glob("*.json")):
            raid = json.loads(path.read_text(encoding="utf-8"))["raid"]
            party = raid["parties"][0]
            for where, part in ((buffs.RAID, raid), (buffs.PARTY, party), (buffs.PLAYER, party["players"][0])):
                for key, value in (part.get("buffs") or {}).items():
                    if value and value != "TristateEffectMissing" and key not in buffs.KEPT:
                        self.assertIn((where, key), known, path.name)


class TestVersus(LogsCase):
    NAMES = {("class_of_spec", 9): 8, ("talent", 901): 1001, ("talent", 903): 1003, ("spell", 61): "Spirit"}
    SIM = {"spec": "a_mage", "race": "RaceTroll", "dps": 50.0, "sd": 5.0, "error_pct": 0.1, "iterations": 900,
           "lost": [], "run": SIM_RUN, "request": {"raid": {"parties": [{"players": [{"consumables": {
               "flaskId": 1, "potions": [2, 3], "elixirIds": [4, 1]}, "buffs": {"thorns": True}}],
               "buffs": {"manaSpringTotem": "TristateEffectMissing"}}], "buffs": {"battleShout": 1, "windfuryTotem": False},
               "debuffs": {"sunderArmor": True}}, "encounter": {"targets": [{"level": 63}]}}}
    PROFILE = {"guid": guid(ANN), "name": "Ann", "class": "mage", "race": "Undead"}

    def setUp(self):
        super().setUp()
        # These keep the simdb.db they find when first imported: load them before it is faked.
        importlib.import_module("scryer.modules.sim.characters")
        importlib.import_module("scryer.modules.sim.casts")
        self.cfg.client = self.root
        (self.root / "Logs").mkdir()
        self.saved, self.asked = [self.PROFILE], []
        trees = self.root / "trees"
        trees.mkdir()
        (trees / "mage.json").write_text(json.dumps([
            {"talents": [{"definitionId": 1000}, {"definitionId": 1001}]}, {"talents": [{"definitionId": 1003}]},
            {"talents": []}]))

        def simulate(who, race, seconds, targets, target, change=None):
            self.asked.append((who, race, seconds, targets, target))
            out = {**self.SIM, "race": race or "RaceTroll"}
            return {**out, "changed": {**self.SIM, "dps": 40.0, "request": change(self.SIM["request"])}} if change else out

        for what, new in (("scryer.modules.sim.harness.require_built", lambda: None),
                          ("scryer.modules.sim.source", lambda: "the sim"),
                          ("scryer.modules.characters.trees_dir", lambda root: trees),
                          ("scryer.modules.logs.versus.saved_characters", lambda cfg: self.saved),
                          ("scryer.modules.logs.versus.simulate", simulate),
                          ("scryer.modules.sim.simdb.db", lambda: mock.Mock(consumables=DRINKS)),
                          ("scryer.modules.sim.casts.db", lambda: SIM_DB),
                          ("scryer.modules.sim.paths._current", None),      # put back after the test
                          ("scryer.modules.logs.names.Names.client", lambda _, kind, i: self.NAMES.get((kind, i)))):
            p = mock.patch(what, new)
            p.start()
            self.addCleanup(p.stop)

    write = TestLocalParse.write

    def ask(self, **kw):
        return versus.logs_vs_sim(self.cfg, **kw)

    def log(self, *events, seconds=60):
        path = self.write(pull(ANN), pull(BOB), spell(ANN, BOSS, 116, "Bolt", 1500), spell(PET, ADD.format(1), 5, "Bite", 300),
                          swing(BOB, BOSS, 900), *events, before=[f'SPELL_SUMMON,{ANN},{PET},1,"Rex",0x4'])
        path.write_bytes(path.read_bytes().replace(b"1,10000\r", b"1,%d000\r" % seconds))

    def test_combatant(self):
        c = combatlog.combatant(line("21:01:00.000", pull(ANN)).encode())
        self.assertEqual((c.guid, c.spec_id, c.talents, c.auras), (guid(ANN), 9, {901: 5, 903: 1}, [61, 62]))
        self.assertEqual((c.gear[0], c.gear[8]["bonuses"], c.gear[1]["id"], len(c.gear)),
                         ({"id": 50, "enchant": 7, "temporary": 8, "bonuses": []}, [77, 12], 0, 19))
        good = pull(ANN)
        for bad in (good[:-2], good.replace("(0,0,(),(),())", "(0,0,(),())"), good.replace(",9,[", ",x,["),
                    pull(ANN, gear="(0,0,(),(),())"), good.replace("(900,901,5)", "(900,901)")):
            with self.subTest(bad[-40:]), self.assertRaises(combatlog.LogError):
                combatlog.combatant(line("21:01:00.000", bad).encode())

    def test_from_the_log(self):
        self.log((5, died(ANN)))
        out = self.ask()
        d = out["data"]
        who, race, seconds, targets, target = self.asked[0]
        self.assertEqual((race, seconds, targets, target), ("RaceUndead", 60, 1, None))
        self.assertEqual((who["class"], who["spec"], who["talents"]), ("mage", "arcane", "05-1"))
        self.assertEqual((who["gear"][0], who["gear"][5], who["gear"][1]),     # inventory slot 9 is the sim's sixth
                         ({"id": 50, "enchant": 7, "bonuses": []}, {"id": 51, "enchant": 0, "bonuses": [77, 12]}, None))
        self.assertEqual(d["logged"], {"damage": 1800, "dps": 30.0, "time_s": 60.0, "died_at_s": [5.0],
                                       "top_targets": [{"name": "Boss", "total": 1500}, {"name": "Add", "total": 300}]})
        self.assertEqual((d["gap"], d["sim"]["race_from"], d["not_simmed"], d["auras_at_pull"]),
                         ({"dps": -20.0, "logged_pct_of_sim": 60.0, "in_one_fight_sds": -4.0, "from_buffs": -10.0,
                           "left": -10.0, "logged_pct_of_sim_as_buffed": 75.0}, "the saved character", [],
                          ["Spirit", "spell 62"]))
        self.assertEqual(d["sim_as_buffed"], {"dps": 40.0, "error_pct_95": 0.1, "iterations": 900, "one_fight_sd": 5.0,
                                              "without": ["battle shout", "thorns", "item 1", "item 4"], "with": []})
        self.assertEqual(d["sim_assumes"], {"buffs": ["battle shout", "thorns"], "debuffs": ["sunder armor"],
                                            "consumables": ["item 1", "item 4"], "targets": 1, "target_level": 63})
        self.assertEqual((out["verified"], out["source"]), ("simulated", "combat log WoWCombatLog-122226_210000.txt; the sim"))

    def test_casts(self):
        self.log((1, cast(ANN, BOSS, 10, "Bolt")), (2, cast(ANN, BOSS, 99, "Kick")), (3, cast(BOB, BOSS, 12, "Slam")))
        out = self.ask()
        got = out["data"]["casts"]
        self.assertEqual((got["next_to"], got["opener"]["logged"]), ("sim_as_buffed", ["1.0 Bolt", "2.0 Kick"]))
        self.assertEqual(got["per_minute"][0], {"ability": "Bolt", "logged": 1.0, "sim": 6})
        self.assertIn(rotation.NOTE, out["notes"])
        with mock.patch.dict(self.SIM, run={"Dps": 1}):
            out = self.ask()
        self.assertNotIn("casts", out["data"])
        self.assertIn("scryer sim build", " ".join(out["notes"]))

    def test_buffs_of_the_log(self):
        """Buffs the pull line lacks count when the log's events show them."""
        self.log((1, aura(ANN, 25289, "REMOVED")), (2, aura(ANN, 9910, "APPLIED")), (3, aura(BOB, 25898, "REMOVED")),
                 (4, f'SPELL_SUMMON,{BOB},{PET},10614,"Windfury Totem",0x8'), (5, aura(ANN, 16609, "REFRESH")))
        d = self.ask()["data"]
        self.assertEqual((d["sim_as_buffed"]["without"], d["sim_as_buffed"]["with"]),
                         (["thorns", "item 1", "item 4"], ["windfury totem"]))
        self.assertEqual((d["auras_at_pull"], d["not_simmed"]),
                         (["Spirit", "spell 16609", "spell 25289", "spell 62"], ["spell 16609"]))

    def test_another_player(self):
        self.log()
        d = self.ask(player="bob-ray", targets=2, target=0.5)["data"]
        self.assertEqual((d["player"]["name"], d["logged"]["dps"], d["sim"]["race"], d["sim"]["race_from"]),
                         ("Bob Ray", 15.0, "RaceTroll", "the sim's preset"))
        self.assertEqual(self.asked[0][1:], (None, 60, 2, 0.5))
        self.assertEqual(self.ask(player="Bob Ray", race="night elf")["data"]["sim"]["race"], "RaceNightElf")
        self.assertEqual(self.ask(player="Bob Ray", race="Night Elf")["data"]["sim"]["race"], "RaceNightElf")

    def test_what_is_not_simmed_is_named(self):
        self.write(pull(ANN, talents="(900,901,5),(902,905,2)", gear=worn((9, "51,60,(),(77),()"))), spell(
            ANN, BOSS, 116, "Bolt", 1500))
        path = next((self.root / "Logs").iterdir())
        path.write_bytes(path.read_bytes().replace(b"1,10000\r", b"1,60000\r"))
        with mock.patch.dict(self.NAMES, {("talent", 905): 1999}):
            lost = self.ask()["data"]["not_simmed"]
        self.assertEqual(len(lost), 1)
        self.assertIn("2 talent points", lost[0])

    def test_refused(self):
        self.log()
        self.assertEqual(self.ask(player="Zed")["data"]["players"], ["Ann Lee", "Bob Ray"])
        self.assertIn("not both", self.ask(link=CODE, log="x")["data"]["error"])
        self.assertIn("1 or more", self.ask(targets=0)["data"]["error"])
        self.saved = []
        self.assertIn("saved characters", self.ask()["data"]["error"])
        with mock.patch.dict(self.NAMES, clear=True):
            self.assertIn("client data", self.ask(player="Ann Lee")["data"]["error"])
        self.cfg.modules = {"sim": False}
        self.assertIn("turned off", self.ask(player="Ann Lee")["data"]["error"])
        self.cfg.modules = {}
        self.log(seconds=9)
        self.assertIn("too short", self.ask(player="Ann Lee")["data"]["error"])
        self.assertEqual(self.asked, [])

    def test_errors_of_the_sim(self):
        self.log()
        with mock.patch("scryer.modules.logs.versus.simulate", side_effect=ValueError("the sim has no spec")):
            self.assertIn("no spec", self.ask()["data"]["error"])
        with mock.patch("scryer.modules.sim.harness.require_built",
                        side_effect=RuntimeError("not built. Run: scryer sim build")):
            out = self.ask(link=CODE, api=self.api())
        self.assertEqual((self.queries, "scryer sim build" in out["next_step"]), (0, True))    # no point is spent

    def report_answers(self, **event):
        info = {"timestamp": 80001, "type": "combatantinfo", "fight": 3, "sourceID": 1, "specID": 9,
                "talentTree": [{"id": 901, "rank": 5, "nodeID": 900}, {"id": 903, "rank": 1, "nodeID": 902}],
                "gear": [{"id": 50, "permanentEnchant": 7}] + [{"id": 0}] * 7 + [{"id": 51, "bonusIDs": [12]}],
                "auras": [{"name": "Spirit", "ability": 61}], **event}
        table = {"entries": [{"id": 1, "name": "Ann", "total": 1800, "activeTime": 45000,
                              "targets": [{"name": "Add", "total": 300}, {"name": "First Boss", "total": 1500}]}],
                 "totalTime": 90000}
        return (report_answer(report()), report_answer({"revision": 1, "visibility": "public", "events": {
            "data": [info], "nextPageTimestamp": None}}, 1), table_answer(table), self.cast_answer())

    def cast_answer(self, **page):
        def event(at, what="cast", source=1):
            return {"timestamp": 80000 + at, "type": what, "sourceID": source, "abilityGameID": 10, "fight": 3}
        return report_answer({"revision": 1, "visibility": "public", "events": {
            "data": [event(500, "begincast"), event(2000), event(3000, source=2)], "nextPageTimestamp": None, **page}}, 1)

    def test_from_a_report(self):
        out = self.ask(link=CODE, fight="3", api=self.api(*self.report_answers()))
        d, who = out["data"], self.asked[0][0]
        self.assertEqual((who["talents"], who["gear"][0]["enchant"], who["gear"][5]["bonuses"]), ("05-1", 7, [12]))
        self.assertEqual(d["logged"], {"damage": 1800, "dps": 20.0, "time_s": 90.0, "active_pct": 50.0, "top_targets": [
            {"name": "First Boss", "total": 1500}, {"name": "Add", "total": 300}]})
        self.assertNotIn("sim_as_buffed", d)        # its pull lists too few buffs
        self.assertNotIn("left", d["gap"])
        self.assertIn(versus.REPORT_NOTE, out["notes"])
        self.assertEqual((d["cached"], d["private"], d["source_url"][-8:], d["sim"]["race"], self.queries),
                         (False, False, "#fight=3", "RaceUndead", 4))
        self.assertEqual((d["casts"]["next_to"], len(d["casts"]["opener"]["logged"])), ("sim", 1))
        self.assertTrue(d["casts"]["opener"]["logged"][0].startswith("2.0 "))
        self.assertTrue(self.ask(link=f"https://www.warcraftlogs.com/reports/{CODE}#fight=3", api=self.api())["data"]["cached"])

    def test_a_report_without_its_casts_still_answers(self):
        out = self.ask(link=CODE, fight="3", api=self.api(*self.report_answers()[:3], self.cast_answer(nextPageTimestamp=90000)))
        self.assertEqual((out["data"]["logged"]["dps"], "casts" in out["data"]), (20.0, False))
        self.assertIn("do not fit one page", " ".join(out["notes"]))

    def test_report_format(self):
        out = self.ask(link=CODE, fight="3", api=self.api(*self.report_answers(talentTree=[{"id": 1}])))
        self.assertIn("format", out["data"]["error"])
        self.assertEqual(self.asked, [])


class TestVersusJob(unittest.TestCase):
    def test_job(self):
        """What the sim is asked: the build as it is, for the fight's length."""
        from scryer.modules.sim.gear import Gear
        jobs, bases = [], []

        def one(job, base):
            jobs.append(job)
            bases.append(json.loads(Path(base).read_text(encoding="utf-8")))
            return {"Err": "", "Dps": 50.0, "DpsSd": 5.0, "ErrorPct": 0.2, "Iterations": 900}

        who = {"class": "warlock", "spec": "affliction", "talents": "5", "gear": []}
        with (mock.patch("scryer.modules.sim.harness.one", one),
              mock.patch("scryer.modules.sim.characters.sim_spec", lambda p: "aff_warlock"),
              mock.patch("scryer.modules.sim.characters.gear", lambda p: (Gear([(50, 12)], {0: 7}), ["a note"])),
              mock.patch("scryer.modules.sim.tables.player", lambda spec: {"race": "RaceOrc"}),
              mock.patch("scryer.modules.sim.tables.check_race", lambda spec, race: None)):
            got = versus.simulate(who, None, 123.45, 1, None)
            versus.simulate(who, "RaceTroll", 60, 3, 0.5)
            both = versus.simulate(who, None, 60, 1, None, lambda request: {"only": sorted(request)[0]})
            with self.assertRaises(ValueError):
                versus.simulate(who, None, 60, 1, -1)
        self.assertEqual({k: jobs[0][k] for k in ("items", "race", "talents", "duration", "targetMetric", "full")},
                         {"items": [{"slot": 0, "id": 50, "suffix": 12, "enchant": 7}], "race": "RaceOrc", "talents": "5",
                          "duration": 123.5, "targetMetric": "PrecisionMetricDps", "full": True})
        self.assertNotIn("targets", jobs[0])
        self.assertNotIn("changed", got)
        self.assertEqual((jobs[2], bases[3]), (jobs[3], both["changed"]["request"]))      # the same job on another base
        self.assertEqual((both["changed"]["dps"], list(bases[3])), (50.0, ["only"]))
        self.assertEqual((jobs[1]["targets"], jobs[1]["targetErrorPct"], jobs[1]["race"]), (3, 0.5, "RaceTroll"))
        self.assertEqual((got["spec"], got["dps"], got["lost"], got["error_pct"]), ("aff_warlock", 50.0, ["a note"], 0.2))
        self.assertTrue(versus.assumed(got["request"], mock.Mock(client=lambda kind, i: None), 1)["buffs"])

    def test_no_spec(self):
        with mock.patch("scryer.modules.sim.characters.sim_spec", lambda p: None), \
                self.assertRaisesRegex(ValueError, "no spec for this holy disc priest"):
            versus.simulate({"class": "priest", "spec": "holy_disc", "talents": "5"}, None, 60, 1, None)


if __name__ == "__main__":
    unittest.main()
