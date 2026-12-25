"""logs module: report links, the query guard, the API client, stored
credentials and the combat log index. No live API calls; every combat log line
is synthetic."""
from __future__ import annotations

import ctypes
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from scryer.core import registry
from scryer.modules.logs import client as C
from scryer.modules.logs import combatlog, credentials, probe, refs

CODE = "aBcDeFgH12345678"
SECRET, TOKEN = "s3cr3t-value", "t0ken-value"


class TestModule(unittest.TestCase):
    def test_parked(self):
        self.assertEqual(registry.discover().modules["logs"].state, "parked")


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


class TestCredentials(unittest.TestCase):
    def test_round_trip(self):
        target = f"Scryer/test/{uuid.uuid4()}"      # never the user's own entry
        self.addCleanup(credentials.delete, target)
        self.assertIsNone(credentials.load(target))
        credentials.save("id", SECRET, target)
        self.assertEqual(credentials.load(target), ("id", SECRET))
        self.assertTrue(credentials.delete(target))
        self.assertFalse(credentials.delete(target))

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


if __name__ == "__main__":
    unittest.main()
