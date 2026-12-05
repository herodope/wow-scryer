"""Check patch_diff and hotfix_diff against a reference datamine checkout's reports.

    python -m tests.eval.check_extract --reference <wow-datamine checkout>
        [--pairs A:B,C:D] [--builds B,...] [--skip-patch] [--skip-hotfix]

Scryer's side reads scryer.toml's data_root/out/ with the pipeline in
scryer/datamine/. The reference is a wow-datamine checkout with its own
scripts/ and out/ (the extraction the data_root copy was made from), run in a
child process (the two pipelines share bare module names) with its reports
folder pointed at a temporary directory.

For each pair of consecutive retained Forever builds, runs the reference
diff_builds.py (--no-contamination), parses the markdown it writes, and
compares it with patch_diff: changed tables and their added / removed /
changed / row counts, the top-line totals, schema changes, spells by
reachability, files, encryption, file contents and GameTables.

For each Forever build with db2_hotfixed/, runs the reference diff_hotfixes.py
(--no-attribution --no-contamination) the same way and compares its summary
with hotfix_diff. For each hotfix snapshot, runs the reference
render_patchnotes.py --since (--no-icons, --out a temporary file, enrich's disk
cache off) and compares the tables that moved and their counts. With WTL up, the wave's push IDs are
compared with a window computed here from WTL's live list: firstDetected read
as local time (WTL writes DateTime.Now), after the snapshot folder's time, no
later than the overlay's extraction. render_patchnotes' own push count is
printed for information only: it reads firstDetected as UTC and has no upper
bound.

Before and after, every file under the reference's out/ and reports/ and
under data_root/out/ is stat'ed: the check fails if anything there changed.
Exit 1 on any mismatch.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from scryer.core import config as config_mod
from scryer.core import datamine as dm_mod
from scryer.modules import extract as ex
from scryer.modules.data import builds as builds_mod
from scryer.modules.extract import diff as diff_mod

NUM = r"[\d,]+"

# Runs one reference script's main() with its reports folder redirected.
REFERENCE = r"""
import contextlib, io, sys
from pathlib import Path
scripts, tmp, which = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, scripts)
import config
config.REPORTS_DIR = tmp
mod = __import__(which)
if which == "render_patchnotes":
    real = mod.enrich.get
    # enrich keeps a tooltip cache in out/<build>/.enrich-cache/: keep the run from writing it.
    mod.enrich.get = lambda build=None, **kw: real(build, **{**kw, "use_cache": False})
with contextlib.redirect_stderr(io.StringIO()):
    rc = mod.main(sys.argv[4:])
sys.exit(rc or 0)
"""


class Reference:
    """The reference checkout's scripts, each run in a child process."""

    def __init__(self, checkout: Path, python: Path):
        self.root = Path(checkout)
        self.scripts = self.root / "scripts"
        self.python = python
        if not (self.scripts / "diff_builds.py").is_file():
            raise SystemExit(f"{self.root} is not a wow-datamine checkout (no scripts/diff_builds.py)")

    def run(self, which: str, args: list[str], tmp: Path) -> int:
        return subprocess.run([str(self.python), "-c", REFERENCE, str(self.scripts), str(tmp), which, *args],
                              cwd=str(self.root), stdout=subprocess.DEVNULL).returncode


def n(s: str) -> int:
    return int(s.replace(",", ""))


def sections(md: str) -> dict[str, list[str]]:
    out, cur = {}, "_top"
    for line in md.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
            out.setdefault(cur, [])
            continue
        out.setdefault(cur, []).append(line)
    return out


def kv_rows(lines) -> dict[str, str]:
    d = {}
    for line in lines:
        m = re.match(r"^\| (.+?) \| (.+?) \|$", line.strip())
        if m:
            d[m.group(1).strip("* ")] = m.group(2).strip("* ")
    return d


