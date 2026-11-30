"""Static scan of an addon's Lua against the API index.

    scan(path, db, ...) -> ScanResult

Severities, worst first:
  MISSING    C_* call not in this build
  MOVED      global call that doesn't exist as a global but does inside a C_* namespace
  EVENT      RegisterEvent/RegisterUnitEvent literal, or event-named handler, not in this build
  STYLE      non-ASCII, goto/labels, Lua 5.4 syntax; plus the profile's house
             rules (profile.toml [[scan.style]]) when house_rules is on
  ID         a literal spell or item ID passed to a spell/item API that the
             build's game data does not have (or a spell tagged as possibly
             cut Season of Discovery content). Added by scan_addon through the
             data module; literal_ids() finds the candidates
  SECRET     call to an API with secret-value restrictions (NotAllowed / SecretReturns),
             a Blizzard secret predicate or Error precondition, an event whose payload
             may be secret, a widget getter that may return a secret because the same
             file passes a non-literal value to a setter that adds that aspect, or an
             anchoring getter (GetWidth, GetPoint, ...) in a file that feeds
             non-literal values to a widget setter that accepts secrets
  NIL        call to an API flagged MayReturnNothing
  LIB        a MISSING, MOVED, EVENT or SECRET finding in an embedded library
             folder (LIB_DIRS). Never blocking; no STYLE, NIL, VERIFY or ID
             checks and no house rules run on library files
  VERIFY     capitalized global call not in the docs and not defined by the addon
             (FrameXML helper, undocumented global, or removed API: check in game)

Skips comments. Names a library defines excuse only calls inside library
files; names the addon defines excuse only calls in the addon's own files.
The library catalog (catalog.py) adds two things: the globals of embedded
catalog libraries (LibStub) are not VERIFY leads, and a LIB finding the
catalog lists as reviewed carries the review note.
Static only: aliased locals and dynamic calls are not traced. MOVED and VERIFY are leads to confirm, not verdicts.
Globals FrameXML defines (supplemental table) and names in known_globals.txt
are left out of VERIFY; they never excuse MISSING or MOVED, which are checked
first. The SECRET widget and event checks are per-file heuristics.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from scryer.modules.api import catalog, paths
from scryer.modules.api.secrets import PLAYER_EXEMPT

ORDER = {"MISSING": 0, "MOVED": 1, "EVENT": 2, "STYLE": 3, "ID": 4, "SECRET": 5, "NIL": 6, "LIB": 7}
BLOCKING = ("MISSING", "MOVED", "EVENT", "STYLE")
LIB_KINDS = ("MISSING", "MOVED", "EVENT", "SECRET")   # the checks library files get, reported as LIB
LIB_NOTE = ("LIB findings are in embedded library folders and never block: the library calls an API this "
            "build does not have, or handles values that can be secret. Tell the user which library; a newer "
            "release of it may fix them. Edit a library's files only when the user asks.")

RE_NS_CALL = re.compile(r"\b(C_[A-Za-z0-9_]+)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(")
RE_GLOBAL_CALL = re.compile(r"(?<![.:\w])([A-Za-z_][A-Za-z0-9_]*)\s*\(")
RE_EVENT = re.compile(r"Register(?:Unit)?Event\s*\(\s*[\"']([A-Z0-9_]+)[\"']")
RE_EVENT_TABLE = re.compile(r"\b([A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+)\b")
# The value of `t.EVENT_NAME = <value>` that makes it an event handler: an
# inline function or a function name (an identifier with a lowercase letter,
# not true/false/nil). A number, string, table or ALL_CAPS constant makes it
# a constant (ChatThrottleLib.MAX_CPS = 800), and `==` a comparison.
HANDLER_VALUE = (r"(?!=)\s*(?:function\b"
                 r"|(?!(?:true|false|nil)\b)(?=[\w.:]*[a-z])[A-Za-z_][\w.:]*\s*(?:[,;)]|--|$))")
RE_LOCAL_DEF = re.compile(r"(?:local\s+function\s+|function\s+|local\s+)([A-Za-z_][A-Za-z0-9_]*)")
# Text output uses ASCII punctuation: redirected, Python writes the console
# code page (cp1252 on most Windows installs), which UTF-8 readers show as
# replacement characters.
ASCII_PUNCT = str.maketrans({"—": "-", "–": "-", "…": "...", "→": "->",
                             "‘": "'", "’": "'", "“": '"', "”": '"'})
RE_COMMENT = re.compile(r"--\[(=*)\[.*?\]\1\]|--[^\n]*", re.S)

# General checks for any addon: Lua 5.1 syntax. House rules (OnUpdate,
# StaticPopup, framework conventions) come from the profile.
CORE_STYLE = [
    ("goto", re.compile(r"\bgoto\b"), "goto is not Lua 5.1"),
    ("label", re.compile(r"::[A-Za-z_]\w*::"), "labels are not Lua 5.1"),
    ("const/close", re.compile(r"<\s*(?:const|close)\s*>"), "<const>/<close> is not Lua 5.1"),
    ("table.unpack", re.compile(r"\btable\.unpack\b"), "use global unpack (Lua 5.1)"),
]
LUA_BUILTINS = set("""assert error ipairs pairs next pcall xpcall print select setmetatable
getmetatable rawget rawset rawequal tonumber tostring type unpack require function if while
for return and or not local then end elseif do repeat until""".split())

RE_FIRST_LITERAL = r"\s*\(\s*[\"'](\w+)[\"']"
RE_METHOD = re.compile(r":\s*([A-Z][A-Za-z0-9_]*)\s*\(")
_LIT = r"(?:-?\d+(?:\.\d+)?|\"[^\"\n]*\"|'[^'\n]*'|true|false|nil)"
RE_LITERAL_ARGS = re.compile(rf"\s*(?:{_LIT}\s*(?:,\s*{_LIT}\s*)*)?\)")
RE_UNIT_EVENT = re.compile(r"RegisterUnitEvent\s*\(\s*[\"']([A-Z0-9_]+)[\"']((?:\s*,\s*[\"']\w+[\"'])*)")
ANCHOR_TRIGGERS_EXTRA = {"SetValue", "SetMinMaxValues"}  # StatusBar; warcraft.wiki.gg Secret_Values
# Folder names that hold embedded third-party libraries, at any depth below
# the addon root, matched case-sensitively. scan_addon and the addon's
# .luacheckrc (exclude_files) both read this list.
LIB_DIRS = ("Libs", "libs", "Lib")


@dataclass
class ScanResult:
    path: str
    db: str
    files: int
    findings: list[tuple] = field(default_factory=list)   # (severity, file, line, api, message)
    verify: dict = field(default_factory=dict)            # name -> ["file:line", ...]
    lib_files: int = 0                                    # .lua files scanned in library folders

    @property
    def counts(self) -> dict:
        c = {k: 0 for k in ORDER}
        for f in self.findings:
            c[f[0]] += 1
        return c

    @property
    def blocking(self) -> int:
        c = self.counts
        return sum(c[k] for k in BLOCKING)

    def as_rows(self) -> list[dict]:
        return [dict(zip(("severity", "file", "line", "api", "message"), x)) for x in self.findings]


def load_known(path: Path | None = None) -> set:
    try:
        with open(path or paths.KNOWN_GLOBALS, encoding="ascii") as fh:
            return {l.strip() for l in fh if l.strip() and not l.startswith("#")}
    except OSError:
        return set()


def _ro(db):
    return sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)


def load_index(c):
    fns, globals_, bare_to_ns, events = {}, {}, defaultdict(list), set()
    for kind, full, ns, name, lit, js in c.execute(
            "SELECT kind, full, namespace, name, literal, json FROM api WHERE kind IN ('function','event')"):
        if kind == "event":
            events.add(lit or name)
            continue
        d = json.loads(js)
        fns[full] = d
        if ns:
            bare_to_ns[name].append(full)
        else:
            globals_[name] = d
    return fns, globals_, bare_to_ns, events


def load_framexml_known(c):
    """Global names FrameXML defines (supplemental table). Used only to silence
    VERIFY; they never excuse MISSING or MOVED, which are checked first."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='supp'").fetchone():
        return set()
    return {n for (n,) in c.execute(
        "SELECT name FROM supp WHERE kind IN ('function','mixin','table','frame','font','globalstring','color')")}


