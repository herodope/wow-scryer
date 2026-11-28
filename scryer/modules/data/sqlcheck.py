"""SQL shape check and the query rules a statement touches.

The shape check is about predictable behaviour, not safety: mode=ro in db.py
is the guarantee. It keeps one statement per call, accepts only SELECT and
WITH, and refuses an unbounded query over a large table.

`triggers()` names the wow-query rules (conventions.py) that apply to a
statement, its error or its result, so the tool can return those rules with
the rows instead of the whole rule set.
"""
from __future__ import annotations

import re

BIG_TABLE = 10_000

_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
_STRING = re.compile(r"'(?:[^']|'')*'")
_TABLES = re.compile(r'\b(?:FROM|JOIN)\s+"?([A-Za-z_][A-Za-z0-9_]*)"?', re.I)
_LIMIT = re.compile(r"\bLIMIT\b", re.I)
_WHERE = re.compile(r"\bWHERE\b", re.I)
_AGG_ONLY = re.compile(r"^\s*SELECT\s+(?:COUNT|SUM|AVG|MIN|MAX|TOTAL)\s*\(", re.I)
_GROUP_BY = re.compile(r"\bGROUP\s+BY\b", re.I)
_SUFFIXED = re.compile(r"\b([A-Za-z][A-Za-z0-9]*?)_(\d+)\b")


def clean(sql: str) -> str:
    return _COMMENT.sub(" ", sql or "").strip().rstrip(";").strip()


def referenced(body: str, known: set[str] | None = None) -> list[str]:
    """Tables named after FROM/JOIN (string literals ignored), in order."""
    seen = []
    for t in _TABLES.findall(_STRING.sub("''", body)):
        if t not in seen and (known is None or t in known):
            seen.append(t)
    return seen


def check(sql: str, counts: dict[str, int] | None = None) -> tuple[str | None, str | None]:
    """(cleaned_sql, error)."""
    body = clean(sql)
    if not body:
        return None, "empty query"
    if ";" in _STRING.sub("''", body):
        return None, "one statement per call; split them into separate calls"
    if not re.match(r"^(SELECT|WITH)\b", body, re.I):
        return None, (f"only SELECT (or WITH ... SELECT) is accepted; this starts with "
                      f"{body.split()[0][:24]!r}. The database is open read-only, so a write "
                      "would fail regardless.")
    counts = counts or {}
    big = sorted((t, counts[t]) for t in referenced(body) if counts.get(t, 0) > BIG_TABLE)
    # Unbounded = no LIMIT and no WHERE. A WHERE does not promise a small
    # result, but the row cap bounds the reply either way.
    if big and not _LIMIT.search(body) and not _WHERE.search(body):
        if not (_AGG_ONLY.match(body) and not _GROUP_BY.search(body)):
            listed = ", ".join(f"{t} ({n:,} rows)" for t, n in big)
            return None, (f"refusing an unbounded query over {listed}. Add a LIMIT, narrow it "
                          "with WHERE, or use an aggregate such as SELECT COUNT(*).")
    return body, None


SPELL_TABLES = {"spellname", "spell", "spelleffect", "skilllineability", "spellmisc", "spelllevels"}
ITEM_TABLES = {"item", "itemsparse", "itemsearchname", "plain_itemsparse", "plain_itemsearchname"}
WORLD_TABLES = {"questv2", "creature", "areatable", "map"}
LIGHT_TABLES = {"light", "lightparams", "lightdata"}


def triggers(body: str, tables: list[str], *, error: str | None = None, rows: int | None = None,
             columns_of=None) -> list[tuple[str, str]]:
    """[(section id, why it applies)]. `columns_of(table)` lists a table's
    wow.db columns; it lets the array-suffix rule see what exists."""
    low = {t.lower() for t in tables}
    text = _STRING.sub("''", body)
    out: list[tuple[str, str]] = []

    def add(sid, why):
        if all(s != sid for s, _ in out):
            out.append((sid, why))

    if error and "no such table" in error:
        add("rule7", "the table is not in this build: a 204-empty DB2 has no table at all; "
                     "that is a valid answer, not a failed extraction")
    if error and "no such column" in error and columns_of:
        col = error.split("no such column:", 1)[-1].strip().split(".")[-1]
        for t in tables:
            sfx = [c for c in columns_of(t) if re.fullmatch(rf"{re.escape(col)}_\d+", c, re.I)]
            if sfx:
                add("rule2", f"{t}.{col} is an array column stored as {', '.join(sfx)}: "
                             "cover every suffix (or json_each over them)")
    if any(t.startswith(("plain_", "gt_")) for t in low):
        add("prefixes", "the query reads plain_ (as shipped) or gt_ (GameTable) tables")
    if "sqlite_master" in text.lower() or "pragma_table_info" in text.lower():
        add("rule1", "scanning columns for a value finds numeric collisions; use data_schema "
                     "relations instead")
    if columns_of:
        used = {(b, int(n)) for b, n in _SUFFIXED.findall(text)}
        for t in tables:
            cols = columns_of(t)
            bases = {}
            for c in cols:
                m = re.fullmatch(r"(.+)_(\d+)", c)
                if m:
                    bases.setdefault(m.group(1), set()).add(int(m.group(2)))
            for base, idx in bases.items():
                hit = {n for b, n in used if b == base}
                if hit and hit != idx and "json_each" not in text.lower() and len(idx) > 1:
                    add("rule2", f"{t}.{base} has suffixes _{min(idx)}.._{max(idx)}; the query "
                                 f"names only {', '.join(f'_{n}' for n in sorted(hit))}")
    if "spelleffect" in low and "effectindex" not in text.lower():
        add("join:spells", "SpellEffect has one row per EffectIndex: constrain it or aggregate")
    if low & SPELL_TABLES and not low & {"sod_tags", "spell_reach"}:
        add("rule9", "spell rows include Season of Discovery content and unreachable spells: join "
                     "sod_tags and spell_reach before calling a spell live or player-facing")
    if low & ITEM_TABLES:
        add("rule8", "for one item, data_resolve kind=item routes hotfix-only rows correctly; "
                     "many Item rows have no ItemSparse row and that is normal")
    if re.search(r"LEFT\s+JOIN", text, re.I) and re.search(r"IS\s+NULL", text, re.I) \
            or re.search(r"NOT\s+(?:IN\s*\(\s*SELECT|EXISTS)", text, re.I):
        add("rule6", "an absence pattern: compute how many rows look this way in total before "
                     "calling it a signal")
    if low & WORLD_TABLES:
        add("join:creatures", "QuestV2 has no name column in this build; Creature, AreaTable and "
                              "Map join paths")
    if low & LIGHT_TABLES:
        add("join:lighting", "Light -> LightParams via LightParamsID_0.._7")
    if rows == 0 and not error:
        add("rule7", "0 rows is often the real answer in this build")
    return out
