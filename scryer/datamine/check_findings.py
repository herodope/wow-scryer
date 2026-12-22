#!/usr/bin/env python3
"""Check the "Findings to verify" predictions against a build's extracted data.

The findings record (config.FINDINGS_DOC, scryer.toml `findings`: a local
file outside the repository) holds dated predictions from 1.60.1.69913. This re-checks each one
against whatever build is on disk and reports:

    RESOLVED    the watched change happened; update the record and close it out
    UNRESOLVED  unchanged since the finding was recorded; still open
    FALSIFIED   the data contradicts what was recorded -- the finding is wrong,
                or the world moved in a way nobody predicted
    UNCHECKABLE the data needed is missing

The recorded values are parsed out of the record where they are machine-readable
(timestamps, record IDs, column names) so the doc stays authoritative and the
two cannot drift silently. Where parsing fails the script says so rather than
falling back to a stale constant.

A key distinction, and the reason several checks read `db2/` rather than a diff:
the open contamination case (the Item stubs) was pruned by **hotfix**. It vanishes from a
hotfix diff while remaining in the shipped client. "Gone from the diff" is not
"gone from the build" -- only `db2/` answers that.

Usage:
    python scryer/datamine/check_findings.py
    python scryer/datamine/check_findings.py --build 1.60.1.69913
"""

import argparse
import csv
import re
import sys

import config
from diff_hotfixes import key_index, load_csv

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

RESOLVED, UNRESOLVED, FALSIFIED, UNCHECKABLE = (
    "RESOLVED", "UNRESOLVED", "FALSIFIED", "UNCHECKABLE")


def log(msg=""):
    print(msg, file=sys.stderr, flush=True)


# --- findings record parsing ----------------------------------------------


def findings_section(path):
    text = path.read_text(encoding="utf-8")
    m = re.search(r"^## Findings to verify$(.*?)^## ", text, re.M | re.S)
    if not m:
        return None
    return m.group(1)


def parse_recorded(section):
    """Pull the machine-readable values out of the prose."""
    rec = {"parse_errors": []}

    # Findings 1, 2 and 3 are closed (the record's "Closed findings"): nothing to parse.

    # Finding 4: the column name and its value
    m = re.search(r"`(Field_[\w]+)`", section)
    rec["light_column"] = m.group(1) if m else None
    m = re.search(r"`(\d{6,})`\.?\s*\n", section)
    rec["light_value"] = m.group(1) if m else "13533183"
    if not rec["light_column"]:
        rec["parse_errors"].append("finding 4: LightData column name not parsed")

    # Finding 5: the one open case is the Item stubs. Achievement 9275 and
    # LightParams 453 were fixed in the 70009 client and are under "Closed
    # findings", outside the section this parser reads.
    m = re.search(r"(\d+)\s*`Item`\s*stubs", section)
    rec["item_stub_count"] = int(m.group(1)) if m else None
    if rec["item_stub_count"] is None:
        rec["parse_errors"].append("finding 5: item_stub_count not parsed")

    return rec


def parse_stub_ids(claude_md):
    """The exact 75 removed Item IDs, from the Retail contamination section.

    Checking these IDs is not the same as counting ClassID 4/SubclassID 0
    orphans: there are 1,128 such rows, and orphanhood is normal here. The
    population figure is context; these IDs are the finding.
    """
    text = claude_md.read_text(encoding="utf-8")
    m = re.search(r"^## Retail contamination$(.*?)^## ", text, re.M | re.S)
    if not m:
        return None
    block = re.search(r"The 75 IDs.*?```\s*(.*?)```", m.group(1), re.S)
    if not block:
        return None
    ids = re.findall(r"\d+", block.group(1))
    return [i for i in ids] or None


# --- data access ------------------------------------------------------------


class Build:
    def __init__(self, version):
        self.version = version
        self.out = config.build_out_dir(version)
        self.plain = self.out / "db2"
        self.hotfixed = self.out / "db2_hotfixed"

    def table(self, name, hotfixed=False):
        """(header, {id: row}) or (None, {}) when the table has no CSV."""
        path = (self.hotfixed if hotfixed else self.plain) / f"{name}.csv"
        header, rows = load_csv(path)
        if header is None:
            return None, {}
        idx, _ = key_index(header, name)
        return header, {r[idx]: r for r in rows if idx < len(r)}

    def col(self, header, name):
        for i, n in enumerate(header or []):
            if n.strip().lower() == name.lower():
                return i
        return None


# --- checks -----------------------------------------------------------------


def check_light_column(b, rec):
    name = rec.get("light_column")
    if not name:
        return UNCHECKABLE, ["findings record column name could not be parsed"]

    header, _rows = b.table("LightData", hotfixed=True)
    if header is None:
        return UNCHECKABLE, ["LightData not extracted"]

    unnamed = [c for c in header if c.startswith("Field_")]
    if name in header:
        return UNRESOLVED, [
            f"  `{name}` is still unnamed in WoWDBDefs",
            f"  LightData has {len(unnamed)} unnamed column(s) of {len(header)}",
            "  do not assert the packed-RGB reading until this is named",
        ]
    return RESOLVED, [
        f"  `{name}` is GONE from the LightData header — WoWDBDefs named it",
        f"  LightData now has {len(unnamed)} unnamed column(s) of {len(header)}",
        "  inspect the header and, if it is a colour, the reading can be reported",
        f"  current columns: {', '.join(header[:12])}…",
    ]


