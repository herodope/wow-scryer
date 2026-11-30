"""addon module: the user's own addon projects in Claude Code.

MCP tools: addon_new, addon_install, addon_lint.
CLI: scryer addon new|install|remove|update|relink|lint|list|luacheckrc (scryer addon -h).
`scryer sync` calls sync(ctx, version, dry=, log=): interface numbers, a
re-install and a scan of every registered addon.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from scryer.core.envelope import cap_rows, envelope
from scryer.modules.addon import common, install, lint, luacheckrc, project

SOURCE = "Scryer addon module"


def _cfg(ctx):
    return getattr(ctx, "config", None) if ctx is not None else None


def _active(ctx) -> set[str]:
    reg = getattr(ctx, "registry", None)
    return {s.name for s in reg.active()} if reg else set(install.READ_ONLY_TOOLS)


def _need_cfg(ctx):
    cfg = _cfg(ctx)
    if cfg is None:
        raise common.AddonError(getattr(ctx, "config_error", None) or "no scryer.toml loaded")
    return cfg


def _resolve(cfg, path_or_name: str) -> Path:
    reg = common.load_registry(cfg)
    if path_or_name in reg:
        return Path(reg[path_or_name]["path"])
    return Path(path_or_name)


def lint_envelope(ctx, path: str, house_rules: bool = True, full: bool = False) -> dict:
    cfg = _need_cfg(ctx)
    addon_dir = _resolve(cfg, path)
    if not addon_dir.is_dir():
        raise common.AddonError(f"{addon_dir} is not a folder or a registered addon")
    res = lint.lint(cfg, addon_dir, house_rules=house_rules)
    notes = []
    if res.scan_result is not None:
        from scryer.modules.api import check_ids, scan
        notes.append(check_ids(ctx, res.scan_result))
        if res.scan_result.counts["LIB"]:
            notes.append(scan.LIB_NOTE)
    rows, cut = cap_rows(res.scan_result.as_rows() if res.scan_result else [], full=full)
    lc_lines, lc_cut = cap_rows(res.luacheck.lines, limit=40, full=full)
    nxt = None
    if res.blocking:
        nxt = ("Fix every luacheck warning and every MISSING/MOVED/EVENT/STYLE finding before "
               "committing (api_lookup each MOVED name); then review SECRET and ID findings.")
    else:
        skipped = [n for n, part in (("luacheck", res.luacheck), ("scan_addon", res.scan))
                   if part.status == "not run"]
        if skipped:
            nxt = f"{' and '.join(skipped)} did not run: say so; the lint is incomplete."
    return envelope({"path": res.path, "luacheck": {"status": res.luacheck.status, "detail": res.luacheck.detail,
                                                     "lines": lc_lines},
                     "scan": {"status": res.scan.status, "detail": res.scan.detail,
                              "counts": res.scan_result.counts if res.scan_result else None,
                              "findings": rows}},
                    source="luacheck + scan_addon (api.db)", verified="measured",
                    truncated=cut or lc_cut, notes=notes, next_step=nxt)


def register(host):
    ctx = host.context

    @host.tool("addon_lint", title="Lint an addon", description=(
        "luacheck plus scan_addon on one of the user's addon projects (a folder path or a "
        "registered addon name), the same checks the edit hook and the git pre-commit hook run. "
        "Blocking: any luacheck warning and MISSING/MOVED/EVENT/STYLE findings; SECRET, ID "
        "and NIL are leads. house_rules=false for an addon that is not the user's own. Runs "
        "nothing from the folder: luacheck uses a .luacheckrc Scryer generates for the run."))
    def addon_lint(path: str, house_rules: bool = True, full: bool = False) -> dict:
        return lint_envelope(ctx, path, house_rules, full)

    @host.tool("addon_new", read_only=False, title="Create an addon project", description=(
        "Create a new addon project for the user: <projects_root>/<name> with a .toc, Core.lua and "
        ".gitignore, a git repo with a first commit, Scryer's rules, agents, hooks and settings, "
        "and a junction into the client's AddOns folder (link=false to skip it). Only when the "
        "user asks for a new addon."))
    def addon_new(name: str, notes: str = "", author: str = "", link: bool = True) -> dict:
        cfg = _need_cfg(ctx)
        out = project.new(cfg, name, notes, author, link, _active(ctx))
        return envelope(out, source=SOURCE, verified="measured", notes=out.pop("notes"),
                        next_step=f'Tell the user to open Claude Code in {out["path"]} (not the AddOns '
                                  "folder) and check /memory and /agents in the first session.")

    @host.tool("addon_install", read_only=False, title="Install Scryer into an addon", description=(
        "(Re)install Scryer's per-addon files into one of the user's addon projects: .luacheckrc, "
        "the managed block of .claude/CLAUDE.md, .claude/settings.json (edit hook, permissions), "
        ".claude/rules/wow-rules.md, .claude/agents/, AGENTS.md and the git pre-commit hook, and "
        "register it. Safe to repeat. Only a registered addon or a folder directly under "
        "projects_root; never for third-party addons."))
    def addon_install(path: str) -> dict:
        cfg = _need_cfg(ctx)
        target = _resolve(cfg, path)
        err = install.tool_target_error(cfg, target)
        if err:
            raise common.AddonError(err)
        out = install.install(cfg, target, _active(ctx))
        return envelope(out, source=SOURCE, verified="measured", notes=out.pop("notes"))


# --- scryer sync ---------------------------------------------------------------


def sync(ctx, version: str, dry: bool, log) -> None:
    """`scryer sync` step 5: interface numbers, re-install and scan of every
    registered addon, for the client build `version`."""
    cfg = _cfg(ctx)
    if cfg is None:
        log("  skipped: no scryer.toml loaded")
        return
    reg = common.load_registry(cfg)
    if not reg:
        log(f"  no registered addons ({common.norm(common.registry_path(cfg))})")
        return
    derived = None
    if version != "<version>":
        from scryer.core import winpaths
        derived = winpaths.interface_from_version(version)
    if cfg.interface is not None and derived is not None and derived != cfg.interface:
        log(f"  scryer.toml interface {cfg.interface}, but {version} derives {derived}: check in game with "
            f"/dump select(4, GetBuildInfo()), set interface in scryer.toml, then scryer addon update")
    for line in project.update(cfg, _active(ctx), dry=dry):
        log("  " + line)
    for name, info in sorted(reg.items()):
        path = Path(info["path"])
        if not path.is_dir():
            continue
        if dry:
            log(f"  would lint {name}")
            continue
        res = lint.lint(cfg, path)
        log(f"  {name}: luacheck {res.luacheck.status}, scan {res.scan.status} ({res.scan.detail})")
        for ln in (res.luacheck.lines + res.scan.lines)[:10]:
            log("    " + ln)


# --- CLI ----------------------------------------------------------------------


def add_cli(sub, ctx):
    p = sub.add_parser("addon", help="the user's addon projects: new, install, remove, update, lint")
    s = p.add_subparsers(dest="addon_cmd", required=True)
    q = s.add_parser("new", help="create <projects_root>/<name>, install, commit, junction")
    q.add_argument("name")
    q.add_argument("--notes", default="", help="one-line purpose for ## Notes")
    q.add_argument("--author", default="")
    q.add_argument("--no-link", action="store_true", help="no junction into the client AddOns folder")
    q = s.add_parser("install", help="(re)install Scryer's files into an addon project")
    q.add_argument("path")
    q = s.add_parser("remove", help="remove the junction and the registry entry")
    q.add_argument("name")
    q.add_argument("--delete", action="store_true", help="also delete the project folder")
    q = s.add_parser("update", help="interface numbers and a re-install for every registered addon")
    q.add_argument("--dry-run", action="store_true")
    s.add_parser("relink", help="junction every addon into the configured client, remove old junctions")
    q = s.add_parser("lint", help="luacheck + scan_addon")
    q.add_argument("path", help="addon folder or registered name")
    q.add_argument("--json", action="store_true")
    q.add_argument("--no-house", action="store_true", help="skip the profile's house rules")
    s.add_parser("list", help="registered addons and their junctions")
    q = s.add_parser("luacheckrc", help="write an addon's .luacheckrc")
    q.add_argument("path")
    p.set_defaults(_handler=_cli)


def _cli(args, ctx) -> int:
    try:
        return _run(args, ctx)
    except common.AddonError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _print_install(out: dict) -> None:
    print(f"installed Scryer into {out['name']}: {', '.join(out['written'])} "
          f"(agents: {', '.join(out['agents'])})")
    print(out["pre_commit"])
    for n in out["notes"]:
        print(f"note: {n}")


def _run(args, ctx) -> int:
    cfg = _need_cfg(ctx)
    c = args.addon_cmd
    if c == "new":
        out = project.new(cfg, args.name, args.notes, args.author, not args.no_link, _active(ctx))
        _print_install(out)
        print(f"created {out['path']} (## Interface {out['interface']}, {out['interface_source']})")
        if out["junction"]:
            print(f"junction {out['junction']} -> {out['path']}")
        print(f'next: cd "{out["path"]}" and run claude there once, interactively, and accept its trust '
              "prompt: until then Claude Code ignores the project's allow rules")
        return 0
    if c == "install":
        _print_install(install.install(cfg, _resolve(cfg, args.path), _active(ctx)))
        return 0
    if c == "remove":
        for line in project.remove(cfg, args.name, args.delete):
            print(line)
        return 0
    if c == "update":
        for line in project.update(cfg, _active(ctx), dry=args.dry_run):
            print(line)
        return 0
    if c == "relink":
        for line in project.relink(cfg) + project.update(cfg, _active(ctx)):
            print(line)
        return 0
    if c == "lint":
        if args.json:
            print(json.dumps(lint_envelope(ctx, args.path, not args.no_house, full=True), indent=1))
            return 0
        addon_dir = _resolve(cfg, args.path)
        res = lint.lint(cfg, addon_dir, house_rules=not args.no_house)
        print(f"luacheck: {res.luacheck.status} ({res.luacheck.detail})")
        for ln in res.luacheck.lines:
            print("  " + ln)
        print(f"scan_addon: {res.scan.status} ({res.scan.detail})")
        for ln in res.scan.lines:
            print("  " + ln)
        return 1 if res.blocking else 0
    if c == "list":
        reg = common.load_registry(cfg)
        if not reg:
            print(f"no registered addons ({common.norm(common.registry_path(cfg))})")
        for name, info in sorted(reg.items()):
            lk = info.get("link")
            state = "no junction"
            if lk:
                ok = common.is_junction(lk) and common.same_path(common.junction_target(lk), info["path"])
                state = f"junction {lk}" + ("" if ok else " MISSING or wrong target")
            print(f"{name:<20} {info['path']}  ({state})")
        return 0
    if c == "luacheckrc":
        print(common.norm(luacheckrc.write(_resolve(cfg, args.path), cfg)))
        return 0
    return 2