def parse_build_report(md: str) -> dict:
    s = sections(md)
    top = kv_rows(s.get("_top", []))
    tables = {}
    for line in s.get("Summary", []):
        m = re.match(rf"^\| `([^`]+)`[^|]*\| ({NUM}) \| ({NUM}) \| ({NUM}) \| ({NUM}) → ({NUM}) \|$", line)
        if m:
            tables[m.group(1)] = tuple(n(x) for x in m.groups()[1:])
    schema = {}
    for line in s.get("Schema changes", []):
        m = re.match(r"^\| `([^`]+)` \| (.*?) \| (.*?) \| (.*?) \| (.*?) \|$", line)
        if m:
            schema[m.group(1)] = (m.group(2), m.group(3), m.group(4))
    files = kv_rows(s.get("Files", []))
    enc = {}
    for line in s.get("Encryption", []):
        m = re.match(rf"^\| `([^`]+)` \| ({NUM}) \| ({NUM}) \|", line)
        if m:
            enc[m.group(1)] = [n(m.group(2)), n(m.group(3))]
    contents = kv_rows(s.get("File contents", []))
    contents_measured = not any("NOT MEASURED" in x for x in s.get("File contents", []))
    gt_lines = s.get("GameTables", [])
    gt = None
    for line in gt_lines:
        m = re.match(r"^(\d+) -> (\d+) table\(s\)\.", line)
        if m:
            gt = {"old": int(m.group(1)), "new": int(m.group(2)), "changed": []}
        m = re.match(r"^\| `([^`]+)` \|", line)
        if m and gt is not None:
            gt["changed"].append(m.group(1))
    return {"top": top, "tables": tables, "schema": schema, "files": files, "enc": enc,
            "contents": contents if contents_measured else None, "gametables": gt}


def parse_hotfix_report(md: str) -> dict:
    out = {}
    for line in sections(md).get("Summary", []):
        m = re.match(rf"^\| `([^`]+)`[^|]*\| ({NUM}) \| ({NUM}) \| ({NUM}) \| ({NUM}) → ({NUM}) \|", line)
        if m:
            out[m.group(1)] = tuple(n(x) for x in m.groups()[1:])
    return out


def parse_wave_html(html: str) -> dict:
    tables = {}
    for m in re.finditer(rf"<details><summary>(.+?) — <span class='add'>\+({NUM})</span> "
                         rf"<span class='del'>−({NUM})</span> ~({NUM}) "
                         rf"<span class='dim'>\(({NUM}) → ({NUM}) rows\)</span>", html):
        tables[m.group(1)] = tuple(n(x) for x in m.groups()[1:])
    pushes = None
    if "No push attribution." not in html and 'id="pushes"' in html:
        part = html.split('id="pushes"', 1)[1]
        pushes = {int(p): int(c) for p, c in re.findall(r"<tr><td class='mono'>(\d+)</td><td>(\d+)</td>", part)}
    return {"tables": tables, "pushes": pushes}


def tree_state(*roots: Path) -> dict:
    st = {}
    for root in roots:
        if not root.exists():
            continue
        for dp, _dn, fn in os.walk(root):
            for f in fn:
                p = Path(dp) / f
                try:
                    s = p.stat()
                    st[str(p)] = (s.st_size, s.st_mtime_ns)
                except OSError:
                    pass
    return st


class Result:
    def __init__(self):
        self.bad = 0

    def check(self, label: str, ours, theirs) -> None:
        if ours == theirs:
            print(f"  ok    {label}")
        else:
            self.bad += 1
            print(f"  DIFF  {label}\n        scryer:    {ours}\n        reference: {theirs}")


