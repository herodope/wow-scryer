"""extract_status: what <data_root>/out/ holds, and whether WTL can extract."""
from __future__ import annotations

import json

from scryer.core import datamine as dm_mod
from scryer.core import winpaths
from scryer.modules.extract import pipeline

CONTENT_PREFIX = "content_diff_"


def _manifest(path):
    try:
        return json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def build_entry(b: dm_mod.BuildDir) -> dict:
    p = b.path
    m = _manifest(p)
    totals = (m or {}).get("totals") or {}
    gt = (m or {}).get("gametables") or {}
    return {
        "version": b.version,
        "wow_db": b.wow_db,
        "db2": (p / "db2").is_dir(),
        "db2_hotfixed": b.csv,
        "files_csv": (p / "files.csv").is_file(),
        "gametables": (p / "gametables").is_dir(),
        "hotfixes_csv": (p / "hotfixes.csv").is_file(),
        "manifest": None if m is None else {
            "generated": m.get("generatedAt"), "wtl_loaded": m.get("wtlLoadedBuild"),
            "tables": totals.get("tables"), "ok": totals.get("ok"), "empty": totals.get("empty"),
            "hotfix_only": totals.get("hotfix_only"), "error": totals.get("error"),
            "hotfix_delta": totals.get("hotfix_delta"), "gametables": gt.get("count"),
        },
        "snapshots": [s.removeprefix("db2_hotfixed.snapshot-") for s in b.snapshots],
        "content_diffs_from": sorted(x.stem[len(CONTENT_PREFIX):] for x in p.glob(f"{CONTENT_PREFIX}*.json")),
    }


def status(cfg, src) -> dict:
    dm = src.dm
    dirs = dm_mod.build_dirs(dm)
    forever = [build_entry(b) for b in dirs if b.kind == "forever"]
    sod = [b.version for b in dirs if b.kind == "sod_reference"]
    beta = [b.version for b in dirs if b.kind == "beta"]
    other = [b.version for b in dirs if b.kind == "other"]
    gone = dm_mod.not_retained(dm)
    loaded, why = pipeline.wtl_state(cfg, force=False)
    flavor = cfg.client if cfg.client else winpaths.detect_client()
    cb = winpaths.client_build(flavor) if flavor else None

    pairs = []
    with_db2 = [f for f in forever if f["db2"]]
    for a, b in zip(with_db2, with_db2[1:]):
        lo, hi = dm_mod.version_key(a["version"]), dm_mod.version_key(b["version"])
        skipped = [v for v in gone if lo < dm_mod.version_key(v) < hi]
        pairs.append({"from": a["version"], "to": b["version"],
                      "content_diff": "cached" if a["version"] in b["content_diffs_from"] else "NOT MEASURED",
                      "not_retained_between": skipped})
    newest = forever[-1]["version"] if forever else None
    data = {
        "out_dir": str(dm.OUT_DIR),
        "client": cb.version if cb else None,
        "wtl": {"loaded": loaded, "state": "ok" if loaded else why},
        "forever": forever,
        "not_retained": gone,
        "sod_reference": sod,
        "beta_folders": len(beta),
        "other_folders": other,
        "consecutive_pairs": pairs,
    }
    notes, nxt = [], None
    if cb and newest and dm_mod.version_key(cb.version) > dm_mod.version_key(newest):
        nxt = (f"The client is {cb.version}, newer than the newest extraction {newest}: the user "
               "runs patch day (scryer patchday --dry-run first).")
    elif cb and newest is None:
        nxt = "No Forever build is extracted: the user runs scryer patchday."
    if loaded and cb and loaded != cb.version:
        notes.append(f"WTL serves {loaded}; the client is {cb.version}")
    notes.append("Extraction runs from the CLI (scryer extract run, scryer patchday), never as a tool.")
    return {"data": data, "notes": notes, "next_step": nxt}
