"""Live checks of the Warcraft Logs API, run by the user from the repo root.

    python -m scryer.modules.logs.probe set-client      store the API client (asks for it)
    python -m scryer.modules.logs.probe forget-client   delete it and everything stored from the API
    python -m scryer.modules.logs.probe sign-in [--redirect URL]   let Scryer read your own private reports
    python -m scryer.modules.logs.probe sign-out        delete that sign-in
    python -m scryer.modules.logs.probe status          what logs_status returns (one query, two when signed in)
    python -m scryer.modules.logs.probe user-points --report URL
    python -m scryer.modules.logs.probe call TOOL [name=value ...]   run a logs tool
    python -m scryer.modules.logs.probe tables --report URL [--fight N]
    python -m scryer.modules.logs.probe formats --report URL [--fight N]
    python -m scryer.modules.logs.probe run [--host H] [--report URL]

`run` sends up to five small queries and writes data_root/logs/probe.json (the
rate limit fields, the zones, each answer's cache headers and point readings,
how many fights the report has and which raid zone it is of) and data_root/logs/schema.json (field names,
arguments and descriptions, which carry the point labels). Neither holds a
token, a secret or anything else from the report.

`tables` reads each kind of table for one fight (the last boss attempt unless
--fight names one), prints its cost and top-level keys, and leaves the tables in
the cache.

`formats` sends each query of the rankings, character, guild and event tools once
(about 20 queries, none after 40 points) and writes what each cost and which keys
it holds to data_root/logs/formats.json, without names. The report must be public.

`sign-in` opens Warcraft Logs' consent page in the browser and waits for its
answer on this computer. The redirect URL must be registered with the API client
exactly as it is given here.

`user-points` reads one report as the signed-in user with @onlySpendUserPoints
and prints what it cost and whose points paid.

The API documentation names www.warcraftlogs.com only, and that is the default
whatever site a report link is on. --host tries another Warcraft Logs host.
"""
from __future__ import annotations

import argparse
import getpass
import inspect
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import get_type_hints

from scryer.core import config as config_mod
from scryer.core import registry
from scryer.modules import logs
from scryer.modules.logs import access, cache
from scryer.modules.logs import client as client_mod
from scryer.modules.logs import credentials, formats, ledger, refs, reports, signin, status, tables
from scryer.modules.logs.access import at

_REF = "name kind ofType { name kind ofType { name kind ofType { name kind } } }"
SCHEMA = f"""query {{ __schema {{ queryType {{ name }} mutationType {{ name }}
  directives {{ name description locations }}
  types {{ name kind description enumValues {{ name description }}
    inputFields {{ name description type {{ {_REF} }} }}
    fields {{ name description type {{ {_REF} }}
      args {{ name description defaultValue type {{ {_REF} }} }} }} }} }} }}"""
QUERIES = {
    "limits": '{ __type(name: "RateLimitData") { fields { name description } } }',
    "zones": "{ worldData { zones { id name encounters { id name } } } }",
}
REPORT = """query($code: String!) { reportData { report(code: $code) {
  title visibility startTime endTime zone { id name }
  fights { id name encounterID difficulty kill startTime endTime inProgress } } } }"""

ZONE = """query($id: Int!) { worldData { zone(id: $id) { id name frozen
  expansion { id name } encounters { id name } difficulties { id name sizes }
  partitions { id name default } } } }"""

FILES = ("probe.json", "schema.json", "formats.json")


def typed(text: str) -> str:
    """`text` from the hidden prompt without arrow and other special keys, which
    Windows delivers there as \\x00 or \\xe0 plus a second character."""
    return re.sub("[\x00\xe0].", "", text, flags=re.S).strip()


def run(client: client_mod.Client, out: Path, report: refs.ReportRef | None) -> dict:
    client.token()                      # a refused sign-in ends the run after one request
    found: dict = {"host": client.host, "calls": {}}

    def call(name: str, query: str, variables: dict | None = None):
        try:
            r = client.query(query, variables)
        except client_mod.LimitReached:
            raise
        except client_mod.ApiError as exc:
            found["calls"][name] = {"failed": str(exc)}
            return None
        found["calls"][name] = {"errors": r.errors, "budget": r.budget, "cache_headers": r.headers}
        return r.data

    try:
        found["limits"] = call("limits", QUERIES["limits"])
        found["zones"] = call("zones", QUERIES["zones"])
        if report:
            got = at(call("report", REPORT, {"code": report.code}), "reportData", "report")
            fights, zone = at(got, "fights"), at(got, "zone")
            found["fight_count"] = len(fights) if isinstance(fights, list) else None
            found["report_zone"] = zone
            if at(zone, "id") is not None:
                found["zone_by_id"] = at(call("zone", ZONE, {"id": zone["id"]}), "worldData", "zone")
        schema = call("schema", SCHEMA)
    except client_mod.LimitReached as exc:
        found["stopped"], schema = str(exc), None
    out.mkdir(parents=True, exist_ok=True)
    (out / FILES[0]).write_text(json.dumps(found, indent=2), encoding="utf-8")
    if schema:
        (out / FILES[1]).write_text(json.dumps(schema, indent=2), encoding="utf-8")
    return found