def check_pair(res: Result, cfg, ref_run: Reference, a: str, b: str, tmp: Path) -> None:
    print(f"\npatch_diff {a} -> {b}")
    rc = ref_run.run("diff_builds", [a, b, "--no-contamination"], tmp)
    md = (tmp / f"{a}_to_{b}.md").read_text(encoding="utf-8")
    ref = parse_build_report(md)
    full = ex.patch_diff_tool(cfg, a, b, section="tables", full=True, refresh=True)["data"]
    summ = ex.patch_diff_tool(cfg, a, b, full=True)["data"]
    col = {c: i for i, c in enumerate(full["changed_tables_columns"])}
    ours = {t[col["table"]]: tuple(t[col[c]] for c in ("added", "removed", "changed", "rows_old", "rows_new"))
            for t in full["changed_tables"]}
    res.check(f"diff_builds exit code {rc}", rc, 0)
    res.check(f"changed tables ({len(ours)})", sorted(ours), sorted(ref["tables"]))
    res.check("per-table added/removed/changed/rows", {k: v for k, v in ours.items() if k in ref["tables"]},
              {k: v for k, v in ref["tables"].items() if k in ours})
    tot, top = summ["totals"], ref["top"]
    res.check("totals", [tot["tables_changed"], tot["tables_unchanged"], tot["rows_added"], tot["rows_removed"],
                         tot["rows_changed"], tot["new_tables"], tot["removed_tables"]],
              [n(top[k]) for k in ("Tables changed", "Tables unchanged", "Rows added", "Rows removed",
                                   "Rows changed", "New tables", "Removed tables")])
    schema = ex.patch_diff_tool(cfg, a, b, section="schema", full=True)["data"]["schema_changes"]
    res.check(f"schema-changed tables ({len(schema)})", sorted(x["table"] for x in schema), sorted(ref["schema"]))
    res.check("schema reasons", {x["table"]: "; ".join(x["reasons"]) for x in schema},
              {k: v[0] for k, v in ref["schema"].items()})
    sp = summ["spells"]
    no_db = [v for v in (a, b) if not (Path(dm_mod.load_config(cfg).OUT_DIR) / v / "wow.db").is_file()]
    if no_db:
        # Reachability reads both builds' wow.db; retention drops it for older builds.
        print(f"  skip  spells by reachability: no wow.db in data_root for {', '.join(no_db)} "
              f"(retention plan); scryer: {sp.get('status')}"
              + (f", removed spells {sp['removed_spells_unmeasured']}" if sp.get("removed_spells_unmeasured") else ""))
    elif sp.get("status") == "measured":
        res.check("spells by reachability", [sp["total"], sp["player"], sp["sod"], sp["unreachable"]],
                  [n(top.get(k, "-1")) for k in ("Spells changed", "… player-facing", "… Season of Discovery",
                                                 "… unreachable / server-side")])
    else:
        res.check("spells NOT MEASURED on both sides", "not measured", top.get("Spells by reachability"))
    fc = summ["files"]
    if fc.get("status") == "measured":
        res.check("files", [fc["old_total"], fc["new_total"], fc["added"], fc["removed"], fc["retyped"], fc["renamed"]],
                  [n(ref["files"].get(k, "-1")) for k in ("Files before", "Files after", "Added", "Removed",
                                                          "Retyped", "Renamed")])
        res.check("encryption", {k: v for k, v in fc["encryption"].items() if v != [0, 0]}, ref["enc"])
    cc = summ["contents"]
    if cc.get("status") == "cached" and ref["contents"] is not None:
        res.check("file contents", [cc["modified"], cc["added"], cc["removed"]],
                  [n(ref["contents"][k]) for k in ("Modified", "Added", "Removed")])
    else:
        res.check("file contents measured on both sides or neither", cc.get("status") == "cached",
                  ref["contents"] is not None)
    gt = summ["gametables"]
    if ref["gametables"] is not None and "old_count" in gt:
        res.check("gametables", [gt["old_count"], gt["new_count"], sorted(c["name"] for c in gt["changed"])],
                  [ref["gametables"]["old"], ref["gametables"]["new"], sorted(ref["gametables"]["changed"])])


def check_overlay(res: Result, cfg, ref_run: Reference, b: str, tmp: Path) -> None:
    print(f"\nhotfix_diff {b} (overlay vs shipped)")
    rc = ref_run.run("diff_hotfixes", ["--build", b, "--no-attribution", "--no-contamination"], tmp)
    ref = parse_hotfix_report((tmp / f"hotfix_{b}.md").read_text(encoding="utf-8"))
    out = ex.hotfix_diff_tool(cfg, b, full=True, refresh=True)
    ours = {r[0]: (r[1], r[2], r[3], *(int(x) for x in r[4].split(" -> "))) for r in out["data"]["tables"]}
    res.check(f"diff_hotfixes exit code {rc}", rc, 0)
    res.check(f"tables ({len(ours)})", sorted(ours), sorted(ref))
    res.check("per-table added/removed/changed/rows", ours, ref)


def expected_wave_pushes(cfg, bdir: Path, since: str) -> dict | None:
    """{push: records} from WTL's live list, computed here: firstDetected read
    as local time (WTL writes DateTime.Now), after the snapshot folder's time
    and no later than the overlay's extraction. None when WTL is down."""
    from datetime import datetime, timezone

    from scryer.modules.data.wtl import Wtl
    st, body = Wtl(cfg.wtl_url).get("/dbc/hotfixes/list", {"draw": 1, "start": 0, "length": 1_000_000},
                                    timeout=600)
    if st != 200:
        return None
    import json
    rows = json.loads(body).get("data", [])
    snap = bdir / f"db2_hotfixed.snapshot-{since}"
    lo = datetime.fromtimestamp(snap.stat().st_mtime, timezone.utc)
    hi = datetime.fromtimestamp((bdir / "db2_hotfixed").stat().st_mtime, timezone.utc)
    out = {}
    for r in rows:
        seen = datetime.fromisoformat(r[5]).astimezone(timezone.utc)
        push, rid = int(r[0]), int(r[2])
        if lo < seen <= hi and push != (1 << 24) + rid:
            out[push] = out.get(push, 0) + 1
    return out