def flags_for(d):
    out = []
    if d.get("secret_args") == "NotAllowed":
        out.append(("SECRET", "SecretArguments=NotAllowed — scrubsecretvalues() before passing data"))
    if d.get("secret_returns"):
        out.append(("SECRET", "returns secret values — check issecretvalue() before math/compare"))
    if d.get("may_return_nothing"):
        out.append(("NIL", "may return nothing — nil-check the result"))
    return out


def load_predicates(c):
    """full name -> [(predicate, type, failure mode)] for documented functions."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='secret_flags'").fetchone():
        return {}
    preds = {n: (t, fm) for n, t, fm in c.execute("SELECT name, type, failure_mode FROM secret_predicates")}
    out = defaultdict(list)
    for full, system, flag in c.execute(
            "SELECT full, system, flag FROM secret_flags WHERE kind='function' AND part=''"):
        if flag in preds and not system.endswith("API") and not system.startswith("FrameAPI"):
            out[full].append((flag,) + preds[flag])
    return out


def predicate_findings(preds, full, text):
    out = []
    for flag, ptype, failure in preds.get(full, []):
        if ptype == "Secret":
            m = re.search(re.escape(full) + RE_FIRST_LITERAL, text)
            if m and m.group(1) in PLAYER_EXEMPT.get(flag, ()):
                continue  # e.g. UnitName("player"): exempt by the predicate's wording
            out.append(("SECRET", f"may return secret values ({flag}) - see secret_check {full}"))
        elif ptype == "Precondition" and failure == "Error":
            out.append(("SECRET", f"raises a Lua error if precondition {flag} fails - guard the call"))
    return out


def load_widget_secrets(c):
    """events: {event: [flag]}, setters: {name: aspects}, getters: {name: aspects},
    anchoring: {getter names}, anchor_triggers: {setter names}."""
    empty = ({}, {}, {}, set(), set())
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='secret_flags'").fetchone():
        return empty
    secret_preds = {n for (n,) in c.execute("SELECT name FROM secret_predicates WHERE type='Secret'")}
    events = defaultdict(list)
    for full, flag in c.execute("SELECT full, flag FROM secret_flags WHERE kind='event' AND part=''"):
        if flag in secret_preds or flag == "SecretPayloads":
            events[full].append(flag)
    for full, part, flag in c.execute(  # single payload fields, e.g. UNIT_COMBAT amount: SecretValue
            "SELECT full, part, flag FROM secret_flags WHERE kind='event' AND part LIKE 'payload:%' "
            "AND flag IN ('SecretValue', 'ConditionalSecret')"):
        events[full].append(f"{part.split(':', 1)[1]}: {flag}")
    rows = c.execute("SELECT full, system, flag, value FROM secret_flags WHERE kind='function' AND part='' "
                     "AND (system LIKE '%API' OR system LIKE 'FrameAPI%')").fetchall()
    by_fn = defaultdict(dict)
    for full, system, flag, value in rows:
        by_fn[(full, system)][flag] = value
    setters, getters, anchoring, triggers = defaultdict(set), defaultdict(set), set(), set()
    for (full, _), f in by_fn.items():
        tainted_ok = f.get("SecretArguments") == "AllowedWhenTainted"
        if "SecretArgumentsAddAspect" in f and tainted_ok:
            setters[full].update(x.strip() for x in f["SecretArgumentsAddAspect"].split(","))
        if "SecretReturnsForAspect" in f:
            getters[full].update(x.strip() for x in f["SecretReturnsForAspect"].split(","))
        if "SecretWhenAnchoringSecret" in f:
            anchoring.add(full)
        if tainted_ok and "SecretArgumentsAddAspect" not in f and full.startswith("Set"):
            triggers.add(full)  # accepts secrets but adds no aspect: marks the whole object
    triggers |= ANCHOR_TRIGGERS_EXTRA
    return dict(events), dict(setters), dict(getters), anchoring, triggers


def event_findings(wsec, text, events_known):
    out = []
    ev_flags = wsec[0]
    units_by_ev = {m.group(1): re.findall(r"[\"'](\w+)[\"']", m.group(2)) for m in RE_UNIT_EVENT.finditer(text)}
    for ev in RE_EVENT.findall(text):
        flags = ev_flags.get(ev)
        if not flags or ev not in events_known:
            continue
        units = units_by_ev.get(ev)
        if units and "SecretPayloads" not in flags and all(
                u in PLAYER_EXEMPT.get(f, ()) for f in flags for u in units):
            continue  # e.g. RegisterUnitEvent("UNIT_SPELLCAST_START", "player")
        out.append(("SECRET", ev, f"payload may be secret ({', '.join(flags)}) - "
                                  f"check each field with secret_check {ev}"))
    return out


def widget_findings(wsec, src, lines):
    """(line, api, message) for getters that may return secrets in this file."""
    _, setters, getters, anchoring, triggers = wsec
    aspects, aspect_src, trigger = set(), {}, None
    for m in RE_METHOD.finditer(src):
        name = m.group(1)
        if RE_LITERAL_ARGS.match(src, m.end()):
            continue
        for asp in setters.get(name, ()):
            aspects.add(asp)
            aspect_src.setdefault(asp, name)
        if name in triggers and trigger is None:
            trigger = name
    out = []
    if not aspects and not trigger:
        return out
    for ln, text in enumerate(lines, 1):
        for m in RE_METHOD.finditer(text):
            name = m.group(1)
            hit = sorted(getters.get(name, set()) & aspects)
            if hit:
                out.append((ln, name, f"may return a secret: this file passes non-literal values to "
                                      f"{aspect_src[hit[0]]} (aspect {', '.join(hit)}); keep your own copy "
                                      f"or check issecretvalue()"))
            elif name in anchoring and trigger:
                out.append((ln, name, f"returns secrets when anchoring is secret (SecretWhenAnchoringSecret); "
                                      f"this file passes non-literal values to {trigger} - check "
                                      f"IsAnchoringSecret() / HasSecretValues()"))
    return out


def lua_files(path: Path, libraries: bool = False) -> list[str]:
    """The .lua files below path outside embedded library folders, or with
    libraries=True the ones inside them. Folder names are matched below path
    only, so a folder above the addon with a library folder's name never
    hides the addon's own files."""
    files = []
    for root, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if d != ".git"]
        rel = os.path.relpath(root, path).split(os.sep)
        if any(p in LIB_DIRS for p in rel) != libraries:
            continue
        files += [os.path.join(root, n) for n in names if n.endswith(".lua")]
    return sorted(files)


