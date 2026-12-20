"""doctor: health and version-mismatch report.

Each check returns a Check with status ok | warn | fail | skip. `skip` means
the thing was not checked (not configured, or its module is not built yet);
it is never a pass. Mismatches between builds and versions are `warn` and are
also listed under `mismatches`.
"""
from __future__ import annotations

import importlib.metadata
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

import scryer
from scryer.core import datamine as datamine_mod
from scryer.core import versions, winpaths
from scryer.core.context import Context

MIN_PYTHON = (3, 12)
WTL_TIMEOUT = 2.0
STATUSES = ("ok", "warn", "fail", "skip")


@dataclass
class Check:
    name: str
    status: str
    detail: str
    data: dict = field(default_factory=dict)


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    mismatches: list[str] = field(default_factory=list)

    def add(self, name, status, detail, **data) -> Check:
        c = Check(name, status, detail, data)
        self.checks.append(c)
        return c

    @property
    def worst(self) -> str:
        order = {"fail": 3, "warn": 2, "ok": 1, "skip": 0}
        return max((c.status for c in self.checks), key=order.get, default="ok")

    def as_dict(self) -> dict:
        counts = {s: sum(c.status == s for c in self.checks) for s in STATUSES}
        return {"summary": counts, "mismatches": self.mismatches,
                "checks": [asdict(c) for c in self.checks]}


_version_key = datamine_mod.version_key
extracted_builds = datamine_mod.extracted_builds


# --- checks -------------------------------------------------------------------


def is_elevated() -> bool | None:
    """True when this process runs with administrator rights (an elevated
    terminal or editor, or an administrator account with UAC off); None when
    Windows cannot say."""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return None


ELEVATED_DETAIL = (
    "running as administrator: Scryer writes and deletes files with administrator rights, "
    "also in folders other accounts may change (Battle.net gives every user full control of "
    "the WoW folder). On a PC shared with other accounts, a link planted there redirects "
    "those writes. Run Scryer, and the editor or terminal that starts it, without "
    "administrator rights (INSTALL.md).")


def check_elevation(r: Report) -> None:
    elevated = is_elevated()
    if elevated is None:
        r.add("elevation", "skip", "could not check whether Scryer runs as administrator")
    elif elevated:
        r.add("elevation", "warn", ELEVATED_DETAIL, elevated=True)
    else:
        r.add("elevation", "ok", "not running as administrator", elevated=False)


def check_python(r: Report, ctx: Context) -> None:
    v = sys.version_info
    ok = (v.major, v.minor) >= MIN_PYTHON
    r.add("python", "ok" if ok else "fail",
          f"{v.major}.{v.minor}.{v.micro} at {sys.executable}"
          + ("" if ok else f"; Scryer needs {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+"),
          executable=sys.executable)
    cfg = ctx.config
    if cfg and cfg.path and Path(cfg.python).resolve() != Path(sys.executable).resolve():
        r.add("python (pipeline)", "warn",
              f"Scryer runs on {sys.executable}; scryer.toml names {cfg.python} for the "
              "pipeline scripts. Both should be the same interpreter.")
    try:
        r.add("mcp package", "ok", importlib.metadata.version("mcp"))
    except importlib.metadata.PackageNotFoundError:
        r.add("mcp package", "fail", "not installed: python -m pip install mcp")


def check_config(r: Report, ctx: Context) -> None:
    if ctx.config_error:
        r.add("config", "fail", ctx.config_error)
        return
    cfg = ctx.config
    if cfg.path is None:
        r.add("config", "warn", f"running on defaults: {cfg.found_by}")
    else:
        r.add("config", "warn" if cfg.warnings else "ok",
              f"{cfg.path} (found by {cfg.found_by})"
              + ("; " + "; ".join(cfg.warnings) if cfg.warnings else ""),
              path=str(cfg.path))
    r.add("data_root", "ok" if cfg.data_root.is_dir() else "warn",
          str(cfg.data_root) + ("" if cfg.data_root.is_dir() else " does not exist"))


