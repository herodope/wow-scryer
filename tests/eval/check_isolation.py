"""Check that Scryer runs without a folder it must not depend on.

    python -m tests.eval.check_isolation --forbid <folder> [--forbid <folder> ...]

Installs an audit hook (sys.addaudithook) that records every file open,
directory listing, SQLite connection, chdir and subprocess whose path,
arguments or working directory lies under a forbidden folder, then runs, on
the scryer.toml found as the CLI finds it: doctor; data_resolve, data_query,
data_history and data_schema; extract_status; patch_diff for every
consecutive retained pair and hotfix_diff for every overlay and snapshot
wave; kb_search; api_lookup; and scryer patchday --dry-run (its child
processes are checked by their command line and working directory only).
Finally every loaded module's file is checked. Exit 1 on any access.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys
import types
from pathlib import Path

HITS: list[str] = []
FORBID: list[str] = []
EVENTS = {"open", "os.listdir", "os.scandir", "os.chdir", "sqlite3.connect", "subprocess.Popen",
          "os.mkdir", "os.remove", "os.rename", "shutil.copyfile", "shutil.rmtree"}


def _norm(x) -> str | None:
    if isinstance(x, (str, bytes, os.PathLike)):
        try:
            s = os.fsdecode(x)
        except (TypeError, ValueError):
            return None
        return os.path.normcase(os.path.abspath(s)) if s and not s.startswith("file:") else (
            os.path.normcase(s[5:].split("?")[0].lstrip("/")) if s.startswith("file:") else None)
    return None


def _forbidden(x) -> bool:
    if isinstance(x, (list, tuple)):
        return any(_forbidden(y) for y in x)
    s = _norm(x)
    return bool(s) and any(s == f or s.startswith(f + os.sep) for f in FORBID)


def hook(event, args):
    if event not in EVENTS:
        return
    if any(_forbidden(a) for a in args):
        HITS.append(f"{event}: {args[:3]!r}")


def step(label, fn):
    buf = io.StringIO()
    before = len(HITS)
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            out = fn()
        state = "error" if isinstance(out, dict) and "error" in (out.get("data") or {}) else "ran"
    except SystemExit as exc:
        state = f"exit {exc.code}"
    except Exception as exc:  # noqa: BLE001 - reported, not fatal
        state = f"raised {type(exc).__name__}: {exc}"
    new = len(HITS) - before
    print(f"  {'ok  ' if not new else 'HIT '} {label} ({state}){'' if not new else f': {new} access(es)'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--forbid", action="append", required=True, type=Path)
    a = ap.parse_args(argv)
    FORBID.extend(os.path.normcase(os.path.abspath(p)) for p in a.forbid)
    sys.addaudithook(hook)

    from scryer.core import context as context_mod
    from scryer.core import datamine as dm_mod
    from scryer.core import doctor
    from scryer.core import registry as registry_mod
    from scryer.modules.data import builds as builds_mod
    from scryer.modules.extract import patchday

    ctx = context_mod.load()
    cfg = ctx.config
    print(f"forbidden: {', '.join(FORBID)}; config {cfg.path}")
    tool = {t.name: t.fn for t in registry_mod.collect_tools(ctx.registry, ctx)}
    src = builds_mod.source(cfg)
    forever = [b for b in dm_mod.forever_builds(src.dm) if (b.path / "db2").is_dir()]
    step("doctor", lambda: doctor.run(ctx))
    step("data_resolve spell 6343", lambda: tool["data_resolve"]("spell", "6343"))
    step("data_resolve item 19019", lambda: tool["data_resolve"]("item", "19019"))
    step("data_query", lambda: tool["data_query"]("SELECT ID, Name_lang FROM SpellName WHERE ID = 6343"))
    step("data_history spell 6343", lambda: tool["data_history"](kind="spell", id=6343))
    step("data_schema Spell", lambda: tool["data_schema"](table="Spell"))
    step("data_schema conventions", lambda: tool["data_schema"](conventions="rule1"))
    step("extract_status", lambda: tool["extract_status"]())
    for x, y in zip(forever, forever[1:]):
        step(f"patch_diff {x.version} -> {y.version}",
             lambda x=x, y=y: tool["patch_diff"](from_build=x.version, to_build=y.version))
    for b in forever:
        if b.csv:
            step(f"hotfix_diff {b.version}", lambda b=b: tool["hotfix_diff"](build=b.version))
            for snap in b.snapshots:
                since = snap.removeprefix("db2_hotfixed.snapshot-")
                step(f"hotfix_diff {b.version} since {since}",
                     lambda b=b, since=since: tool["hotfix_diff"](build=b.version, since=since))
    step("kb_search", lambda: tool["kb_search"]("frames"))
    step("api_lookup UnitHealth", lambda: tool["api_lookup"]("UnitHealth"))
    step("secret_check UnitHealth", lambda: tool["secret_check"](["UnitHealth"]))
    args = types.SimpleNamespace(dry_run=True, hotfix_only=False, build=None, ship_api=False)
    step("scryer patchday --dry-run", lambda: patchday.main(args, ctx))

    loaded = sorted(f for m in list(sys.modules.values())
                    if (f := getattr(m, "__file__", None)) and _forbidden(f))
    for f in loaded:
        HITS.append(f"module loaded from {f}")
    print(f"\n{len(HITS)} access(es) to a forbidden folder")
    for h in HITS[:20]:
        print(f"  {h}")
    print("PASS" if not HITS else "FAIL")
    return 1 if HITS else 0


if __name__ == "__main__":
    sys.exit(main())