def forget(out: Path) -> list[str]:
    """Deletes all that is stored from the API; the names of the files deleted."""
    gone = [n for n in (*FILES, ledger.FILE.name, cache.FILE.name) if (out / n).is_file()]
    for n in gone:
        (out / n).unlink()
    return gone


def call(cfg, tool: str, pairs: list[str]) -> dict:
    """The answer of a logs tool, its arguments given as name=value."""
    host = registry.ToolHost("logs", SimpleNamespace(config=cfg))
    logs.register(host)
    fns = {t.name: t.fn for t in host.tools}
    if tool not in fns:
        raise ValueError(f"no tool {tool!r}; the tools are {', '.join(fns)}")
    types, args = get_type_hints(fns[tool]), {}
    for pair in pairs:
        name, eq, value = pair.partition("=")
        if not eq or name not in inspect.signature(fns[tool]).parameters:
            raise ValueError(f"{pair!r} is not name=value for {tool}"
                             f"{inspect.signature(fns[tool])}")
        if types[name] is bool:
            args[name] = value.strip().lower() in ("true", "1", "yes")
        else:
            args[name] = types[name](value)
    return fns[tool](**args)


def user_points(client: client_mod.Client, ref: refs.ReportRef) -> dict:
    """One report read on the user's points only: what it cost, nothing of the report."""
    r = client.query(reports.OWN_REPORT, {"code": ref.code}, user=True, only_user_points=True)
    got = at(r.data, "reportData", "report")
    owner, me = at(got, "owner", "id"), at(r.data, "userData", "currentUser", "id")
    return {"report_read": got is not None, "visibility": at(got, "visibility"),
            "own_report": None if owner is None or me is None else owner == me,
            "cost": at(r.budget, "currentRequest"), "errors": r.errors}