def check_client(r: Report, ctx: Context) -> winpaths.ClientBuild | None:
    cfg = ctx.config
    flavor = cfg.client if cfg and cfg.client else None
    how = "scryer.toml"
    if flavor is None:
        flavor, how = winpaths.detect_client(), "auto-detected"
    if flavor is None:
        r.add("client", "fail", "no WoW Forever client found; set client = '<install>\\_forever_' "
              "in scryer.toml")
        return None
    cb = winpaths.client_build(flavor)
    if cb is None:
        r.add("client", "fail", f"{flavor} ({how}): no Forever row in "
              f"{Path(flavor).parent / '.build.info'}")
        return None
    r.add("client", "ok", f"{cb.version} ({cb.product}, {cb.branch}) at {flavor} ({how})",
          version=cb.version, product=cb.product)
    return cb


def install_kind(repo: Path) -> str:
    """clone | plugin-cache | bundle | copy: where this copy of Scryer runs from."""
    parts = [p.lower() for p in Path(repo).resolve().parts]
    if any(parts[i:i + 3] == [".claude", "plugins", "cache"] for i in range(len(parts))):
        return "plugin-cache"
    if (Path(repo) / "manifest.json").is_file():
        return "bundle"
    return "clone" if (Path(repo) / ".git").exists() else "copy"


def check_install(r: Report, ctx: Context) -> None:
    repo = datamine_mod.REPO
    kind = install_kind(repo)
    if kind == "plugin-cache":
        r.add("scryer install", "warn",
              f"{repo} is a Claude Code plugin cache copy: it moves on every plugin update, which "
              "breaks the hooks addon projects point at, and the scryer CLI is not there. Clone "
              "the repository and add the marketplace from the clone (INSTALL.md).", kind=kind)
    elif kind == "bundle":
        r.add("scryer install", "ok",
              f"Claude Desktop extension {scryer.__version__} at {repo}. Set up addon projects "
              "and run scryer sync from a clone (INSTALL.md).", kind=kind)
    elif (commit := versions.git_commit(repo)) is not None:
        r.add("scryer install", "ok", f"clone {repo} at {commit['commit']}"
              + (" with uncommitted changes" if commit["dirty"] else ""), kind=kind, **commit)
    else:
        r.add("scryer install", "ok", f"{repo} (no git checkout)", kind=kind)


