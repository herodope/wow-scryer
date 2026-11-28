"""A small WTL client for the metadata routes.

Scryer never starts WTL. Every call reports unavailability as None instead of
raising; the probe result is kept for PROBE_TTL seconds so a stopped server
costs one short timeout, not one per call.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

PROBE_TIMEOUT = 0.75
CALL_TIMEOUT = 30
PROBE_TTL = 60.0
USER_AGENT = "scryer (local)"

_probes: dict[str, tuple[float, str | None, str]] = {}


class Wtl:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _raw(self, path: str, params: dict | None = None, timeout: float = CALL_TIMEOUT):
        url = self.url + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def probe(self, force: bool = False) -> tuple[str | None, str]:
        """(loaded build or None, reason)."""
        hit = _probes.get(self.url)
        if hit and not force and time.monotonic() - hit[0] < PROBE_TTL:
            return hit[1], hit[2]
        try:
            status, body = self._raw("/casc/buildname", timeout=PROBE_TIMEOUT)
            if status == 200 and body:
                res = (body.decode("utf-8", "replace").strip().strip('"'), "ok")
            else:
                res = (None, f"/casc/buildname returned HTTP {status}")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            res = (None, f"not reachable at {self.url} ({getattr(exc, 'reason', exc)})")
        _probes[self.url] = (time.monotonic(), *res)
        return res

    def get(self, path: str, params: dict | None = None, timeout: float = CALL_TIMEOUT):
        """(HTTP status, body), or (None, None) when WTL does not answer."""
        try:
            return self._raw(path, params, timeout)
        except (urllib.error.URLError, OSError, TimeoutError):
            return None, None

    def json(self, path: str, params: dict | None = None, timeout: float = CALL_TIMEOUT):
        if self.probe()[0] is None:
            return None
        try:
            status, body = self._raw(path, params, timeout)
        except (urllib.error.URLError, OSError, TimeoutError):
            return None
        if status != 200 or not body:
            return None
        try:
            return json.loads(body)
        except ValueError:
            return None

    def header(self, table: str, build: str):
        return self.json(f"/dbc/header/{urllib.parse.quote(table)}", {"build": build})

    def relations(self):
        return self.json("/dbc/relations")

    def relations_to(self, target: str):
        return self.json(f"/dbc/relations/{urllib.parse.quote(target, safe=':')}")

    def mappings(self, table: str | None, build: str, timeout: float = 180):
        return self.json("/dbc/meta/getMappings", {"tableName": table, "build": build}, timeout=timeout)