def scan(path, db: Path, *, no_nil=False, no_style=False, house_style=(), official_only=False,
         no_predicates=False, known_path: Path | None = None,
         catalog_path: Path | None = None) -> ScanResult:
    """house_style: extra (label, regex, message) STYLE rules, from the profile.
    Files in library folders get only the LIB_KINDS checks, reported as LIB."""
    path = Path(path)
    files = lua_files(path)
    if not files:
        raise FileNotFoundError(f"no .lua files under {path} outside library folders "
                                f"({', '.join(LIB_DIRS)})")
    lib_files = lua_files(path, libraries=True)
    style_rules = [] if no_style else CORE_STYLE + [(r.label, r.pattern, r.message) if hasattr(r, "label") else r
                                                    for r in house_style]
    c = _ro(db)
    try:
        preds = {} if no_predicates else load_predicates(c)
        wsec = ({}, {}, {}, set(), set()) if no_predicates else load_widget_secrets(c)
        fns, globals_, bare_to_ns, events = load_index(c)
        fx_known = set() if official_only else load_framexml_known(c)
    finally:
        c.close()
    known = load_known(known_path)
    cat = catalog.load(catalog_path)
    lib_globals = cat.globals_for(path)   # e.g. LibStub: defined by an embedded catalog library
    verify = defaultdict(list)

    # pass 1: names the addon (or, for library files, the libraries) define
    # themselves, so they are not flagged
    local_defs, lib_defs, sources, style_hits = set(), set(), {}, []
    lib_set = set(lib_files)
    for f in files + lib_files:
        is_lib = f in lib_set
        raw = Path(f).read_text(encoding="utf-8", errors="replace")
        if not no_style and not is_lib:
            rel = os.path.relpath(f, path)
            for ln, text in enumerate(raw.split("\n"), 1):
                bad = sorted({ch for ch in text if ord(ch) > 127})
                if bad:
                    shown = " ".join(f"U+{ord(ch):04X}" for ch in bad[:4])
                    style_hits.append(("STYLE", rel, ln, "non-ASCII", f"non-ASCII character(s) {shown}"))
        src = RE_COMMENT.sub("", raw)
        sources[f] = (src, is_lib)
        (lib_defs if is_lib else local_defs).update(RE_LOCAL_DEF.findall(src))

    findings, seen = [], set()
    for f, (src, is_lib) in sources.items():
        rel = os.path.relpath(f, path)
        lines = src.split("\n")
        defs = lib_defs if is_lib else local_defs
        out = []
        for ln, text in enumerate(lines, 1):
            for ns, name in RE_NS_CALL.findall(text):
                full = f"{ns}.{name}"
                if full not in fns:
                    alt = [x for x in bare_to_ns.get(name, []) if x != full]
                    hint = f" — did you mean {', '.join(alt[:3])}?" if alt else ""
                    out.append(("MISSING", rel, ln, full, f"not in this build{hint}"))
                else:
                    for sev, msg in flags_for(fns[full]) + predicate_findings(preds, full, text):
                        out.append((sev, rel, ln, full, msg))
            for name in RE_GLOBAL_CALL.findall(text):
                if name in LUA_BUILTINS or name in defs or name in known:
                    continue
                if name in globals_:
                    for sev, msg in flags_for(globals_[name]) + predicate_findings(preds, name, text):
                        out.append((sev, rel, ln, name, msg))
                elif name in bare_to_ns and name[0].isupper():
                    out.append(("MOVED", rel, ln, name,
                                f"not a documented global — {', '.join(bare_to_ns[name][:3])} exists; likely moved, verify"))
                elif (name[0].isupper() and not name.isupper() and name not in fx_known
                      and name not in lib_globals and not is_lib):
                    verify[name].append(f"{rel}:{ln}")
            for label, rx, msg in ([] if is_lib else style_rules):
                if rx.search(text):
                    out.append(("STYLE", rel, ln, label, msg))
            for ev in RE_EVENT.findall(text):
                if ev not in events:
                    out.append(("EVENT", rel, ln, ev, "event not in this build"))
            for sev, ev, msg in event_findings(wsec, text, events):
                out.append((sev, rel, ln, ev, msg))
        for ln, api, msg in widget_findings(wsec, src, lines):
            out.append(("SECRET", rel, ln, api, msg))
        # event names used as table keys / dispatch (handlers.FOO = ...), whole file
        for m in RE_EVENT_TABLE.finditer(src):
            ev = m.group(1)
            ln = src.count("\n", 0, m.start()) + 1
            line = lines[ln - 1]
            is_handler = re.search(rf"(?:\.{ev}\s*={HANDLER_VALUE}|\[\s*[\"']{ev}[\"']\s*\]|function\s+\w+[.:]{ev}\s*\()",
                                   line)
            if is_handler and ev not in events and (rel, ev) not in seen:
                seen.add((rel, ev))
                out.append(("EVENT", rel, ln, ev, "handler for an event not in this build"))
        if is_lib:
            lib = cat.library_for(rel)
            kept = []
            for sev, r, ln, api, msg in out:
                if sev not in LIB_KINDS:
                    continue
                note = cat.reviewed_note(lib, sev, api, r) if lib else None
                if note:
                    msg += f" [reviewed in Scryer's library catalog ({lib.name}): {note}]"
                kept.append(("LIB", r, ln, api, f"{sev}: {msg}"))
            out = kept
        findings += out

    findings += style_hits
    if no_nil:
        findings = [x for x in findings if x[0] != "NIL"]
    findings.sort(key=lambda x: (ORDER[x[0]], x[1], x[2]))
    return ScanResult(str(path), str(db), len(files), findings, dict(verify), len(lib_files))


