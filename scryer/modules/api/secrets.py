"""Secret-value flags Blizzard documents for a name, and the rule lines that go with them.

    lookup(db, names) -> {name: [entry]}
    by_flag(db, flag) -> [(full, system, kind)]
    rule_lines(flags, doc) -> [(heading, line)]

The index's `secret_flags` table (written by index_build) holds every
predicate, precondition, aspect and anchoring flag per function, event and
field; `secret_predicates` holds Blizzard's wording and failure mode for each
predicate. api_lookup prints SecretArguments and SecretReturns only; this
prints the rest.

No flags does not prove a value is never secret: check the struct with
api_lookup kind=type as well (supplemental NeverSecret notes).

EXEMPT and PLAYER_EXEMPT are readings of Blizzard's predicate wording: the
unit tokens each predicate leaves out. When Blizzard rewords a predicate, the
generated secret-values.md table shows RE-CHECK and gen_docs prints a warning:
read the new wording, then update both tables here.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from scryer.modules.api import paths

# predicate: (exempt units, Blizzard's wording the reading was taken from).
# SecretWhenLossOfControlInfoRestricted exempted "player" until 1.60.1.70009;
# from 1.60.1.70959 its wording has no unit exemption.
EXEMPT = {
    'SecretWhenUnitIdentityRestricted': (
        '`player`, `pet`, party/raid members',
        "Guarded APIs and events produce secret values when the unit isn't player-controlled or in the party/raid. For compound tokens (eg. 'boss1target'), results are secret if any unit in the chain fails this."),
    'SecretWhenUnitNameIdentityRestricted': (
        '`player`, `pet` (identity rules)',
        'Guarded APIs and events produce secret values under regular unit identity secrecy rules, except in PvP when the queried unit is a player.'),
    'SecretWhenUnitHealthMaxRestricted': (
        '`player`, `pet`, other player-controlled units',
        "Guarded APIs and events produce secret values when the unit isn't player-controlled."),
    'SecretWhenUnitPowerMaxRestricted': (
        '`player`, `pet`, other player-controlled units',
        "Guarded APIs and events produce secret values when the unit isn't player-controlled. Individual power types may be flagged as never or always secret, which takes priority."),
    'SecretWhenUnitSpellCastRestricted': (
        '`player`, `pet`',
        'Guarded APIs and events produce secret values if the unit being queried for cast information is not the player or their pet. Individual spells may be flagged as never or always secret, which takes priority.'),
    'SecretWhenUnitPossessionRestricted': (
        '`player`, `pet`',
        "Guarded APIs and events produce secret values based on aura secrecy, except for unit tokens under the player's direct control."),
}

# The literal unit tokens scan_addon treats as exempt for each predicate.
PLAYER_EXEMPT = {
    "SecretWhenUnitIdentityRestricted": {"player", "pet"},
    "SecretWhenUnitNameIdentityRestricted": {"player", "pet"},
    "SecretWhenUnitHealthMaxRestricted": {"player", "pet"},
    "SecretWhenUnitPowerMaxRestricted": {"player", "pet"},
    "SecretWhenUnitSpellCastRestricted": {"player", "pet"},
    "SecretWhenUnitPossessionRestricted": {"player", "pet"},
}

SECRET_DOC = paths.REFERENCES / "secret-values.md"


class NoSecretTables(Exception):
    pass


def _connect(db: Path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='secret_flags'").fetchone():
        c.close()
        raise NoSecretTables("this index has no secret_flags table; rebuild it: scryer api build-index")
    return c


def _preds(c):
    return {n: (t, fm, doc) for n, t, fm, doc in
            c.execute("SELECT name, type, failure_mode, doc FROM secret_predicates")}


def lookup(db: Path, names) -> dict:
    c = _connect(db)
    try:
        preds = _preds(c)
        return {n: _lookup(c, preds, n) for n in names}
    finally:
        c.close()


def _lookup(c, preds, name):
    rows = c.execute("SELECT full, system, kind, part, flag, value FROM secret_flags "
                     "WHERE full=? ORDER BY system, kind, part, flag", (name,)).fetchall()
    groups = defaultdict(list)
    for r in rows:
        groups[r[:3]].append(r)
    out = []
    for (full, system, kind), group in groups.items():
        entry = {"name": full, "system": system, "kind": kind, "flags": [], "fields": defaultdict(list)}
        for _, _, _, part, flag, value in group:
            item = {"flag": flag, "value": value}
            if flag in preds:
                item["predicate_type"], item["failure_mode"], item["doc"] = preds[flag]
            if part:
                entry["fields"][part].append(item)
            else:
                entry["flags"].append(item)
        entry["fields"] = dict(entry["fields"])
        out.append(entry)
    return out


def by_flag(db: Path, flag: str, value: str | None = None) -> list[tuple]:
    """Every (full, system, kind) carrying a flag at function/event/table level."""
    c = _connect(db)
    try:
        sql = "SELECT DISTINCT full, system, kind FROM secret_flags WHERE flag=? AND part=''"
        args = [flag]
        if value is not None:
            sql += " AND value=?"
            args.append(value)
        return c.execute(sql + " ORDER BY system, full", args).fetchall()
    finally:
        c.close()


def describe(item):
    flag, value = item["flag"], item["value"]
    text = flag if value == "true" else f"{flag} = {value}"
    if item.get("predicate_type") == "Precondition":
        text += f"  [precondition, failure: {item.get('failure_mode') or 'not given'}]"
    elif item.get("predicate_type") == "Secret":
        text += "  [secret predicate]"
    if item.get("doc"):
        text += f"\n        {item['doc']}"
    return text


def render(results: dict) -> str:
    lines = []
    for name, entries in results.items():
        if not entries:
            lines.append(f"{name}: no secret flags in this index")
            lines.append("")
            continue
        for e in entries:
            lines.append(f"{e['name']}   [{e['kind']}]   system: {e['system']}")
            for item in e["flags"]:
                lines.append("    " + describe(item))
            for part, items in e["fields"].items():
                for item in items:
                    lines.append(f"    {part}: " + describe(item))
        lines.append("")
    return "\n".join(lines) + ("\n" if lines else "")


def flags_in(results: dict) -> set[str]:
    out = set()
    for entries in results.values():
        for e in entries:
            out.update(i["flag"] for i in e["flags"])
            for items in e["fields"].values():
                out.update(i["flag"] for i in items)
    return out


def rule_lines(flags, doc: Path = SECRET_DOC, per_flag: int = 3) -> list[tuple[str, str]]:
    """(section heading, line) from secret-values.md for each flag, up to
    `per_flag` lines each. Table rows that name the flag come first."""
    try:
        text = Path(doc).read_text(encoding="utf-8")
    except OSError:
        return []
    heading, rows = "", []
    for line in text.splitlines():
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            continue
        if line.strip():
            rows.append((heading, line.strip()))
    out, seen = [], set()
    for flag in sorted(flags):
        pat = re.compile(rf"`{re.escape(flag)}`|\b{re.escape(flag)}\b")
        hits = [r for r in rows if pat.search(r[1])]
        hits.sort(key=lambda r: not r[1].startswith("|"))
        for h in hits[:per_flag]:
            if h not in seen:
                seen.add(h)
                out.append(h)
    return out
