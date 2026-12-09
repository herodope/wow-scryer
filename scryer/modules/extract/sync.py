"""scryer sync: bring the extracted game data up to date with the client, over the
extraction pipeline (scryer/datamine/).

    scryer sync --dry-run          walk the plan; changes nothing
    scryer sync                    a new client build
    scryer sync --hotfixes         hotfixes without a new build
    scryer sync --build B          resume for build B (skips detection)

Before running: let Battle.net finish patching, launch the client once (a new
build's CASC index, or today's hotfixes in DBCache.bin), then close WoW and
leave Battle.net idle. `--hotfixes` may also run while WoW is running: see
below.

Both modes first store the client's hotfix cache (capture.py) when it changed.

New build:
 1. fetch_builds.py: capture buildConfig/cdnConfig into builds.json FIRST
    (unrecoverable once Blizzard rotates the build off the version list)
 2. sync_refs.py; WTL up and serving the build; /dbc/updateDefs;
    /dbc/reloadHotfixes; the manual Extract DBCs step in WTL, verified with
    /dbc/info
 3. extract_db2, inventory, extract_gametables, build_db; the content-key
    diff against the newest retained build before it
 4. ui_dump and the API index rebuild (index + FrameXML together), then the
    lookup regression against the previous index
 5. managed addons (the addon module, when it is active)
 6. check_findings.py --build <version>
 7. warm the patch_diff and hotfix_diff caches; print what to commit

Hotfixes only: snapshot out/<b>/db2_hotfixed/ to
db2_hotfixed.snapshot-<YYYYMMDD> BEFORE re-extracting (unrecoverable), then
/dbc/reloadHotfixes (so a WTL left running sees the new DBCache.bin),
extract_db2 --restart and build_db, then hotfix_diff since=<date>.

Hotfixes only, WoW running (session.py): the client holds the hotfixes of the
running session in a locked DBCache.bin<pid>.tmp and writes DBCache.bin only
on exit. Before the snapshot, sync copies that file through a shadow copy and
checks it against the build's hotfixes.csv. Nothing new: the sync ends there,
having changed nothing. Something new: the copy goes into WTL's caches folder
for the reload and the extract, and is removed when the sync ends.

Scryer never starts WTL, never commits, never pushes. No reports are written:
ask Claude for patch_diff / hotfix_diff instead.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from scryer.core import datamine as dm_mod
from scryer.core import winpaths
from scryer.modules.data import builds as builds_mod
from scryer.modules.data.wtl import Wtl
from scryer.modules.extract import capture as cap
from scryer.modules.extract import diff as diff_mod
from scryer.modules.extract import pipeline
from scryer.modules.extract import session as session_mod

BANNER = "=" * 72
WTL_WAIT = 300          # seconds to wait for WTL to come up
SNAPSHOT_PREFIX = "db2_hotfixed.snapshot-"


class Stop(Exception):
    """The sync stops here; the message says why and what to do."""


def log(msg: str = "") -> None:
    print(msg, flush=True)


_counter = [0]


def step(title: str) -> None:
    _counter[0] += 1
    log("")
    log(BANNER)
    log(f"STEP {_counter[0]}  {title}")
    log(BANNER)


def confirm(prompt: str, dry: bool) -> None:
    if dry:
        log(f"  [dry-run] would prompt: {prompt}")
        return
    if not sys.stdin.isatty():
        raise Stop("this step needs you at the keyboard, but stdin is not a terminal. "
                   "Run scryer sync from an interactive PowerShell window.")
    input(f"\n  {prompt}\n  Press Enter when done... ")


def run(cfg, name: str, build: str | None, extra=(), dry: bool = False,
        hotfix: bool = False, **kw) -> None:
    try:
        rc = pipeline.run_step(cfg, name, build, list(extra), dry=dry, log=log, **kw)
    except pipeline.PipelineError as exc:
        raise Stop(str(exc)) from None
    if rc != 0:
        raise Stop(f"{name} exited {rc}. Fix the failure and resume with: "
                   f"scryer sync --build {build or '<version>'}"
                   + (" --hotfixes" if hotfix else ""))


# --- builds.json ------------------------------------------------------------


def load_builds(dm) -> dict:
    return dm.load_builds()


def live_versions(dm, builds: dict) -> list[str]:
    out = []
    for entry in builds.values():
        if dm.builds_entry_product(entry) != dm.PRODUCT_CODE:
            continue
        v, bid = entry.get("version", ""), entry.get("buildId")
        if isinstance(bid, int) and dm.is_forever_build(v, bid, warn=False):
            out.append(v)
    return sorted(set(out), key=dm_mod.version_key)


def previous_retained(dm, version: str) -> str | None:
    """The newest Forever build with db2/ older than `version`: a NOT RETAINED
    build in between is skipped, never picked."""
    older = [b.version for b in dm_mod.forever_builds(dm) if (b.path / "db2").is_dir()
             and dm_mod.version_key(b.version) < dm_mod.version_key(version)]
    return older[-1] if older else None


# --- steps ------------------------------------------------------------------


def step_hotfix_cache(cfg, dry: bool) -> None:
    step("Capture the client's hotfix cache (DBCache.bin)")
    from scryer.modules.extract import capture_report
    from scryer.modules.extract import capture as capture_mod
    try:
        if dry:
            s = capture_mod.status(cfg)
            log(f"  [dry-run] hotfix cache: {s['state']}; a real run stores what is not captured")
            return
        capture_report(cfg, "sync", log=log)
    except capture_mod.CaptureError as exc:
        log(f"  skipped: {exc}")


def step_capture(cfg, dm, dry: bool, hotfix: bool, client: str | None):
    step("fetch_builds.py: capture buildConfig/cdnConfig FIRST")
    log("  Unrecoverable if skipped: once Blizzard rotates a build off the version")
    log("  list, these hashes are the only way back to it.")
    before = load_builds(dm)
    known = live_versions(dm, before)
    extracted = [b.version for b in dm_mod.forever_builds(dm)]
    if client:
        log(f"  client: {client}; in builds.json: {'yes' if client in known else 'no'}; "
            f"extracted: {'yes' if client in extracted else 'no'}")
    if dry:
        run(cfg, "fetch_builds", None, ["--dry-run"], dry=False)
        guess = client if client and client not in extracted else None
        if hotfix:
            target = extracted[-1] if extracted else None
            log(f"  [dry-run] hotfixes only: target {target or 'none'}")
            return target
        if guess:
            log(f"  [dry-run] new-build detection skipped; the client suggests {guess}")
        else:
            log("  [dry-run] the client build is already extracted: unless fetch_builds.py finds a "
                "new build, a real run STOPS here. Hotfixes without a new build: --hotfixes.")
        return guess
    run(cfg, "fetch_builds", None)
    after = load_builds(dm)
    new = [v for v in live_versions(dm, after) if v not in known]
    if new:
        log(f"\n  NEW BUILD captured: {new[-1]}" + (f" (and {', '.join(new[:-1])})" if len(new) > 1 else ""))
        if hotfix:
            raise Stop(f"--hotfixes, but fetch_builds.py captured a new build {new[-1]}. "
                       "Run scryer sync without --hotfixes.")
        return new[-1]
    if hotfix:
        if not extracted:
            raise Stop("no extracted Forever build to re-extract hotfixes for")
        log(f"\n  no new build; hotfixes only for {extracted[-1]}")
        return extracted[-1]
    if client and client not in extracted:
        log(f"\n  no new build in the version service, but the client is {client}, which is not "
            "extracted")
        return client
    raise Stop("fetch_builds.py found no new build, and the client build is already extracted. "
               "For hotfixes without a new build: scryer sync --hotfixes. If you expected a "
               "new build, check that Battle.net finished patching and the client was launched once.")


def _csv_sizes(d: Path) -> dict[str, int]:
    return {p.name: p.stat().st_size for p in d.glob("*.csv")}


def step_snapshot(b: dm_mod.BuildDir, dry: bool, resume: bool) -> str:
    """Copy db2_hotfixed/ to db2_hotfixed.snapshot-<date>.

    The copy goes to a staging folder (.<name>.partial, which no snapshot
    lookup matches) and is renamed only after every CSV arrived at its full
    size, so a snapshot folder always holds a complete baseline and resuming
    can trust one. A staging folder left by an interrupted copy is discarded:
    db2_hotfixed/ is not re-extracted until the snapshot exists.
    """
    step("Snapshot db2_hotfixed/ BEFORE re-extracting (hotfixes only)")
    stamp = datetime.now().strftime("%Y%m%d")
    src, dst = b.path / "db2_hotfixed", b.path / f"{SNAPSHOT_PREFIX}{stamp}"
    part = b.path / f".{dst.name}.partial"
    if dst.exists() and resume:
        log(f"  resuming: today's snapshot {dst.name} exists; using it as the baseline")
        return stamp
    if dst.exists():
        raise Stop(f"{dst} already exists. A second hotfix wave on one day: move or rename that "
                   "snapshot first; Scryer never overwrites one.")
    if not src.is_dir():
        raise Stop(f"{src} not found: nothing to snapshot")
    if dry:
        log(f"  [dry-run] would copy {src} -> {dst} (timestamps kept: the folder time is the "
            "wave cutoff)")
        return stamp
    if part.exists():
        log(f"  discarding {part.name}, an incomplete copy from an interrupted run")
        shutil.rmtree(part)
    want = _csv_sizes(src)
    try:
        shutil.copytree(src, part)     # copy2 + copystat: keeps file and folder times
        got = _csv_sizes(part)
    except OSError as exc:
        shutil.rmtree(part, ignore_errors=True)
        raise Stop(f"copying {src} failed ({exc}). db2_hotfixed/ is unchanged: free disk space "
                   "or close what holds the files, then run the sync again.") from None
    if got != want:
        shutil.rmtree(part, ignore_errors=True)
        short = sorted(n for n in want if got.get(n) != want[n])
        raise Stop(f"the snapshot copy is incomplete ({len(short)} of {len(want)} CSVs missing or short, "
                   f"first {short[:3]}). db2_hotfixed/ is unchanged: check the disk and run the sync again.")
    part.rename(dst)
    log(f"  snapshot: {dst} ({len(got)} CSVs)")
    return stamp


def step_session(cfg, b: dm_mod.BuildDir, version: str, dry: bool) -> str:
    """Copy and check a running client's session cache (hotfixes only).

    Returns "closed" (no running client: the normal hotfix sync), "new" (the
    copy is in WTL's caches folder), "nothing_new" (the sync can stop), or
    "unreadable" (WoW runs but no copy could be taken: the sync goes on with
    DBCache.bin as the client last wrote it)."""
    step("Running client: copy and check the session hotfix cache")
    if dry:
        if session_mod.wtl_copy_path(cfg).is_file():
            log(f"  [dry-run] would remove a session copy an earlier sync left in WTL's caches folder "
                f"({session_mod.COPY_NAME})")
    elif session_mod.clear_wtl(cfg, log):
        log(f"  removed a session copy an earlier sync left in WTL's caches folder ({session_mod.COPY_NAME})")
    if not session_mod.running_sessions(cfg):
        log("  WoW is not running: DBCache.bin holds the hotfixes of the last session")
        return "closed"
    if dry:
        st = session_mod.status(cfg)
        if st["elevated"] or not st["task"]:
            why = ("this sync is elevated, and an elevated sync does not copy the session: run it from a "
                   "normal terminal" if st["elevated"] else
                   "run `scryer hotfix session-copy install` from an elevated terminal once")
            log(f"  [dry-run] WoW is running ({st['running_session']}) and its session cache cannot be "
                f"copied: {why}. A real run goes on with DBCache.bin as the client last wrote it.")
            return "unreadable"
        log(f"  [dry-run] WoW is running ({st['running_session']}); would copy it with the task "
            f"{session_mod.TASK}, check it against {b.path / 'hotfixes.csv'} and stop when nothing is new")
        return "new"
    try:
        copy = session_mod.copy_session(cfg)
    except session_mod.SessionError as exc:
        log(f"  {exc}")
        log("  Going on with DBCache.bin as the client last wrote it: this session's hotfixes are not in it.")
        return "unreadable"
    if copy is None:
        log("  WoW exited meanwhile: DBCache.bin holds the session's hotfixes")
        return "closed"
    build = cap.header(copy.data)[1]
    log(f"  copied {copy.source.name} ({len(copy.data):,} bytes, written "
        f"{datetime.fromtimestamp(copy.written).astimezone().replace(microsecond=0).isoformat()}, {copy.how})"
        + (f"; left out {copy.trimmed} bytes of an entry still being written" if copy.trimmed else ""))
    if str(build) != version.rsplit(".", 1)[-1]:
        log(f"  the running client is build {build}, not {version}: run scryer sync for the new build")
        return "unreadable"
    known = session_mod.listed(b.path / "hotfixes.csv")
    if known is None:
        log(f"  no {b.path / 'hotfixes.csv'} to check against: extracting")
        res = None
    else:
        res = session_mod.check(copy.data, known, cap.table_names(cfg))
        log("  check: " + session_mod.check_line(res))
    if res is not None and not res["new"]:
        return "nothing_new"
    p = session_mod.give_wtl(cfg, copy.data)
    log(f"  for WTL: {p} (removed when this sync ends)")
    return "new"


def wait_for_wtl(cfg, version: str, dry: bool) -> None:
    log("  Scryer never starts WTL. " + pipeline.start_hint(cfg))
    if dry:
        loaded, why = pipeline.wtl_state(cfg)
        log(f"  [dry-run] WTL is {('serving ' + loaded) if loaded else why}; would wait up to "
            f"{WTL_WAIT} s for it to serve {version}")
        return
    deadline, prompted = time.monotonic() + WTL_WAIT, False
    while True:
        loaded, why = pipeline.wtl_state(cfg)
        if loaded:
            if loaded != version:
                raise Stop(f"WTL is serving {loaded}, not {version}. Extracting now would store "
                           f"{loaded}'s data under {version}'s name. Restart WTL once the client "
                           "has updated, or switch build on its builds page, then resume with "
                           f"scryer sync --build {version}.")
            log(f"  WTL is up, serving {loaded}")
            return
        if not prompted:
            confirm("Start WTL now (command above), then continue.", dry)
            prompted = True
        if time.monotonic() > deadline:
            raise Stop(f"WTL never became reachable ({why}). Check the run-wtl.ps1 window for errors.")
        time.sleep(5)


def reload_hotfixes(cfg, version: str, dry: bool) -> None:
    """Make WTL re-read the client's DBCache.bin before an extract.

    WTL reads the hotfix caches when it starts and again only on
    GET /dbc/reloadHotfixes (HotfixManager.LoadCaches; source-read, no file
    watcher). A WTL left running across a client session would otherwise serve
    the overlay it loaded at startup, and the re-extract would report no wave.
    The route also clears WTL's DBC caches, so the export after it is a fresh
    read."""
    if dry:
        log("  [dry-run] would call GET /dbc/reloadHotfixes (re-read DBCache.bin)")
        return
    t0 = time.monotonic()
    st, body = Wtl(cfg.wtl_url).get("/dbc/reloadHotfixes", timeout=600)
    if st != 200:
        raise Stop(f"/dbc/reloadHotfixes returned {st or 'no answer'}: WTL would serve the hotfixes "
                   "it loaded at startup. Restart WTL, then resume with "
                   f"scryer sync --hotfixes --build {version}.")
    log(f"  reloadHotfixes: {body.decode('utf-8', 'replace').strip()[:200]} "
        f"({time.monotonic() - t0:.1f}s)")


def step_wtl(cfg, version: str, dry: bool) -> None:
    step("sync_refs.py; WTL serving the build; /dbc/updateDefs; Extract DBCs (manual)")
    run(cfg, "sync_refs", None, dry=dry)
    wait_for_wtl(cfg, version, dry)
    w = Wtl(cfg.wtl_url)
    if dry:
        log("  [dry-run] would call GET /dbc/updateDefs (reload definitions, clear the cache)")
    else:
        st, body = w.get("/dbc/updateDefs", timeout=600)
        if st != 200:
            raise Stop(f"/dbc/updateDefs returned {st}: WTL may still be loading; resume shortly "
                       f"with scryer sync --build {version}")
        log(f"  updateDefs: {body.decode('utf-8', 'replace').strip()[:200]}")
    reload_hotfixes(cfg, version, dry)
    log("")
    log("  Extract DBCs is yours (Scryer does not click it):")
    log(f"    1. Open {cfg.wtl_url}/builds/")
    log(f"    2. Find {version}")
    log("    3. Use the DBC extract action for that row and wait for the console to finish")
    confirm("Extract the DBCs in WTL now.", dry)
    if dry:
        log("  [dry-run] would verify with /dbc/info")
        return
    st, body = w.get("/dbc/info", {"build": version}, timeout=600)
    try:
        payload = json.loads(body) if st == 200 else {}
    except ValueError:
        payload = {}
    rows = len(payload.get("data") or [])
    if st != 200 or payload.get("error") or rows == 0:
        raise Stop(f"DBCs do not appear extracted for {version} (/dbc/info: HTTP {st}, "
                   f"{payload.get('error') or 'no rows'}). Without them extract_db2.py has no layout "
                   "hashes and patch_diff cannot see schema changes. Extract them and resume.")
    log(f"  verified: /dbc/info reports {rows:,} table(s)")


def step_extract(cfg, version: str, previous: str | None, dry: bool) -> None:
    step("extract_db2, inventory, extract_gametables, build_db, content-key diff")
    run(cfg, "extract_db2", version, dry=dry)
    run(cfg, "inventory", version, dry=dry)
    run(cfg, "extract_gametables", version, dry=dry)   # reads files.csv
    run(cfg, "build_db", version, dry=dry)
    if previous:
        run(cfg, "content-diff", None, dry=dry, frm=previous, to=version)
    else:
        log("  content-key diff skipped: no retained Forever build before this one")


def step_hotfix_extract(cfg, version: str, dry: bool, session: str = "closed") -> None:
    step("Re-extract the overlay: /dbc/reloadHotfixes, extract_db2 --restart, build_db")
    if session == "new":
        log("  With the running client's session copy, besides DBCache.bin.")
    elif session == "closed":
        log("  Launch the client once first so DBCache.bin holds today's hotfixes, then exit WoW.")
    wait_for_wtl(cfg, version, dry)
    reload_hotfixes(cfg, version, dry)
    run(cfg, "extract_db2", version, ["--restart"], dry=dry, hotfix=True)
    run(cfg, "build_db", version, dry=dry, hotfix=True)


def step_api(ctx, version: str, dry: bool, ship: bool) -> None:
    step("ui_dump + API index rebuild (index and FrameXML together) + regression")
    st = ctx.registry.modules.get("api")
    if st is None or st.state != "active":
        log("  skipped: the api module is not active")
        return
    from scryer.modules.api import apidiff, paths, rebuild, regress
    cfg = ctx.config
    old = paths.index_path(cfg)
    target = paths.API_DB if ship else paths.local_db(cfg.data_root)
    if not ship:
        shipped = paths.index_build(paths.API_DB)
        if shipped and paths.build_key(shipped) >= paths.build_key(version):
            log(f"  skipped: the shipped API index already covers {version} (built from {shipped})")
            return
        missing = []
        if not (paths.ketho(cfg.data_root) / "Annotations").is_dir():
            missing.append(f"a Ketho/vscode-wow-api clone in {paths.ketho(cfg.data_root)}")
        if importlib.util.find_spec("lupa") is None:
            missing.append("lupa (python -m pip install lupa)")
        if missing:
            log(f"  skipped: the shipped API index is {shipped or 'unstamped'}; git pull brings the "
                f"index for {version} once the maintainer ships it. A local rebuild needs "
                + " and ".join(missing) + " (docs/modules/api.md).")
            return
    if dry:
        log(f"  [dry-run] would dump {version}'s UI files through WTL (Gethe fallback) and rebuild "
            f"the index into {target}, then regress {old} against it")
        return
    with tempfile.TemporaryDirectory() as tmp:
        before = Path(tmp) / "before.db"
        if old.is_file():
            shutil.copyfile(old, before)
        try:
            out = rebuild.rebuild(cfg, version, source="auto", ship=ship, log=log)
        except rebuild.RebuildError as exc:
            log(f"  API index rebuild FAILED: {exc}")
            log(f"  Retry later with: scryer api build-index --build {version}")
            return
        log(f"  index stamps: {json.dumps(out['stamps'])}")
        for w in out.get("warnings") or []:
            log(f"  RE-CHECK: {w}")
        if not before.is_file():
            log("  regression skipped: there was no previous index")
            return
        expect = json.loads(json.dumps({k: v for k, v in apidiff.diff(before, Path(out["target"]), None).items()
                                        if not k.startswith("_")}))
        counts, shown = regress.regress(before, Path(out["target"]), expect=expect)
        log("  regress: " + " ".join(f"{k}={v}" for k, v in counts.items()))
        for s in shown[:10]:
            log(f"    CHANGED {s['case']}")
        if counts.get("changed"):
            log("  Lookup output changed beyond what the index diff explains: review before shipping.")


def step_addons(ctx, version: str, dry: bool) -> None:
    step("Managed addons: interface numbers, scan")
    st = ctx.registry.modules.get("addon")
    if st is None or st.state != "active":
        log("  skipped: the addon module is not active")
        return
    from scryer.core import registry as registry_mod
    mod = registry_mod.import_module_code(st.spec)
    hook = getattr(mod, "sync", None)
    if not callable(hook):
        log("  skipped: the addon module has no sync step")
        return
    hook(ctx, version, dry=dry, log=log)


def step_findings(cfg, version: str, dry: bool) -> None:
    step("check_findings.py: re-test the recorded findings")
    if cfg.findings is None:
        log("  skipped: no findings record configured (scryer.toml findings)")
        return
    run(cfg, "check_findings", version, dry=dry)
    if not dry:
        log("  RESOLVED or FALSIFIED findings need the findings record updated by hand.")


def step_warm(cfg, src, version: str, previous: str | None, since: str | None, dry: bool) -> None:
    step("Warm the diff caches (patch_diff, hotfix_diff)")
    if dry:
        log("  [dry-run] would compute " + (f"patch_diff {previous} -> {version} and " if previous else "")
            + f"hotfix_diff {version}" + (f" since {since}" if since else ""))
        return
    try:
        if previous:
            frm, to = diff_mod.pick_pair(src, previous, version)
            s = diff_mod.pair_summary(cfg, src, frm, to)
            t = s["tables"]
            log(f"  patch_diff {previous} -> {version}: {len(t)} table(s) changed, "
                f"{sum(1 for x in t if x['schema_changed'])} schema change(s), "
                f"{s['spells'].get('total', 0)} spell(s) touched")
        b = diff_mod._find_hot(src, version)
        h = diff_mod.hotfix_summary(cfg, src, b, since or "")
        log(f"  hotfix_diff {version}{' since ' + since if since else ''}: {len(h['tables'])} table(s), "
            f"{h['distinct_real_pushes']} real push ID(s)")
    except Exception as exc:  # noqa: BLE001 - warming is optional
        log(f"  cache warm-up failed ({exc}); the tools compute on first use")


def finish(src, version: str, new_build: bool, ship: bool, since: str | None) -> None:
    step("What to commit (Scryer commits nothing)")
    if new_build:
        log(f"  New build hashes are in {src.dm.BUILDS_JSON}: keep it with the rest of the data "
            "folder (it is the way back to a build once Blizzard rotates it off the version list).")
        log("  Maintainer: copy them into the shipped builds.json and commit it:")
        log("    scryer extract run fetch_builds -- --ship")
        log(f"    git -C \"{dm_mod.REPO}\" add builds.json")
        log(f"    git -C \"{dm_mod.REPO}\" commit -m \"Capture build {version} (us)\"")
    if ship:
        log("  Maintainer: the shipped api.db and references were rebuilt; review and commit them "
            "in the Scryer repo.")
    log("  Retention plan (removes nothing): scryer data prune")
    if since:
        log(f"  Ask Claude: hotfix_diff build={version} since={since}")
    else:
        log(f"  Ask Claude: patch_diff to={version}; hotfix_diff build={version}")


def main(args, ctx) -> int:
    cfg = ctx.config
    try:
        src = builds_mod.source(cfg)
    except builds_mod.BuildError as exc:
        print(f"scryer sync: {exc}", file=sys.stderr)
        return 2
    dm, dry = src.dm, args.dry_run
    _counter[0] = 0
    started = time.monotonic()
    log(BANNER)
    log("SCRYER SYNC" + ("  [DRY RUN]" if dry else "") + ("  [HOTFIXES ONLY]" if args.hotfixes else ""))
    log(f"  {datetime.now().astimezone().replace(microsecond=0).isoformat()}")
    log(f"  data: {dm.DATA_ROOT}   pipeline: {dm_mod.PIPELINE_DIR}   python: {cfg.python}")
    log(BANNER)
    log("Before this: Battle.net finished patching, the client launched once, WoW closed")
    log("(or, for --hotfixes, running), Battle.net idle.")
    flavor = cfg.client if cfg.client else winpaths.detect_client()
    cb = winpaths.client_build(flavor) if flavor else None
    try:
        step_hotfix_cache(cfg, dry)
        if args.build:
            version = args.build
            log(f"\n  --build {version}: skipping detection")
            new_build = not args.hotfixes
        else:
            version = step_capture(cfg, dm, dry, args.hotfixes, cb.version if cb else None)
            new_build = not args.hotfixes
        if version is None:
            log("\n  [dry-run] no target build; the remaining steps are shown for <version>")
            version = "<version>"
        previous = None
        if version != "<version>" and not args.hotfixes:
            previous = previous_retained(dm, version)
        gone = diff_mod.between_not_retained(src, previous, version) if previous else []
        log(f"\n  target: {version}" + ("" if args.hotfixes else
                                        f"; previous retained build: {previous or 'none'}")
            + (f"; NOT RETAINED in between: {', '.join(gone)}" if gone else ""))
        since = None
        if args.hotfixes:
            b = next((x for x in dm_mod.forever_builds(dm) if x.version == version), None)
            if b is None:
                raise Stop(f"{version} is not extracted: a hotfixes-only sync re-extracts an existing build")
            session = step_session(cfg, b, version, dry)
            if session == "nothing_new":
                log("")
                log(BANNER)
                log("SCRYER SYNC: nothing new in the running client's hotfixes; nothing was changed "
                    f"({time.monotonic() - started:.0f}s)")
                log(BANNER)
                return 0
            since = step_snapshot(b, dry, resume=bool(args.build))
            step_hotfix_extract(cfg, version, dry, session)
        else:
            step_wtl(cfg, version, dry)
            step_extract(cfg, version, previous, dry)
            step_api(ctx, version, dry, args.ship_api)
            step_addons(ctx, version, dry)
        step_findings(cfg, version, dry)
        if version != "<version>":
            step_warm(cfg, src, version, previous, since, dry)
        finish(src, version, new_build, args.ship_api, since)
    except Stop as exc:
        log("")
        log("!" * 72)
        log(f"STOPPING: {exc}")
        log("!" * 72)
        return 2
    except KeyboardInterrupt:
        log("\nInterrupted. Resume with scryer sync --build <version>.")
        return 130
    finally:
        if not dry and session_mod.clear_wtl(cfg, log):
            log(f"  removed the session copy from WTL's caches folder ({session_mod.COPY_NAME})")
    log("")
    log(BANNER)
    log(f"SCRYER SYNC {'PLAN SHOWN' if dry else 'COMPLETE'} in {time.monotonic() - started:.0f}s"
        + ("  [DRY RUN]" if dry else ""))
    log(BANNER)
    return 0
