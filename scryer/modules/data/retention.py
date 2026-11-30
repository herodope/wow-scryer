"""Build retention as a plan: what `scryer prune` would keep and remove.

- the `keep` newest Forever builds (default 3) keep their full out/<build>/
- older Forever builds keep their CSVs, manifest.json and hotfix snapshots,
  and drop wow.db (rebuildable from the CSVs with build_db.py)
- beta builds (out/wow_classic_beta-*) are dropped entirely
- the newest SoD reference build (SOD_REFERENCE_VERSION_PATTERN, ^1\\.15\\.)
  is always kept: sod_tags reads it
- anything else in out/ (older SoD reference builds, other folders, loose
  files) is outside the plan and is kept

This module only plans. It removes nothing; prune prints the plan.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from scryer.core import datamine as dm_mod

DEFAULT_KEEP = 3


def size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


@dataclass
class Item:
    build: str
    kind: str
    action: str              # keep | drop wow.db | drop folder | keep (outside plan)
    remove: list[str] = field(default_factory=list)
    bytes: int = 0
    reason: str = ""


def plan(dm, keep: int = DEFAULT_KEEP, measure: bool = True) -> list[Item]:
    if keep < 1:
        raise ValueError("keep must be at least 1")
    dirs = dm_mod.build_dirs(dm)
    forever = [b for b in dirs if b.kind == "forever"]
    sod = [b for b in dirs if b.kind == "sod_reference"]
    newest_sod = sod[-1].version if sod else None
    full = {b.version for b in forever[-keep:]}
    items = []
    for b in dirs:
        if b.kind == "forever":
            if b.version in full:
                items.append(Item(b.version, b.kind, "keep", reason=f"one of the {keep} newest Forever builds"))
            elif b.wow_db:
                p = b.path / "wow.db"
                items.append(Item(b.version, b.kind, "drop wow.db", [str(p)], size_of(p) if measure else 0,
                                  "older Forever build: keeps CSVs and manifest.json"))
            else:
                items.append(Item(b.version, b.kind, "keep", reason="older Forever build, already CSVs only"))
        elif b.kind == "beta":
            items.append(Item(b.version, b.kind, "drop folder", [str(b.path)],
                              size_of(b.path) if measure else 0, "beta build (not retained)"))
        elif b.kind == "sod_reference" and b.version == newest_sod:
            items.append(Item(b.version, b.kind, "keep", reason="newest SoD reference build: sod_tags reads it"))
        else:
            items.append(Item(b.version, b.kind, "keep (outside plan)",
                              reason="not a Forever, beta or newest SoD reference build"))
    return items


def render(items: list[Item], keep: int) -> str:
    def gb(n):
        return f"{n / 2**30:.2f} GB" if n >= 2**30 else f"{n / 2**20:.0f} MB"
    lines = [f"Retention plan (keep {keep} newest Forever builds in full). DRY RUN: nothing is removed.", ""]
    w = max((len(i.build) for i in items), default=10)
    for i in items:
        size = f"  {gb(i.bytes):>9}" if i.remove else " " * 11
        lines.append(f"  {i.action:<18}{size}  {i.build:<{w}}  {i.reason}")
    total = sum(i.bytes for i in items)
    n = sum(len(i.remove) for i in items)
    lines += ["", f"Would remove {n} path(s), {gb(total)}. Nothing was removed: this version of "
                  "prune only prints the plan."]
    return "\n".join(lines)