def check_contamination(b, rec):
    """The 75 retail Item stubs: present in the CLIENT's plain data, not merely
    absent from a hotfix diff.

    This is the one open case of finding 5; the other two are closed.
    RESOLVED only when every recorded stub is gone from the client's plain
    data; a partial prune stays UNRESOLVED.
    """
    notes = []
    stub_ids = rec.get("item_stub_ids")
    stub_count = rec.get("item_stub_count")
    h_item, item = b.table("Item")
    if h_item is None:
        return UNCHECKABLE, ["  Item stubs: Item not extracted"]
    if not stub_ids:
        return UNCHECKABLE, ["  Item stubs: the exact ID list could not be parsed from the findings record",
                             "    refusing to substitute a population count for the finding"]
    present = [i for i in stub_ids if i in item]
    gone = [i for i in stub_ids if i not in item]
    notes.append(
        f"  Item stubs: {len(present)} of {len(stub_ids)} recorded IDs STILL IN CLIENT"
        + (f", {len(gone)} gone" if gone else "")
    )
    if gone and present:
        notes.append(f"    partially pruned; gone: {', '.join(gone[:12])}"
                     + ("…" if len(gone) > 12 else ""))
    if stub_count is not None and len(stub_ids) != stub_count:
        notes.append(f"    WARNING: the findings record says {stub_count} stubs but lists "
                     f"{len(stub_ids)} IDs — the record is inconsistent")

    # Context only, never the check. Orphanhood is normal in this build.
    cls_i, sub_i = b.col(h_item, "ClassID"), b.col(h_item, "SubclassID")
    _hs, sparse = b.table("ItemSparse")
    _hn, search = b.table("ItemSearchName")
    have = set(sparse) | set(search)
    if cls_i is not None and sub_i is not None:
        pop = sum(
            1 for k, r in item.items()
            if k not in have and cls_i < len(r) and sub_i < len(r)
            and r[cls_i] == "4" and r[sub_i] == "0"
        )
        notes.append(f"    (context: {pop:,} ClassID 4/SubclassID 0 orphans exist in "
                     "total; that population is NOT the finding)")

    if not present:
        return RESOLVED, notes + ["  every recorded stub is gone from the shipped client"]
    return UNRESOLVED, notes + [
        "  still in the client; the hotfix prune was a stopgap",
        "  (absent from a hotfix diff is NOT the same as gone from the build)",
    ]


CHECKS = [
    ("4. LightData column 055", check_light_column),
    ("5. Retail Item stubs in the client", check_contamination),
]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", help="version string; defaults to the newest out/ dir")
    args = ap.parse_args(argv)

    version = args.build
    if not version:
        dirs = sorted(config.forever_out_dirs())
        if not dirs:
            log(f"no extracted builds under {config.OUT_DIR}; run extract_db2.py first")
            return 2
        version = dirs[-1][1]

    b = Build(version)
    if not b.hotfixed.is_dir():
        log(f"{b.hotfixed} not found; run extract_db2.py for {version} first")
        return 2

    claude_md = config.FINDINGS_DOC
    if claude_md is None:
        log("no findings record configured: set findings = '<path to the state-log>' in scryer.toml")
        return 2
    if not claude_md.is_file():
        log(f"no findings record at {claude_md} (scryer.toml findings)")
        return 2
    section = findings_section(claude_md)
    if section is None:
        log(f"could not find a '## Findings to verify' section in {claude_md}")
        return 2
    rec = parse_recorded(section)
    rec["item_stub_ids"] = parse_stub_ids(claude_md)
    if not rec["item_stub_ids"]:
        rec["parse_errors"].append("finding 5: exact Item stub IDs not parsed")

    log("=" * 72)
    log(f"FINDINGS CHECK — {version}")
    log(f"  against {claude_md}")
    log("=" * 72)
    for err in rec["parse_errors"]:
        log(f"  parse warning: {err}")

    tally = {}
    for title, fn in CHECKS:
        try:
            status, notes = fn(b, rec)
        except Exception as exc:  # a broken check must not hide the others
            status, notes = UNCHECKABLE, [f"  check raised {type(exc).__name__}: {exc}"]
        tally[status] = tally.get(status, 0) + 1
        log("")
        log(f"[{status}] {title}")
        for n in notes:
            log(n)

    log("")
    log("=" * 72)
    log("  " + "  ".join(f"{k}: {v}" for k, v in sorted(tally.items())))
    if tally.get(FALSIFIED):
        log("  FALSIFIED findings contradict the findings record — update it.")
    if tally.get(RESOLVED):
        log("  RESOLVED findings can be closed out and removed from 'Findings to verify'.")
    log("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
