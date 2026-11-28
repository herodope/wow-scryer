"""Regenerate the data-driven parts of the shipped references from api.db.

    write_systems(db, out)        references/systems.md
    write_secret_docs(db, doc)    the generated blocks in references/secret-values.md

secret-values.md is hand-written except for the blocks between
    <!-- BEGIN generated: exemptions -->     <!-- END generated: exemptions -->
    <!-- BEGIN generated: preconditions -->  <!-- END generated: preconditions -->
The predicate wording, failure modes and API lists come from Blizzard's docs;
the "exempt" column is secrets.EXEMPT. A predicate whose wording no longer
matches EXEMPT is shown as RE-CHECK and returned as a warning.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from scryer.modules.api.secrets import EXEMPT

PRECONDITIONS = ("RequiresComparableUnitTokens", "RequiresUnitAuraAccess", "RequiresValidUnitAuraInstance",
                 "RequiresNonSecretAura", "RequiresDeclassifiedUnitIdentity", "RequiresUnitIdentityAccess")


def write_systems(db_path: Path, out_path: Path) -> int:
    con = sqlite3.connect(db_path)
    rows = {}
    for system, ns, kind, n in con.execute("SELECT system, namespace, kind, COUNT(*) FROM api GROUP BY system, namespace, kind"):
        r = rows.setdefault(system, {"ns": "", "fn": 0, "ev": 0, "ty": 0})
        r["ns"] = r["ns"] or ns or ""
        r["fn" if kind == "function" else "ev" if kind == "event" else "ty"] += n
    con.close()
    lines = ["# Documented systems", "",
             f"{len(rows)} systems. Columns: functions / events / types.",
             "List one with api_search mode=ns <namespace-or-system>.", "",
             "| System | Namespace | fn | ev | ty |", "|---|---|--:|--:|--:|"]
    for system in sorted(rows):
        r = rows[system]
        lines.append(f"| {system} | {r['ns'] or '-'} | {r['fn']} | {r['ev']} | {r['ty']} |")
    with open(out_path, "w", encoding="ascii", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return len(rows)


def _api_names(con, flag):
    out = []
    for full, system, kind in con.execute(
            "SELECT DISTINCT full, system, kind FROM secret_flags WHERE flag=? AND part='' ORDER BY kind DESC, full",
            (flag,)):
        if kind == "function" and "." not in full and system.endswith("API") or system.startswith("FrameAPI"):
            out.append(f"`{full}` ({system})")  # widget / script object method
        elif kind == "event":
            out.append(f"event `{full}`")
        else:
            out.append(f"`{full}`")
    return ", ".join(out) or "(none in this build)"


def _cell(s):
    return (s or "").replace("|", "/").strip()


def _exemptions(con, warnings):
    L = ["| Predicate | Blizzard's wording | Exempt (read from the wording) | APIs and events |", "|---|---|---|---|"]
    for name, (exempt, wording) in EXEMPT.items():
        row = con.execute("SELECT doc FROM secret_predicates WHERE name=?", (name,)).fetchone()
        current = row[0] if row else ""
        if current != wording:
            warnings.append(f"RE-CHECK {name}: Blizzard's wording changed or the predicate is gone; "
                            "update EXEMPT and PLAYER_EXEMPT in scryer/modules/api/secrets.py")
            exempt = "**RE-CHECK: wording changed since this exemption was read**"
        L.append(f"| `{name}` | {_cell(current)} | {exempt} | {_api_names(con, name)} |")
    return L


def _preconditions(con):
    L = ["| Precondition | Failure | Blizzard's wording | APIs |", "|---|---|---|---|"]
    for name in PRECONDITIONS:
        row = con.execute("SELECT failure_mode, doc FROM secret_predicates WHERE name=?", (name,)).fetchone()
        mode, doc = (row or ("", ""))
        L.append(f"| `{name}` | {mode or '(not given)'} | {_cell(doc) or '-'} | {_api_names(con, name)} |")
    n = con.execute("SELECT COUNT(*) FROM secret_predicates WHERE type='Precondition'").fetchone()[0]
    L += ["", f"The build defines {n} preconditions in all; the rest guard non-unit systems"
              " (clubs, commentator, CVars, action slots, ...). List the APIs behind any of them"
              " with secret_check flag=<Precondition>, for example flag=RequiresClubsInitialized."]
    return L


def _replace_block(text, tag, lines):
    begin, end = f"<!-- BEGIN generated: {tag} -->", f"<!-- END generated: {tag} -->"
    block = begin + "\n" + "\n".join(lines) + "\n" + end
    pat = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.S)
    if not pat.search(text):
        raise ValueError(f"marker {begin} not found in the secret-values doc")
    return pat.sub(lambda m: block, text)


def write_secret_docs(db_path: Path, doc_path: Path) -> list[str]:
    """Rewrite the generated blocks. Returns RE-CHECK warnings."""
    con = sqlite3.connect(db_path)
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='secret_flags'").fetchone():
            raise ValueError("no secret_flags table in the index")
        warnings: list[str] = []
        text = Path(doc_path).read_text(encoding="ascii")
        text = _replace_block(text, "exemptions", _exemptions(con, warnings))
        text = _replace_block(text, "preconditions", _preconditions(con))
    finally:
        con.close()
    text.encode("ascii")
    with open(doc_path, "w", encoding="ascii", newline="\n") as fh:
        fh.write(text)
    return warnings