def check_pipeline(r: Report, ctx: Context, client: winpaths.ClientBuild | None):
    """The extraction pipeline (scryer/datamine/), its data and reference tools."""
    cfg = ctx.config
    if cfg is None:
        r.add("pipeline", "skip", "NOT MEASURED: no config")
        r.add("extracted builds", "skip", "NOT MEASURED: no config")
        return None
    try:
        dm = datamine_mod.load_config(cfg)
    except Exception as exc:  # noqa: BLE001
        r.add("pipeline", "fail", f"cannot load scryer/datamine/config.py: {exc}")
        r.add("extracted builds", "skip", "NOT MEASURED: pipeline config not loaded")
        return None
    missing = [n for n, pth in (("WTL", Path(dm.WTL_DIR) / "wwwroot"),
                                ("WoWDBDefs", Path(dm.DEFINITIONS_DIR)),
                                ("TACTKeys", Path(dm.TACTKEYS_FILE)),
                                ("listfile", Path(dm.LISTFILE_CSV))) if not pth.exists()]
    detail = f"out {dm.OUT_DIR}, vendor {dm.VENDOR_DIR}"
    status = "ok"
    if missing:
        status = "warn"
        detail += (f"; missing in vendor: {', '.join(missing)} (scryer extract run sync_refs; WTL: "
                   "docs/datamine/wtl-setup.md)")
    wtl_cfg = Path(dm.WTL_DIR) / "config.json"
    if wtl_cfg.is_file():
        import json
        try:
            defs = json.loads(wtl_cfg.read_text(encoding="utf-8-sig"))["config"]["definitionDir"]
        except (OSError, ValueError, KeyError, TypeError):
            defs = None
        if defs and Path(defs).resolve() != Path(dm.DEFINITIONS_DIR).resolve():
            status = "warn"
            msg = f"WTL's config.json definitionDir is {defs}, not {dm.DEFINITIONS_DIR}"
            r.mismatches.append(msg)
            detail += f"; {msg}"
    if dm.FINDINGS_DOC is not None and not Path(dm.FINDINGS_DOC).is_file():
        status = "warn"
        detail += f"; findings = {dm.FINDINGS_DOC} does not exist"
    r.add("pipeline", status, detail, out_dir=str(dm.OUT_DIR), vendor=str(dm.VENDOR_DIR),
          findings=str(dm.FINDINGS_DOC) if dm.FINDINGS_DOC else None)
    b = extracted_builds(dm)
    with_db = [e["version"] for e in b["forever"] if e["wow_db"]]
    newest = with_db[-1] if with_db else None
    detail = (f"{len(b['forever'])} Forever build(s), newest with wow.db: {newest or 'none'}; "
              f"{len(b['sod_reference'])} SoD reference, {len(b['other'])} other")
    status = "ok" if newest else "warn"
    if client and newest and _version_key(client.version) > _version_key(newest):
        status = "warn"
        msg = f"client {client.version} is newer than the newest extraction {newest}"
        r.mismatches.append(msg)
        detail += f". {msg}: run scryer sync"
    r.add("extracted builds", status, detail, newest=newest, **b)
    return newest


def check_wtl(r: Report, ctx: Context, client, newest) -> None:
    url = (ctx.config.wtl_url if ctx.config else "http://localhost:5080") + "/casc/buildname"
    try:
        with urllib.request.urlopen(url, timeout=WTL_TIMEOUT) as resp:
            build = resp.read().decode("utf-8", "replace").strip().strip('"')
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        r.add("WTL", "warn", f"not reachable at {url} ({reason}). Unavailable: extraction, "
              "enrichment, ui_dump. Reads of out/ and wow.db do not need it.")
        return
    status, notes = "ok", []
    if client and build != client.version:
        status = "warn"
        msg = f"WTL has {build} loaded; the client is {client.version}"
        r.mismatches.append(msg)
        notes.append(msg)
    r.add("WTL", status, f"reachable, build {build} loaded" + ("; " + "; ".join(notes) if notes else ""),
          build=build)


def check_api_index(r: Report, ctx: Context, client) -> None:
    api = ctx.registry.modules.get("api")
    if api is None or api.state != "active":
        r.add("API index", "skip", "NOT MEASURED: the api module is not active")
        return
    from scryer.modules.api import paths
    from scryer.modules.api.rebuild import read_stamps
    db = paths.index_path(ctx.config)
    if not db.is_file():
        r.add("API index", "fail", f"{db} not found: scryer api build-index")
        return
    where = "shipped" if db == paths.API_DB else "local rebuild"
    st = read_stamps(db)
    if not st:
        r.add("API index", "warn", f"{db} ({where}) has no build stamp; rebuild: scryer api build-index",
              path=str(db))
        return
    ib, fb = st.get("index_build"), st.get("framexml_build")
    status, notes = "ok", []
    if ib != fb:
        status = "warn"
        msg = f"API index built from {ib} but its FrameXML supplemental from {fb}"
        r.mismatches.append(msg)
        notes.append(msg)
    if client and ib != client.version:
        status = "warn"
        msg = f"API index is {ib}; the client is {client.version}"
        r.mismatches.append(msg)
        notes.append(msg + ": git pull (the maintainer ships each build's index), or scryer api "
                     "build-index")
    local = paths.local_db(ctx.config.data_root) if ctx.config is not None else None
    if local is not None and local.is_file() and db != local:
        notes.append(f"local rebuild {paths.index_build(local) or '(no stamp)'} in {local} not used: "
                     "the shipped index is as new")
    r.add("API index", status, f"{ib} ({where}), FrameXML {fb} from {st.get('ui_source_ref')}"
          + ("; " + "; ".join(notes) if notes else ""), path=str(db), **st)


