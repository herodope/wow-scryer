"""Live checks of the Warcraft Logs API, run by the user from the repo root.

    python -m scryer.modules.logs.probe set-client      store the API client (asks for it)
    python -m scryer.modules.logs.probe forget-client   delete it, the files `run` wrote and the ledger
    python -m scryer.modules.logs.probe status          what logs_status returns (one query)
    python -m scryer.modules.logs.probe run [--host H] [--report URL]

`run` sends up to five small queries and writes data_root/logs/probe.json (the
rate limit fields, the zones, each answer's cache headers and point readings,
how many fights the report has and which raid zone it is of) and data_root/logs/schema.json (field names,
arguments and descriptions, which carry the point labels). Neither holds a
token, a secret or anything else from the report.

The API documentation names www.warcraftlogs.com only, and that is the default
whatever site a report link is on. --host tries another Warcraft Logs host.
"""
from __future__ import annotations

import argparse
import getpass
import json
import re
import sys
from pathlib import Path

from scryer.core import config as config_mod
from scryer.modules.logs import client as client_mod
from scryer.modules.logs import credentials, ledger, refs, status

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

FILES = ("probe.json", "schema.json")


def typed(text: str) -> str:
    """`text` from the hidden prompt without arrow and other special keys, which
    Windows delivers there as \\x00 or \\xe0 plus a second character."""
    return re.sub("[\x00\xe0].", "", text, flags=re.S).strip()


def _at(data, *path):
    """The value at `path`, or None when any part of it is absent."""
    for key in path:
        data = data.get(key) if isinstance(data, dict) else None
    return data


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
            got = _at(call("report", REPORT, {"code": report.code}), "reportData", "report")
            fights, zone = _at(got, "fights"), _at(got, "zone")
            found["fight_count"] = len(fights) if isinstance(fights, list) else None
            found["report_zone"] = zone
            if _at(zone, "id") is not None:
                found["zone_by_id"] = _at(call("zone", ZONE, {"id": zone["id"]}), "worldData", "zone")
        schema = call("schema", SCHEMA)
    except client_mod.LimitReached as exc:
        found["stopped"], schema = str(exc), None
    out.mkdir(parents=True, exist_ok=True)
    (out / FILES[0]).write_text(json.dumps(found, indent=2), encoding="utf-8")
    if schema:
        (out / FILES[1]).write_text(json.dumps(schema, indent=2), encoding="utf-8")
    return found


def forget(out: Path) -> list[str]:
    """Deletes what `run` wrote and the point ledger; the names of the files deleted."""
    gone = [n for n in (*FILES, ledger.FILE.name) if (out / n).is_file()]
    for n in gone:
        (out / n).unlink()
    return gone


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scryer.modules.logs.probe",
                                 description="Live checks of the Warcraft Logs API.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("set-client", help="store the API client in the Windows Credential Manager")
    sub.add_parser("forget-client", help="delete the stored API client, the probe's files and the ledger")
    sub.add_parser("status", help="sign-in state, points left and stored files (one query)")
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
            print("Stored in the Windows Credential Manager.")
            return 0
        if args.cmd == "forget-client":
            print("API client deleted." if credentials.delete() else "No API client was stored.")
            gone = forget(Path(config_mod.load().data_root) / "logs")
            print(f"Files deleted: {', '.join(gone) or 'none'}")
            return 0
        if args.cmd == "status":
            out = status.logs_status(config_mod.load().data_root)
            print(json.dumps(out, indent=2))
            return 0 if out["data"].get("live") else 1
        stored = credentials.load()
        if stored is None:
            print("No API client stored: run set-client first.", file=sys.stderr)
            return 1
        report = refs.parse(args.report) if args.report else None
        root = Path(config_mod.load().data_root)
        out = root / "logs"
        found = run(client_mod.Client(*stored, host=args.host, ledger=ledger.Ledger(root)), out, report)
    except (client_mod.ApiError, credentials.CredentialError, refs.RefError,
            config_mod.ConfigError) as exc:
        print(f"probe: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({k: v for k, v in found.items() if k not in ("limits", "zones")}, indent=2))
    print(f"Written to {out}")
    return 0 if all("failed" not in c for c in found["calls"].values()) and "stopped" not in found else 1


if __name__ == "__main__":
    sys.exit(main())