# A call whose last name segment mentions Spell or Item and whose first
# argument is an integer literal. Names that take a slot, bag, book index,
# class or quality number instead of an ID are left out.
RE_ID_CALL = re.compile(r"((?:C_[A-Za-z0-9_]+\s*\.\s*)?([A-Za-z_][A-Za-z0-9_]*))\s*\(\s*(\d+)\s*[,)]")
ID_SKIP = ("Book", "Tab", "Slot", "Bar", "Flyout", "Inventory", "Container", "Bag", "Location",
           "Quality", "Class", "Bonus", "Gem", "Socket", "Upgrade", "Equipment")


def literal_ids(path) -> list[tuple]:
    """(kind, id, file, line, call) for spell/item API calls with a literal ID."""
    path = Path(path)
    out = []
    for f in lua_files(path):
        src = RE_COMMENT.sub("", Path(f).read_text(encoding="utf-8", errors="replace"))
        rel = os.path.relpath(f, path)
        for ln, text in enumerate(src.split("\n"), 1):
            for call, name, num in RE_ID_CALL.findall(text):
                if any(s in name for s in ID_SKIP):
                    continue
                kind = "spell" if "Spell" in name else "item" if "Item" in name else None
                if kind and int(num) > 0:
                    out.append((kind, int(num), rel, ln, re.sub(r"\s+", "", call)))
    return out


def render(res: ScanResult, no_verify: bool = False) -> str:
    counts = res.counts
    libs = f" (+{res.lib_files} in library folders)" if res.lib_files else ""
    out = [f"scanned {res.files} lua files{libs} against {os.path.basename(res.db)}",
           "  " + "  ".join(f"{k}:{counts.get(k, 0)}" for k in ORDER)]
    if res.verify and not no_verify:
        out.append(f"  VERIFY:{len(res.verify)} unique names")
    cur = None
    for sev, rel, ln, api, msg in res.findings:
        if sev != cur:
            out.append(f"\n== {sev} ==")
            cur = sev
        out.append(f"  {rel}:{ln}  {api}  - {msg}")
    if res.verify and not no_verify:
        out.append("\n== VERIFY (not in docs, not defined by addon) ==")
        for name in sorted(res.verify, key=lambda n: -len(res.verify[n])):
            locs = res.verify[name]
            more = f" +{len(locs)-3} more" if len(locs) > 3 else ""
            out.append(f"  {name}  ({', '.join(locs[:3])}{more})")
    return ("\n".join(out) + "\n").translate(ASCII_PUNCT)