def check_game_data(r: Report, ctx: Context) -> None:
    """The data module's inputs: default build, the rules skill, WoWDBDefs."""
    st = ctx.registry.modules.get("data")
    if st is None or st.state != "active":
        r.add("game data", "skip", "NOT MEASURED: the data module is not active")
        return
    from scryer.modules.data import builds
    try:
        src = builds.source(ctx.config)
        b = builds.pick(src)
    except builds.BuildError as exc:
        r.add("game data", "warn", str(exc))
        return
    gone = datamine_mod.not_retained(src.dm)
    r.add("game data", "ok", f"default build {b.version} ({b.path / 'wow.db'}); "
          f"{len(gone)} captured Forever build(s) NOT RETAINED", default=b.version, not_retained=gone)
    from scryer.modules.data.conventions import RULES_FILE as skill
    r.add("query rules", "ok" if skill.is_file() else "warn",
          str(skill) if skill.is_file() else f"{skill} not found: data_query returns no rules")
    defs = datamine_mod.wowdbdefs_dir(src.dm)
    if not (defs / "definitions").is_dir():
        r.add("WoWDBDefs", "warn", f"{defs} has no definitions/: with WTL down, relations and "
              "enum mappings are unavailable")
        return
    commit = versions.git_commit(defs)
    r.add("WoWDBDefs", "ok", f"{defs}" + (f" at {commit['commit']}" if commit else "")
          + " (metadata fallback when WTL is down)", path=str(defs))


def check_extract(r: Report, ctx: Context) -> None:
    """The extract module's inputs: the pipeline's diff scripts, loaded in-process."""
    st = ctx.registry.modules.get("extract")
    if st is None or st.state != "active":
        r.add("diff scripts", "skip", "NOT MEASURED: the extract module is not active")
        return
    if not ctx.config:
        r.add("diff scripts", "skip", "NOT MEASURED: no config")
        return
    try:
        ns = datamine_mod.load(ctx.config)
    except datamine_mod.ScriptsError as exc:
        r.add("diff scripts", "fail", f"{exc}: patch_diff and hotfix_diff are unavailable")
        return
    r.add("diff scripts", "ok", f"diff_builds, diff_hotfixes, spell_reach load from {ns.scripts}")


def check_hotfix_cache(r: Report, ctx: Context) -> None:
    """The client's hotfix cache: captured into data_root/hotfixes/ or not."""
    st = ctx.registry.modules.get("extract")
    if st is None or st.state != "active" or not ctx.config:
        r.add("hotfix cache", "skip", "NOT MEASURED: the extract module is not active")
        return
    from scryer.modules.extract import capture
    try:
        s = capture.status(ctx.config)
    except Exception as exc:  # noqa: BLE001 - doctor reports, never raises
        r.add("hotfix cache", "warn", f"NOT MEASURED: {exc}")
        return
    auto = "auto capture on" if s.get("auto_capture") else "auto capture off"
    remind = capture.reminder(s)
    if remind:
        r.add("hotfix cache", "warn", f"{remind} ({auto})", **s)
    elif s.get("state", "").startswith(("NOT MEASURED", "no hotfix cache")):
        r.add("hotfix cache", "skip", f"{s['state']} ({auto})", **s)
    else:
        last = s.get("last_capture") or {}
        r.add("hotfix cache", "ok", f"captured; last capture build {last.get('version')}, cache written "
              f"{last.get('written')} ({auto})", **s)


