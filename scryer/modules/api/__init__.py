"""api module: WoW UI API lookups, secret-value checks, code rules, addon scan.

MCP tools: api_lookup, api_search, secret_check, code_rules, scan_addon.
CLI: scryer api get|search|ns|event|type|systems|stats|fx|secret|rules|scan|
     dump|build-index|diff|regress (scryer api -h).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from scryer.core import profile as profile_mod
from scryer.core.envelope import cap_field, cap_rows, envelope
from scryer.modules.api import lookup, paths, rules, scan, secrets

MAX_TEXT_LINES = 150
FULL_LIMIT = 1000


def _cfg(ctx):
    return getattr(ctx, "config", None) if ctx is not None else None


def index_info(cfg) -> tuple[Path, dict]:
    from scryer.modules.api.rebuild import read_stamps
    db = paths.index_path(cfg)
    return db, read_stamps(db) if db.is_file() else {}


def _source(db: Path) -> str:
    where = "shipped" if db == paths.API_DB else "local rebuild"
    return f"api.db ({where}): Blizzard_APIDocumentationGenerated + labeled supplemental"


def _notes(stamps: dict) -> list[str]:
    if not stamps:
        return ["this index has no build stamp; rebuild it with: scryer api build-index"]
    return []


def _cap_text(text: str, full: bool) -> tuple[str, bool]:
    lines = text.splitlines()
    if full or len(lines) <= MAX_TEXT_LINES:
        return text, False
    return "\n".join(lines[:MAX_TEXT_LINES]) + f"\n... {len(lines) - MAX_TEXT_LINES} more lines (full=true)\n", True


STATUS = {0: "blizzard", 1: "none", 2: "supplemental_only"}


def check_ids(ctx, res) -> str:
    """Add ID findings for literal spell/item IDs through the data module
    (in-process). Returns the note saying what was checked, or why not."""
    reg = getattr(ctx, "registry", None)
    st = reg.modules.get("data") if reg else None
    if st is None or st.state != "active":
        return "literal spell/item IDs: NOT MEASURED (the data module is not active)"
    cands = scan.literal_ids(Path(res.path))
    if not cands:
        return "literal spell/item IDs: none found in spell/item API calls"
    from scryer.modules.data import builds, ids
    try:
        found, _build, note = ids.validate(_cfg(ctx), cands)
    except (builds.BuildError, OSError) as exc:
        return f"literal spell/item IDs: NOT MEASURED ({exc})"
    res.findings.extend(found)
    res.findings.sort(key=lambda x: (scan.ORDER[x[0]], x[1], x[2]))
    return f"literal spell/item IDs: {note}; {len(found)} ID finding(s) (leads, not verdicts)"


def _lookup_env(cfg, cmd, query, as_json=False, official_only=False, full=False, limit=None):
    db, stamps = index_info(cfg)
    lim = FULL_LIMIT if full else (limit or lookup.DEFAULT_LIMIT)
    r = lookup.run(cmd, query, db, as_json=as_json, limit=lim, official_only=official_only)
    text, cut = _cap_text(r.text, full)
    notes = _notes(stamps)
    nxt = None
    if r.rc == 2:
        notes.append("answer is from supplemental (unofficial) data: say so and name the source; "
                     "verify in game before relying on it")
    if r.rc == 1:
        nxt = ("Not in this build under that name. Do not substitute a similar name; say it does not exist. "
               "A library an addon embeds (LibStub, Ace3; in Libs/) is never in this index: verify its "
               "functions in that library's source in the addon.")
    return envelope({"status": STATUS.get(r.rc, str(r.rc)), "text": text},
                    source=_source(db), verified="unverified" if r.rc == 2 else "source-read",
                    build=stamps.get("index_build"), truncated=cut or (r.hit_limit and not full),
                    notes=notes, next_step=nxt)


def register(host):
    ctx = host.context

    @host.tool("api_lookup", always_load=True, title="WoW API lookup", description=(
        "Exact WoW Forever UI API record by name, from Blizzard's generated docs plus labeled "
        "supplemental data. kind='get' (default): function, event literal, struct/enum, script "
        "handler, Lua global, GlobalString; a bare name finds it in every namespace. kind='type': "
        "structure/enum definition, with an unofficial fallback for undocumented types such as "
        "AuraData. kind='fx': FrameXML mixin, template (child keys, inherited), named frame, font, "
        "helper function. Look up every API before writing it; never from memory. "
        "status 'none' means the name does not exist in this build (libraries an addon embeds, "
        "such as LibStub or Ace3, are not indexed)."))
    def api_lookup(name: str, kind: str = "get", as_json: bool = False,
                   official_only: bool = False, full: bool = False) -> dict:
        if kind not in ("get", "type", "fx"):
            raise ValueError("kind must be get, type or fx")
        return _lookup_env(_cfg(ctx), kind, name, as_json, official_only, full)

    @host.tool("api_search", title="WoW API search", description=(
        "Find WoW Forever UI APIs when you have no exact name. mode='text' (default): full-text "
        "search over names, signatures and doc strings; use two or three content words. "
        "mode='ns': everything in a namespace or system (C_Spell). mode='event': events whose "
        "name contains the query (UNIT_SPELLCAST). mode='systems': systems matching a keyword. "
        "mode='stats': index summary. Then api_lookup the best hit."))
    def api_search(query: str = "", mode: str = "text", official_only: bool = False,
                   full: bool = False) -> dict:
        cmd = {"text": "search", "ns": "ns", "event": "event", "systems": "systems", "stats": "stats"}.get(mode)
        if cmd is None:
            raise ValueError("mode must be text, ns, event, systems or stats")
        return _lookup_env(_cfg(ctx), cmd, query, False, official_only, full)

    @host.tool("secret_check", title="Secret-value check", description=(
        "Secret-value facts for WoW API names: for each function, event or widget method, "
        "Blizzard's secret predicates (when values become secret), preconditions and their "
        "failure mode, per-field payload flags, widget aspects and anchoring, plus the matching "
        "rule lines from the secret-value reference. Run it on every API, event and widget "
        "method an answer uses that touches auras, cooldowns, health, power, stats, identity, "
        "threat, casts, loss of control or event payloads. flag='<Flag>' (optionally value=) "
        "instead lists the APIs that carry one flag."))
    def secret_check(names: list[str] | None = None, flag: str = "", value: str = "",
                     full: bool = False) -> dict:
        db, stamps = index_info(_cfg(ctx))
        if flag:
            rows = secrets.by_flag(db, flag, value or None)
            kept, cut = cap_rows([{"name": f, "system": s, "kind": k} for f, s, k in rows], full=full)
            return envelope({"flag": flag, "value": value or None, "count": len(rows), "apis": kept},
                            source=_source(db),
                            verified="source-read", build=stamps.get("index_build"), truncated=cut,
                            notes=_notes(stamps))
        names = list(names or [])
        if not names:
            raise ValueError("give names, or flag")
        res = secrets.lookup(db, names)
        lines = []
        for heading, line in secrets.rule_lines(secrets.flags_in(res)):
            v, _ = cap_field(line, 400, full)
            lines.append({"section": heading, "line": v})
        missing = [n for n, e in res.items() if not e]
        notes = _notes(stamps)
        if missing:
            notes.append(f"no secret flags for {missing}: that does not prove the values are never "
                         "secret; check the struct with api_lookup kind=type")
        text, cut = _cap_text(secrets.render(res), full)
        return envelope({"text": text, "rule_lines": lines}, source=_source(db) + " + references/secret-values.md",
                        verified="source-read", build=stamps.get("index_build"), truncated=cut, notes=notes)

    @host.tool("code_rules", title="Addon code rules", description=(
        "Only the rule sections that match a topic, from Scryer's addon code rules (code-style), "
        "the secret-value model (secret-values), addon basics (layout, .toc, events, "
        "SavedVariables), the common embedded libraries (libraries: Ace3, LibSharedMedia, "
        "AceComm, LibDataBroker, LibDBIcon and others) and the user's house rules (house; their "
        "own addons only, never a third-party addon). Examples: 'zero cost unless enabled', "
        "'taint', 'lua 5.1', 'timers', 'displaying secret data', 'saved variables', 'shared media', "
        "'addon communication', 'checklist'. A doc name returns that whole "
        "doc. No topic: the list of section headings."))
    def code_rules(topic: str = "", full: bool = False) -> dict:
        prof = profile_mod.load(_cfg(ctx))
        notes = list(prof.errors)
        if not prof.rules_md:
            notes.append(f"no house rules: {prof.path / 'rules.md' if prof.path else 'no profile'} not found")
        if not topic.strip():
            return envelope({"contents": rules.contents(prof)}, source="Scryer references + profile",
                            verified="source-read", notes=notes)
        secs = rules.match(topic, prof, limit=10 if full else 3)
        out, cut = [], False
        for s in secs:
            text, c = _cap_text(s.text, full)
            cut = cut or c
            out.append({"doc": s.doc, "heading": s.heading, "text": text})
        nxt = None if out else "No section matched; call code_rules with no topic for the headings."
        return envelope({"topic": topic, "sections": out}, source="Scryer references + profile",
                        verified="source-read", truncated=cut, notes=notes, next_step=nxt)

    @host.tool("scan_addon", title="Scan addon Lua", description=(
        "Static scan of an addon folder's Lua against this build's API index: MISSING (C_* call "
        "not in build), MOVED (old global now inside a C_* namespace), EVENT (event not in "
        "build), STYLE (non-ASCII, Lua 5.1 syntax, plus the profile's house rules when "
        "house_rules is true), ID (literal spell/item ID not in the extracted game data), "
        "SECRET (secret-value risks), NIL (may return nothing), LIB (MISSING/MOVED/EVENT/SECRET "
        "inside an embedded library folder, never blocking), VERIFY "
        "(undocumented globals to confirm). Use house_rules=false for third-party addons. "
        "MOVED and VERIFY are leads, not verdicts."))
    def scan_addon(path: str, house_rules: bool = True, no_nil: bool = False,
                   official_only: bool = False, full: bool = False) -> dict:
        cfg = _cfg(ctx)
        db, stamps = index_info(cfg)
        prof = profile_mod.load(cfg)
        res = scan.scan(Path(path), db, no_nil=no_nil, official_only=official_only,
                        house_style=prof.style if house_rules else ())
        id_note = check_ids(ctx, res)
        rows, cut = cap_rows(res.as_rows(), full=full)
        verify = sorted(res.verify.items(), key=lambda kv: -len(kv[1]))
        vrows, vcut = cap_rows([{"name": n, "at": locs[:3], "count": len(locs)} for n, locs in verify],
                               limit=40, full=full)
        notes = _notes(stamps) + prof.errors
        if house_rules and not prof.style:
            notes.append("no house scan rules in the profile (profile.toml [[scan.style]])")
        notes.append(id_note)
        if res.counts["LIB"]:
            notes.append(scan.LIB_NOTE)
        nxt = None
        if res.blocking:
            nxt = (f"Fix the {res.blocking} MISSING/MOVED/EVENT/STYLE finding(s) before committing; "
                   "then SECRET, then NIL. api_lookup each MOVED name for the current API.")
        return envelope({"path": res.path, "files": res.files, "lib_files": res.lib_files, "counts": res.counts,
                         "findings": rows, "verify": vrows},
                        source=_source(db), verified="source-read", build=stamps.get("index_build"),
                        truncated=cut or vcut, notes=notes, next_step=nxt)


# --- CLI ----------------------------------------------------------------------


def add_cli(sub, ctx):
    p = sub.add_parser("api", help="WoW API index: lookups, scan, rebuild")
    s = p.add_subparsers(dest="api_cmd", required=True)
    for cmd in lookup.COMMANDS:
        q = s.add_parser(cmd)
        q.add_argument("query", nargs="?", default="")
        q.add_argument("--json", action="store_true")
        q.add_argument("--limit", type=int, default=lookup.DEFAULT_LIMIT)
        q.add_argument("--official-only", action="store_true")
        q.add_argument("--db", type=Path)
    q = s.add_parser("secret", help="secret-value flags for names, or the APIs carrying --flag")
    q.add_argument("names", nargs="*")
    q.add_argument("--flag")
    q.add_argument("--value", help="with --flag: only this flag value")
    q.add_argument("--json", action="store_true")
    q.add_argument("--db", type=Path)
    q = s.add_parser("rules", help="rule sections matching a topic (no topic: headings)")
    q.add_argument("topic", nargs="*")
    q = s.add_parser("libraries", help="the core library catalog, or the catalog libraries an addon embeds")
    q.add_argument("path", nargs="?", type=Path, help="an addon folder")
    q = s.add_parser("scan", help="scan an addon folder")
    q.add_argument("path", type=Path)
    q.add_argument("--json", action="store_true")
    q.add_argument("--no-nil", action="store_true")
    q.add_argument("--no-verify", action="store_true")
    q.add_argument("--no-style", action="store_true", help="skip every STYLE check")
    q.add_argument("--no-house", action="store_true", help="skip the profile's house rules (third-party addons)")
    q.add_argument("--official-only", action="store_true")
    q.add_argument("--no-predicates", action="store_true")
    q.add_argument("--db", type=Path)
    q = s.add_parser("dump", help="dump the client's UI files through WTL")
    q.add_argument("--build", help="default: the client build")
    q = s.add_parser("build-index", help="rebuild api.db (index + FrameXML supplemental together)")
    q.add_argument("--build", help="default: the client build")
    q.add_argument("--source", choices=("auto", "wtl", "gethe"), default="auto")
    q.add_argument("--ship", action="store_true", help="write the repo's shipped index and references (maintainer)")
    q.add_argument("--offline", action="store_true", help="use only cached wiki pages")
    q = s.add_parser("diff", help="compare two index builds")
    q.add_argument("old", type=Path)
    q.add_argument("new", type=Path)
    q.add_argument("--ns")
    q.add_argument("--json", action="store_true")
    q.add_argument("-o", "--out", type=Path)
    q = s.add_parser("regress", help="lookup output, old index vs new")
    q.add_argument("old_db", type=Path)
    q.add_argument("new_db", type=Path, nargs="?")
    q.add_argument("--old-script", type=Path, help="a standalone wowapi.py for the old side")
    q.add_argument("--expect", type=Path, help="scryer api diff --json output")
    q.add_argument("--official-only", action="store_true")
    q.add_argument("--ignore-key-order", action="store_true")
    q.add_argument("--sample", type=int, default=250)
    q.add_argument("--show", type=int, default=20, help="print at most N changed cases")
    p.set_defaults(_handler=_cli)


def _client_build(cfg):
    from scryer.core import winpaths
    flavor = cfg.client if cfg and cfg.client else winpaths.detect_client()
    cb = winpaths.client_build(flavor) if flavor else None
    if cb is None:
        raise SystemExit("no client build found; pass --build")
    return cb.version


def _cli(args, ctx) -> int:
    cfg = _cfg(ctx)
    c = args.api_cmd
    if c in lookup.COMMANDS:
        db = args.db or paths.index_path(cfg)
        r = lookup.run(c, args.query, db, as_json=args.json, limit=args.limit, official_only=args.official_only)
        sys.stdout.write(r.text)
        return r.rc
    if c == "secret":
        db = args.db or paths.index_path(cfg)
        if args.flag:
            for full, system, kind in secrets.by_flag(db, args.flag, args.value):
                print(f"{full}\t{system}\t{kind}")
            return 0
        res = secrets.lookup(db, args.names)
        print(json.dumps(res, indent=1) if args.json else secrets.render(res), end="" if not args.json else "\n")
        return 0 if any(res.values()) else 1
    if c == "libraries":
        from scryer.modules.api import catalog
        cat = catalog.load()
        libs = cat.embedded(args.path) if args.path else cat.libraries
        where = f"embedded in {args.path}" if args.path else "in the catalog"
        print(f"{len(libs)} core librar{'y' if len(libs) == 1 else 'ies'} {where} "
              f"(catalog checked {cat.checked} against index {cat.index_build})")
        for lib in libs:
            globs = f"; globals {', '.join(lib.globals)}" if lib.globals else ""
            print(f"  {lib.name:<22} {lib.release}{globs}")
            print(f"  {'':<22} Forever: .toc {lib.forever_toc}; scan {lib.forever_scan}")
        if args.path:
            print("Their LIB findings in this addon: scryer api scan <path>. Use: code_rules libraries.")
        return 0
    if c == "rules":
        prof = profile_mod.load(cfg)
        topic = " ".join(args.topic)
        if not topic:
            for doc, heads in rules.contents(prof).items():
                print(f"{doc}:")
                for h in heads:
                    print(f"  {h}")
            return 0
        secs = rules.match(topic, prof)
        for s in secs:
            print(f"[{s.doc}] {s.text}")
        return 0 if secs else 1
    if c == "scan":
        db = args.db or paths.index_path(cfg)
        prof = profile_mod.load(cfg)
        res = scan.scan(args.path, db, no_nil=args.no_nil, no_style=args.no_style,
                        house_style=() if args.no_house else prof.style,
                        official_only=args.official_only, no_predicates=args.no_predicates)
        id_note = check_ids(ctx, res)
        if args.json:
            print(json.dumps(res.as_rows(), indent=1))
            return 0
        sys.stdout.write(scan.render(res, args.no_verify))
        print(id_note)
        if res.counts["LIB"]:
            print(scan.LIB_NOTE)
        return 1 if res.blocking else 0
    if c == "dump":
        from scryer.modules.api import rebuild, ui_dump
        build = args.build or _client_build(cfg)
        root = paths.ui_source(cfg.data_root, build)
        res = ui_dump.dump(rebuild._files_csv(cfg, build), root, build, cfg.wtl_url, progress=print)
        print(f"{res.written}/{res.expected} files, {len(res.failed)} failed, "
              f"{len(res.collisions)} case collisions -> {res.root}")
        for f in res.failed[:20]:
            print(f"  failed: {f}")
        return 0 if res.complete else 1
    if c == "build-index":
        from scryer.modules.api import rebuild
        build = args.build or _client_build(cfg)
        try:
            out = rebuild.rebuild(cfg, build, source=args.source, ship=args.ship, offline=args.offline)
        except rebuild.RebuildError as exc:
            print(f"build-index failed: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(out["stamps"], indent=1))
        return 0
    if c == "diff":
        from scryer.modules.api import apidiff
        d = apidiff.diff(args.old, args.new, args.ns)
        if args.json:
            text = json.dumps({k: v for k, v in d.items() if not k.startswith("_")}, indent=1)
        else:
            text = apidiff.render(d, args.old, args.new, args.ns)
        if args.out:
            args.out.write_text(text + "\n", encoding="utf-8")
            print(f"wrote {args.out}: {len(d['removed'])} removed, {len(d['moved'])} moved, "
                  f"{len(d['added'])} added, {len(d['changed'])} changed")
        else:
            print(text)
        return 0
    if c == "regress":
        from scryer.modules.api import regress
        expect = json.loads(args.expect.read_text(encoding="utf-8")) if args.expect else None
        counts, shown = regress.regress(args.old_db, args.new_db or paths.index_path(cfg),
                                        old_script=args.old_script, expect=expect,
                                        official_only=args.official_only, sample=args.sample,
                                        show=args.show, ignore_key_order=args.ignore_key_order)
        for s in shown:
            print(f"CHANGED {s['case']}  rc {s['rc'][0]} -> {s['rc'][1]}  first difference at char {s['at']}")
            print("  old:", repr(s["old"]))
            print("  new:", repr(s["new"]))
        print(" ".join(f"{k}={v}" for k, v in counts.items()))
        return 1 if counts["changed"] else 0
    return 2