def read_tables(api: access.Api, ref: refs.ReportRef, fight: str) -> list[dict]:
    """Reads each kind of table once; what each cost and its top-level keys."""
    report = reports.load(api, ref)
    fights = reports.pick_fights(report, fight, ref.fight or "last")
    out = [{"table": "report", "points": api.points}]
    for kind, view in [(t, "Default") for t in tables.TYPES] + [("DamageDone", "Ability"),
                                                                 ("DamageDone", "Target")]:
        before = api.points
        try:
            got = tables.fetch(api, ref, report, fights, {**tables.DEFAULTS, "type": kind, "view": view})
        except access.LogsError as exc:
            out.append({"table": f"{kind}/{view}", "failed": str(exc)})
            continue
        spent = None if api.points is None or before is None else round(api.points - before, 2)
        out.append({"table": f"{kind}/{view}", "points": spent, "keys": {
            k: f"{type(v).__name__}[{len(v)}]" if isinstance(v, (list, dict)) else type(v).__name__
            for k, v in got.items()}})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scryer.modules.logs.probe",
                                 description="Live checks of the Warcraft Logs API.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("set-client", help="store the API client in the Windows Credential Manager")
    sub.add_parser("forget-client", help="delete the stored API client and everything stored from the API")
    s = sub.add_parser("sign-in", help="sign in at Warcraft Logs in the browser, for your own private reports")
    s.add_argument("--redirect", default=signin.REDIRECT, metavar="URL",
                   help="the redirect URL registered with the API client (default: %(default)s)")
    sub.add_parser("sign-out", help="delete the sign-in")
    u = sub.add_parser("user-points", help="read a report on your own points only and print its cost (one query)")
    u.add_argument("--report", required=True, help="a report link or code")
    c = sub.add_parser("call", help="run a logs tool and print its answer")
    c.add_argument("tool")
    c.add_argument("args", nargs="*", metavar="name=value")
    t = sub.add_parser("tables", help="read each kind of table for one fight (about 17 queries)")
    t.add_argument("--report", required=True, help="a report link or code")
    t.add_argument("--fight", default="", help="a fight ID (default: the link's, else the last boss attempt)")
    f = sub.add_parser("formats", help="send each query of the rankings, character, guild and event tools once (about 20)")
    f.add_argument("--report", required=True, help="the link or code of a public report")
    f.add_argument("--fight", default="", help="a fight ID (default: the link's, else the last boss attempt)")
    sub.add_parser("status", help="sign-in state, points left and stored files (one query, two when signed in)")
    r = sub.add_parser("run", help="query the live API and record what it answers")
    r.add_argument("--host", default=client_mod.API_HOST)
    r.add_argument("--report", help="a report link or code to read")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "set-client":
            have = typed(credentials.stored_secret() or "")
            client_id = input("Client ID: ").strip()
            secret = typed(getpass.getpass("Client secret (not shown" + (
                "; press Enter to keep the stored one): " if have else "): ")))
            credentials.save(client_id, secret or have)
            users = credentials.UserStore()
            if users.load(client_id) is None:
                users.delete()                  # the sign-in of another API client
            print("Stored in the Windows Credential Manager.")
            return 0
        if args.cmd == "forget-client":
            print("API client deleted." if credentials.delete() else "No API client was stored.")
            print("Sign-in deleted." if credentials.UserStore().delete() else "No sign-in was stored.")
            gone = forget(Path(config_mod.load().data_root) / "logs")
            print(f"Files deleted: {', '.join(gone) or 'none'}")
            return 0
        if args.cmd == "sign-out":
            print("Sign-in deleted from this computer. The permission given at Warcraft Logs is not withdrawn." if credentials.UserStore().delete() else "No sign-in was stored.")
            return 0
        if args.cmd in ("sign-in", "user-points"):
            client = access.shared_client(Path(config_mod.load().data_root))
            if client is None:
                print("No API client stored: run set-client first.", file=sys.stderr)
                return 1
            if args.cmd == "user-points":
                out = user_points(client, refs.parse(args.report))
                print(json.dumps(out, indent=2))
                return 0 if out["report_read"] else 1
            signin.redirect(args.redirect)      # refused before the browser is announced
            print("Your browser opens Warcraft Logs: allow the access there. Waiting for up to "
                  f"{signin.WAIT // 60} minutes, Ctrl+C stops.")
            got = signin.sign_in(client, args.redirect)
            print(f"Signed in until {ledger.clock_time(got.expires)}; "
                  + ("Scryer renews it." if got.refresh else "sign in again after that."))
            return 0
        if args.cmd == "status":
            out = status.logs_status(config_mod.load().data_root)
            print(json.dumps(out, indent=2))
            return 0 if out["data"].get("live") else 1
        if args.cmd == "call":
            out = call(config_mod.load(), args.tool, args.args)
            print(json.dumps(out, indent=2))
            return 1 if "error" in out["data"] else 0
        if args.cmd == "tables":
            cfg = config_mod.load()
            api = access.Api(cfg.data_root, cfg.logs_cache_mb)
            for row in read_tables(api, refs.parse(args.report), args.fight):
                print(json.dumps(row))
            print(json.dumps({"queries": api.sent, "points_spent": api.points}))
            return 0
        if args.cmd == "formats":
            cfg = config_mod.load()
            got = formats.run(access.Api(cfg.data_root, cfg.logs_cache_mb), refs.parse(args.report), args.fight)
            path = Path(cfg.data_root) / "logs" / FILES[2]
            path.write_text(json.dumps(got, indent=1), encoding="utf-8")
            for name, c in got["calls"].items():
                print(f"{name}: " + (f"{at(c, 'cost', 'total')} points" if "answer" in c else c.get("failed") or c["skipped"])
                      + (f"; {'; '.join(c['errors'])[:300]}" if c.get("errors") else ""))
            print(json.dumps({k: v for k, v in got.items() if k != "calls"}))
            print(f"Written to {path}")
            return 1 if "stopped" in got else 0
        stored = credentials.load()
        if stored is None:
            print("No API client stored: run set-client first.", file=sys.stderr)
            return 1
        report = refs.parse(args.report) if args.report else None
        root = Path(config_mod.load().data_root)
        out = root / "logs"
        found = run(client_mod.Client(*stored, host=args.host, ledger=ledger.Ledger(root)), out, report)
    except (*access.ERRORS, config_mod.ConfigError, ValueError) as exc:
        print(f"probe: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("probe: stopped", file=sys.stderr)
        return 1
    print(json.dumps({k: v for k, v in found.items() if k not in ("limits", "zones")}, indent=2))
    print(f"Written to {out}")
    return 0 if all("failed" not in c for c in found["calls"].values()) and "stopped" not in found else 1


if __name__ == "__main__":
    sys.exit(main())