def check_addons(r: Report, ctx: Context) -> None:
    """The addon module's registry: project folders and junctions."""
    st = ctx.registry.modules.get("addon")
    if st is None or st.state != "active":
        r.add("addons", "skip", "NOT MEASURED: the addon module is not active")
        return
    if ctx.config is None:
        r.add("addons", "skip", "NOT MEASURED: no config")
        return
    from scryer.modules.addon import common
    try:
        reg = common.load_registry(ctx.config)
    except common.AddonError as exc:
        r.add("addons", "fail", str(exc))
        return
    problems = []
    for name, info in sorted(reg.items()):
        if not Path(info["path"]).is_dir():
            problems.append(f"{name}: project {info['path']} missing")
            continue
        lk = info.get("link")
        if lk and not (common.is_junction(lk) and common.same_path(common.junction_target(lk), info["path"])):
            problems.append(f"{name}: junction {lk} missing or not pointing at the project")
    root = ctx.config.projects_root
    detail = (f"{len(reg)} registered addon(s); projects_root "
              + (str(root) if root else "not set (projects_root = '...' in scryer.toml)"))
    if problems:
        detail += "; " + "; ".join(problems)
    r.add("addons", "warn" if problems or root is None else "ok", detail, count=len(reg))


def check_kb(r: Report, ctx: Context, client) -> None:
    """The kb module's kb.sqlite: readable, fact counts, facts older than the client."""
    st = ctx.registry.modules.get("kb")
    if st is None or st.state != "active":
        r.add("kb", "skip", "NOT MEASURED: the kb module is not active")
        return
    if ctx.config is None:
        r.add("kb", "skip", "NOT MEASURED: no config")
        return
    from scryer.modules.kb import store
    if not store.fts5_available():
        r.add("kb", "fail", "this Python's SQLite has no FTS5; kb_search needs it")
        return
    p = store.path(ctx.config.data_root)
    try:
        stats = store.stats(ctx.config.data_root)
    except store.KbError as exc:
        r.add("kb", "fail", str(exc))
        return
    if stats is None:
        r.add("kb", "ok", f"no facts yet; the first kb_record creates {p}", current=0)
        return
    detail = (f"{stats['current']} current fact(s), {stats['superseded_or_retired']} superseded "
              f"or retired, {len(stats['topics'])} topic(s); {p}")
    older = 0
    if client:
        older = sum(n for b, n in stats["builds"].items()
                    if _version_key(b) < _version_key(client.version))
        if older:
            detail += (f"; {older} current fact(s) verified on builds older than the client "
                       f"{client.version} (scryer kb search --build <build> to re-check them)")
    r.add("kb", "ok", detail, current=stats["current"], older=older)


def check_sim(r: Report, ctx: Context) -> None:
    """The sim module's build in data_root/sim: bisrun, its sha vs the pin, the item db."""
    st = ctx.registry.modules.get("sim")
    if st is None or st.state != "active":
        r.add("sim build", "skip", "NOT MEASURED: the sim module is not active")
        return
    if ctx.config is None:
        r.add("sim build", "skip", "NOT MEASURED: no config")
        return
    from scryer.modules.sim import build, paths
    try:
        status, detail, data = build.health(paths.SimPaths(Path(ctx.config.data_root)))
    except Exception as exc:  # noqa: BLE001 - doctor reports, never raises
        r.add("sim build", "warn", f"NOT MEASURED: {exc}")
        return
    if data.get("built") and data.get("sim_sha") and data["sim_sha"] != data["pin"]:
        r.mismatches.append(f"sim built from {data['sim_sha'][:10]}; Scryer pins "
                            f"{data['pin'][:10]}: scryer sim build")
    r.add("sim build", status, detail, **data)


def check_interface(r: Report, ctx: Context, client) -> None:
    derived = winpaths.interface_from_version(client.version) if client else None
    configured = ctx.config.interface if ctx.config else None
    if configured is None and derived is None:
        r.add("interface", "skip", "NOT MEASURED: no client build to derive it from")
        return
    if configured is None:
        r.add("interface", "ok", f"{derived}, derived from client {client.version}. "
              "Confirm in game: /dump select(4, GetBuildInfo())", derived=derived)
        return
    if derived is not None and derived != configured:
        msg = f"scryer.toml interface {configured} != {derived} derived from client {client.version}"
        r.mismatches.append(msg)
        r.add("interface", "warn", msg + ". Re-check in game: /dump select(4, GetBuildInfo())",
              configured=configured, derived=derived)
        return
    r.add("interface", "ok", f"{configured} (scryer.toml)", configured=configured, derived=derived)