def check_wave(res: Result, cfg, ref_run: Reference, b: str, since: str, tmp: Path, wtl_up: bool,
               bdir: Path) -> None:
    print(f"\nhotfix_diff {b} since {since} (wave)")
    html_path = tmp / f"wave_{b}_{since}.html"
    rc = ref_run.run("render_patchnotes", ["--build", b, "--since", since, "--no-icons", "--out", str(html_path)],
                     tmp)
    ref = parse_wave_html(html_path.read_text(encoding="utf-8"))
    out = ex.hotfix_diff_tool(cfg, b, since=since, full=True, refresh=True)["data"]
    ours = {r[0]: (r[1], r[2], r[3], *(int(x) for x in r[4].split(" -> "))) for r in out["tables"]}
    res.check(f"render_patchnotes exit code {rc}", rc or 0, 0)
    res.check(f"tables moved ({len(ours)})", sorted(ours), sorted(ref["tables"]))
    res.check("per-table added/removed/changed/rows", ours, ref["tables"])
    w = out.get("wave")
    ours_p = {p["push"]: p["records"] for p in w["pushes"]} if isinstance(w, dict) else None
    want = expected_wave_pushes(cfg, bdir, since) if wtl_up else None
    if want is None:
        print(f"  NOT MEASURED  push IDs: WTL down, no live list to compute the window from; "
              f"scryer read {out['attribution_source']}")
    else:
        res.check(f"wave push IDs and record counts vs the live list, snapshot -> re-extract window "
                  f"({len(want)} pushes)", ours_p, want)
    if ref["pushes"] is not None:
        # render_patchnotes reads firstDetected as UTC and has no upper bound: run after later
        # hotfixes it counts them too. Shown, not compared.
        print(f"  info  render_patchnotes --since attributes {len(ref['pushes'])} real push(es) "
              f"({sum(ref['pushes'].values())} records); scryer {len(ours_p or {})}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pairs", help="A:B,C:D (default: every consecutive retained pair)")
    ap.add_argument("--builds", help="builds for the hotfix checks (default: every Forever build)")
    ap.add_argument("--skip-patch", action="store_true")
    ap.add_argument("--skip-hotfix", action="store_true")
    ap.add_argument("--reference", required=True, type=Path,
                    help="wow-datamine checkout whose scripts and out/ are the reference")
    a = ap.parse_args(argv)
    cfg = config_mod.load()
    src = builds_mod.source(cfg)
    ref_run = Reference(a.reference, cfg.python)
    forever = [b for b in dm_mod.forever_builds(src.dm) if (b.path / "db2").is_dir()]
    if a.pairs:
        pairs = [tuple(p.split(":")) for p in a.pairs.split(",")]
    else:
        pairs = [(x.version, y.version) for x, y in zip(forever, forever[1:])]
    hot = [b for b in forever if b.csv]
    if a.builds:
        want = set(a.builds.split(","))
        hot = [b for b in hot if b.version in want]
    watch = [Path(src.dm.OUT_DIR), ref_run.root / "out", ref_run.root / "reports"]
    before = tree_state(*watch)
    wtl_up = ex._wtl_up(cfg)
    print(f"scryer {src.dm.OUT_DIR} vs reference {ref_run.root}; WTL {'up' if wtl_up else 'down'}")
    res = Result()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        if not a.skip_patch:
            for x, y in pairs:
                check_pair(res, cfg, ref_run, x, y, tmp)
        if not a.skip_hotfix:
            for b in hot:
                check_overlay(res, cfg, ref_run, b.version, tmp)
                for snap in b.snapshots:
                    check_wave(res, cfg, ref_run, b.version, snap.removeprefix("db2_hotfixed.snapshot-"), tmp,
                               wtl_up, b.path)
    after = tree_state(*watch)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    res.check("nothing written under either out/ or the reference's reports/", changed[:10], [])
    print(f"\n{'FAIL' if res.bad else 'PASS'}: {res.bad} mismatch(es)")
    return 1 if res.bad else 0


if __name__ == "__main__":
    from tests import restore_user_env
    restore_user_env()
    sys.exit(main())
