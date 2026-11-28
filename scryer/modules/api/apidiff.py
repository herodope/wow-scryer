"""Compare two API index builds.

    diff(old_db, new_db, ns=None) -> dict    removed, moved, added, changed
    render(d, old, new, ns) -> markdown

Detects added and removed records, signature changes (args, returns, payload,
fields, values), secret-flag and nilability changes, and likely renames or
moves (same bare name, different namespace). Change lines are ranked
BREAKING (removed/reordered/retyped param, new required arg) > SECRET >
VALUE (enum value) > NIL-RISK > info.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path

FLAG_KEYS = ("NeverSecret", "SecretValue", "ConditionalSecret",
             "NeverSecretContents", "ConditionalSecretContents")
SEVERITY_ORDER = {"BREAKING": 0, "SECRET": 1, "VALUE": 2, "NIL-RISK": 3, "info": 4}


def qualified(kind, full, ns, system):
    """Record key: script object and widget methods are stored with bare names
    (GetLocale in LuaLocaleContextAPI), so they are keyed System:Name to keep
    them apart from globals of the same name."""
    if kind in ("function", "event") and not ns and "API" in (system or "") and full == full.split(".")[-1]:
        return f"{system}:{full}"
    return full


def load(path, ns_filter=None):
    c = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    out = {}
    for kind, full, ns, system, js in c.execute("SELECT kind, full, namespace, system, json FROM api"):
        if ns_filter and (ns or "").lower() != ns_filter.lower():
            continue
        out[(kind, qualified(kind, full, ns, system))] = json.loads(js)
    c.close()
    return out


def params(d):
    if d["kind"] == "function":
        return {"args": d.get("args") or [], "returns": d.get("returns") or []}
    if d["kind"] == "event":
        return {"payload": d.get("payload") or []}
    return {"fields": d.get("fields") or []}


def pkey(p):
    return p.get("Type", "?") + (f"<{p['InnerType']}>" if p.get("InnerType") else "")


def diff_param_lists(old, new, label):
    changes = []
    on = {p.get("Name"): p for p in old}
    nn = {p.get("Name"): p for p in new}
    for n in on.keys() - nn.keys():
        changes.append(f"{label}: removed `{n}`")
    for n in nn.keys() - on.keys():
        p = nn[n]
        req = "" if p.get("Nilable") else " (required)"
        changes.append(f"{label}: added `{n}: {pkey(p)}`{req}")
    for n in on.keys() & nn.keys():
        a, b = on[n], nn[n]
        if pkey(a) != pkey(b):
            changes.append(f"{label}: `{n}` type {pkey(a)} -> {pkey(b)}")
        if bool(a.get("Nilable")) != bool(b.get("Nilable")):
            changes.append(f"{label}: `{n}` nilable {bool(a.get('Nilable'))} -> {bool(b.get('Nilable'))}")
        if a.get("EnumValue", a.get("Value")) != b.get("EnumValue", b.get("Value")):
            changes.append(f"{label}: `{n}` value {a.get('EnumValue', a.get('Value'))} -> {b.get('EnumValue', b.get('Value'))}")
        for fk in FLAG_KEYS:
            if bool(a.get(fk)) != bool(b.get(fk)):
                changes.append(f"{label}: `{n}` {fk} {bool(a.get(fk))} -> {bool(b.get(fk))}")
    # positional reorder of args and returns matters for Lua call sites
    if label in ("args", "returns"):
        oo = [p.get("Name") for p in old if p.get("Name") in nn]
        no = [p.get("Name") for p in new if p.get("Name") in on]
        if oo != no:
            changes.append(f"{label}: ORDER changed {oo} -> {no}")
    return changes


def diff_entry(a, b):
    ch = []
    pa, pb = params(a), params(b)
    for k in pa:
        ch += diff_param_lists(pa[k], pb.get(k, []), k)
    for k, label in (("secret_args", "SecretArguments"), ("secret_returns", "SecretReturns"),
                     ("may_return_nothing", "MayReturnNothing"),
                     ("allow_from_insecure", "AllowFromInsecureCode")):
        if a.get(k) != b.get(k):
            ch.append(f"{label}: {a.get(k)} -> {b.get(k)}")
    return ch


def severity(line):
    l = line.lower()  # noqa: E741
    if "removed" in l or "order changed" in l or "(required)" in l or " type " in l:
        return "BREAKING"
    if "secretarguments" in l or "secretreturns" in l or "secret" in l:
        return "SECRET"
    if " value " in l and "->" in l:
        return "VALUE"
    if "nilable false -> true" in l or "mayreturnnothing: none -> true" in l:
        return "NIL-RISK"
    return "info"


def diff(old_db, new_db, ns=None) -> dict:
    old, new = load(old_db, ns), load(new_db, ns)
    removed = sorted(old.keys() - new.keys())
    added = sorted(new.keys() - old.keys())
    changed = {}
    for k in sorted(old.keys() & new.keys()):
        c = diff_entry(old[k], new[k])
        if c:
            changed[k] = c
    # rename / move detection: removed X whose bare name reappears in an added entry
    added_by_bare = defaultdict(list)
    for k in added:
        added_by_bare[(k[0], new[k]["name"])].append(k[1])
    moves = {}
    for k in removed:
        cands = added_by_bare.get((k[0], old[k]["name"]))
        if cands:
            moves[k] = cands
    moved_targets = {t for v in moves.values() for t in v}
    return {
        "removed": [f"{k[0]}:{k[1]}" for k in removed if k not in moves],
        "moved": {f"{k[0]}:{k[1]}": v for k, v in moves.items()},
        "added": [f"{k[0]}:{k[1]}" for k in added if k[1] not in moved_targets],
        "changed": {f"{k[0]}:{k[1]}": [{"change": c, "severity": severity(c)} for c in v]
                    for k, v in changed.items()},
        "_signatures": {f"{k[0]}:{k[1]}": new[k]["signature"] for k in added if k[1] not in moved_targets},
    }


def render(d: dict, old, new, ns=None) -> str:
    changed = d["changed"]
    n_break = sum(1 for v in changed.values() for c in v if c["severity"] == "BREAKING")
    n_break_entries = sum(1 for v in changed.values() if any(c["severity"] == "BREAKING" for c in v))
    n_sec = sum(1 for v in changed.values() for c in v if c["severity"] == "SECRET")
    L = ["# API diff", "",
         f"old: `{old}`  ", f"new: `{new}`" + (f"  \nnamespace: `{ns}`" if ns else ""), "",
         "| | count |", "|---|--:|",
         f"| removed | {len(d['removed'])} |", f"| moved / renamed | {len(d['moved'])} |",
         f"| added | {len(d['added'])} |", f"| changed entries | {len(changed)} |",
         f"| breaking entries | {n_break_entries} |", f"| breaking change lines | {n_break} |",
         f"| secret-flag changes | {n_sec} |", ""]

    def by_kind(keys, title, fmt):
        if not keys:
            return
        L.append(f"## {title}\n")
        groups = defaultdict(list)
        for k in keys:
            groups[k.split(":", 1)[0]].append(k)
        for kind in sorted(groups):
            L.append(f"### {kind} ({len(groups[kind])})\n")
            for k in groups[kind]:
                L.append(fmt(k))
            L.append("")

    name = lambda k: k.split(":", 1)[1]  # noqa: E731
    by_kind(d["removed"], "Removed — will break callers", lambda k: f"- `{name(k)}`")
    by_kind(list(d["moved"]), "Moved / renamed",
            lambda k: f"- `{name(k)}` -> " + ", ".join(f"`{t}`" for t in d["moved"][k]))
    if changed:
        L.append("## Changed\n")
        ranked = sorted(changed.items(), key=lambda kv: (min(SEVERITY_ORDER[c["severity"]] for c in kv[1]), name(kv[0])))
        for k, cs in ranked:
            worst = min((c["severity"] for c in cs), key=lambda s: SEVERITY_ORDER[s])
            L.append(f"- **`{name(k)}`** [{k.split(':', 1)[0]}] — {worst}")
            for c in cs:
                L.append(f"  - {c['change']}")
        L.append("")
    by_kind(d["added"], "Added", lambda k: f"- `{d['_signatures'].get(k, name(k))[:160]}`")
    return "\n".join(L)