def check_luacheck(r: Report, ctx: Context) -> None:
    lc = ctx.config.luacheck if ctx.config else None
    if lc is None:
        r.add("luacheck", "skip", "not configured (luacheck = '<path to luacheck.exe>')")
        return
    if not Path(lc).is_file():
        r.add("luacheck", "fail", f"{lc} does not exist")
        return
    try:
        out = subprocess.run([str(lc), "--version"], capture_output=True, text=True, timeout=15)
        first = (out.stdout or out.stderr).splitlines()[0] if (out.stdout or out.stderr) else ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        r.add("luacheck", "fail", f"{lc} does not run: {exc}")
        return
    r.add("luacheck", "ok" if out.returncode == 0 else "fail", f"{first.strip()} at {lc}")


def check_modules(r: Report, ctx: Context) -> None:
    reg = ctx.registry
    for w in reg.warnings:
        r.add("modules", "warn", w)
    for msg in versions.module_mismatches(reg):
        r.mismatches.append(f"module version: {msg}")
    for st in reg.all():
        status = {"active": "ok", "parked": "skip", "disabled": "skip"}.get(st.state, "warn")
        detail = st.state + (f": {st.reason}" if st.reason else "")
        if st.spec and st.state == "active" and st.spec.binaries:
            missing = [b for b in st.spec.binaries if not binary_path(ctx, b, st.name)]
            if missing:
                status, detail = "warn", detail + f"; missing binaries {missing}"
        r.add(f"module {st.name}", status, detail)


def binary_path(ctx: Context, name: str, module: str | None = None) -> Path | None:
    """A module binary: the scryer.toml key of that name, else the one the module
    built into data_root/<module>/bin/ (the sim's bisrun), else PATH."""
    import shutil
    cfg = ctx.config
    configured = getattr(cfg, name, None) if cfg else None
    if isinstance(configured, Path):
        return configured if configured.is_file() else None
    if cfg is not None and module:
        built = Path(cfg.data_root) / module / "bin" / f"{name}.exe"
        if built.is_file():
            return built
    found = shutil.which(name)
    return Path(found) if found else None


def run(ctx: Context) -> Report:
    r = Report()
    r.add("scryer", "ok", versions.scryer_version(), version=versions.scryer_version())
    check_install(r, ctx)
    check_elevation(r)
    check_python(r, ctx)
    check_config(r, ctx)
    client = check_client(r, ctx)
    newest = check_pipeline(r, ctx, client)
    check_wtl(r, ctx, client, newest)
    check_api_index(r, ctx, client)
    check_game_data(r, ctx)
    check_extract(r, ctx)
    check_hotfix_cache(r, ctx)
    check_interface(r, ctx, client)
    check_luacheck(r, ctx)
    check_addons(r, ctx)
    check_kb(r, ctx, client)
    check_sim(r, ctx)
    check_modules(r, ctx)
    return r


def render(report: Report) -> str:
    """Plain-text report for the CLI (ASCII only)."""
    mark = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL", "skip": "skip"}
    width = max((len(c.name) for c in report.checks), default=10)
    lines = [f"[{mark[c.status]}] {c.name:<{width}}  {c.detail}" for c in report.checks]
    if report.mismatches:
        lines += ["", "Mismatches:"] + [f"  - {m}" for m in report.mismatches]
    s = report.as_dict()["summary"]
    lines += ["", f"{s['ok']} ok, {s['warn']} warn, {s['fail']} fail, {s['skip']} skipped"]
    return "\n".join(lines)
