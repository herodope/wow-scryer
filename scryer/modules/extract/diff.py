"""patch_diff and hotfix_diff: the pipeline's diffs as data, no reports.

Every comparison is a pipeline function from scryer/datamine/, loaded
in-process (scryer.core.datamine.load): diff_builds.diff_table / diff_files /
diff_gametables / load_layouthashes, spell_reach.classify_changes,
diff_hotfixes.diff_table / split_pushes / summarize_pushes / attribution_for.
The hotfix-wave functions (snapshot_dir, scan_wave_tables, wave_attribution,
client_tables_moved) live here. Scryer adds build selection, caps and a
result cache.

What Scryer reads itself:
- the content-key diff: out/<to>/content_diff_<from>.json, read as a file.
  diff_builds.diff_contents would query WTL and write that file when it is
  missing or unreadable; Scryer never writes into out/, so a missing cache is
  NOT MEASURED.
- push-ID attribution: out/<build>/hotfixes.csv, which extract_db2.py writes
  from WTL's /dbc/hotfixes/list at extraction time (same rows, same order of
  fields). WTL's live list is used only when that file is missing, capped at
  the overlay's extraction. firstDetected is converted from WTL's local time
  to UTC first (see utc_detected).

A pair summary reads every CSV of both builds and both files.csv (measured
70959 -> 71139: 15 s with the files in the OS cache), so summaries are cached
as JSON in data_root/cache/extract/, keyed on the files they were computed
from.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from scryer.core import datamine as dm_mod
from scryer.modules.data import builds as builds_mod
from scryer.modules.data import db as db_mod
from scryer.modules.data.wtl import Wtl

CACHE_VERSION = 3
SCRIPT_FILES = ("diff_builds.py", "diff_hotfixes.py", "spell_reach.py")
SNAPSHOT_PREFIX = "db2_hotfixed.snapshot-"

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


class DiffError(Exception):
    """The diff cannot run: the message says what to do."""


# --- builds -----------------------------------------------------------------


def _with_db2(src) -> list[dm_mod.BuildDir]:
    return [b for b in dm_mod.forever_builds(src.dm) if (b.path / "db2").is_dir()]


def _find(src, version: str, need: str) -> dm_mod.BuildDir:
    for b in dm_mod.build_dirs(src.dm):
        if b.version == version:
            if b.kind != "forever":
                raise DiffError(f"{version} is a {b.kind} build, not Forever: Forever is only "
                                "diffed against Forever")
            if not (b.path / need).is_dir():
                raise DiffError(f"{version} has no {need}/ folder: extract it first")
            return b
    if version in dm_mod.not_retained(src.dm):
        raise DiffError(f"{version} is NOT RETAINED: captured in builds.json but never extracted "
                        "or pruned, so it cannot be diffed")
    have = ", ".join(b.version for b in _with_db2(src)) or "none"
    raise DiffError(f"no extracted Forever build {version}. Extracted: {have}")


def pick_pair(src, from_build: str = "", to_build: str = ""):
    """(from, to): defaults are the newest build with db2/ and the retained
    build just before it."""
    have = _with_db2(src)
    if to_build:
        to = _find(src, to_build, "db2")
    elif have:
        to = have[-1]
    else:
        raise DiffError(f"no Forever build with db2/ under {src.dm.OUT_DIR}: run scryer sync")
    if from_build:
        frm = _find(src, from_build, "db2")
    else:
        older = [b for b in have if dm_mod.version_key(b.version) < dm_mod.version_key(to.version)]
        if not older:
            raise DiffError(f"no retained Forever build older than {to.version} to diff against")
        frm = older[-1]
    if dm_mod.version_key(frm.version) >= dm_mod.version_key(to.version):
        raise DiffError(f"from ({frm.version}) must be older than to ({to.version})")
    return frm, to


def between_not_retained(src, frm: str, to: str) -> list[str]:
    lo, hi = dm_mod.version_key(frm), dm_mod.version_key(to)
    return [v for v in dm_mod.not_retained(src.dm) if lo < dm_mod.version_key(v) < hi]


# --- cache ------------------------------------------------------------------


def _stamp(p: Path):
    try:
        st = p.stat()
        return [p.name, st.st_size, st.st_mtime_ns]
    except OSError:
        return [p.name, None, None]


def _fingerprint(ns, paths) -> list:
    return ([_stamp(Path(p)) for p in paths] + [_stamp(ns.scripts / f) for f in SCRIPT_FILES]
            + [_stamp(Path(__file__))])


def _cache_path(cfg, name: str) -> Path | None:
    root = getattr(cfg, "data_root", None)
    return Path(root) / "cache" / "extract" / f"{name}.json" if root else None


def _cache_get(cfg, name, fp):
    p = _cache_path(cfg, name)
    if p is None or not p.is_file():
        return None
    try:
        blob = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if blob.get("version") != CACHE_VERSION or blob.get("fingerprint") != fp:
        return None
    return blob.get("data")


def _cache_put(cfg, name, fp, data) -> None:
    p = _cache_path(cfg, name)
    if p is None:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"version": CACHE_VERSION, "fingerprint": fp, "data": data}),
                       encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass        # a cache that cannot be written only costs time


# --- patch_diff -------------------------------------------------------------


def _compact(r: dict) -> dict:
    return {
        "table": r["table"], "only_in": r["only_in"], "key_column": r["key_column"],
        "rows_old": r["rows_old"], "rows_new": r["rows_new"],
        "added": len(r["added"]), "removed": len(r["removed"]), "changed": len(r["changed"]),
        "schema_changed": r["schema_changed"], "schema_reasons": r["schema_reasons"],
        "data_identical": r["data_identical"], "fields_comparable": r["fields_comparable"],
        "rows_comparable": r["rows_comparable"],
        "columns_added": r["columns_added"], "columns_removed": r["columns_removed"],
    }


def _files_compact(fd: dict) -> dict:
    if "unavailable" in fd:
        return {"status": "NOT MEASURED", "reason": fd["unavailable"]}
    new, old = fd["new_map"], fd["old_map"]
    unk = fd["enc_new"].get("EncryptedUnknownKey", 0) - fd["enc_old"].get("EncryptedUnknownKey", 0)
    return {
        "status": "measured", "old_total": fd["old_total"], "new_total": fd["new_total"],
        "added": [[k, new[k][0], new[k][2]] for k in fd["added"]],
        "removed": [[k, old[k][0], old[k][2]] for k in fd["removed"]],
        "retyped": [[k, a, b, new[k][0]] for k, a, b in sorted(fd["retyped"], key=lambda x: int(x[0]) if x[0].isdigit() else 0)],
        "renamed": [[k, a, b] for k, a, b in sorted(fd["renamed"], key=lambda x: int(x[0]) if x[0].isdigit() else 0)],
        "encryption_old": fd["enc_old"], "encryption_new": fd["enc_new"],
        "unknown_key_delta": unk,
    }


def contents(ns, frm: str, to: str) -> dict:
    """The cached content-key diff, read as a file; never measured here."""
    path = ns.diff_builds.content_cache_path(frm, to)
    if not path.is_file():
        return {"status": "NOT MEASURED",
                "reason": f"no {path.name} in out/{to}/: the content-key diff needs WTL with both "
                          f"builds available. Measure it with: scryer extract run content-diff "
                          f"--from {frm} --to {to}"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"status": "NOT MEASURED", "reason": f"{path} unreadable ({exc}); re-measure it with "
                                                     f"scryer extract run content-diff --from {frm} --to {to}"}
    data["status"] = "cached"
    data["path"] = str(path)
    return data


def pair_summary(cfg, src, frm: dm_mod.BuildDir, to: dm_mod.BuildDir, *, refresh: bool = False) -> dict:
    """Everything patch_diff summarises for one pair, cached."""
    ns = dm_mod.load(src.cfg)
    fp = _fingerprint(ns, [frm.path / "manifest.json", to.path / "manifest.json",
                           frm.path / "files.csv", to.path / "files.csv", frm.path / "wow.db",
                           to.path / "wow.db", frm.path / "gametables", to.path / "gametables",
                           ns.diff_builds.content_cache_path(frm.version, to.version)])
    name = f"patch_{frm.version}_{to.version}"
    if not refresh:
        hit = _cache_get(cfg, name, fp)
        if hit is not None:
            hit["cache"] = "hit"
            return hit
    db = ns.diff_builds
    old_dir, new_dir = frm.path / "db2", to.path / "db2"
    lh_old, lh_new = db.load_layouthashes(frm.version), db.load_layouthashes(to.version)
    tables = sorted({p.stem for p in old_dir.glob("*.csv")} | {p.stem for p in new_dir.glob("*.csv")})
    results, unchanged = [], 0
    for t in tables:
        r = db.diff_table(t, old_dir, new_dir, 0, lh_old.get(t), lh_new.get(t))
        if r is None:
            unchanged += 1
            continue
        # diff_builds.main: a schema change is never collapsed into "unchanged".
        if r["magnitude"] == 0 and not r["only_in"] and not r["schema_changed"]:
            unchanged += 1
            continue
        results.append(r)
    sc = ns.spell_reach.classify_changes(results, frm.version, to.version)
    compact = [_compact(r) for r in results]
    del results
    spells = {"status": "measured" if sc["status"] == "ok" else "NOT MEASURED",
              "reason": sc.get("reason"), "total": sc.get("total", 0),
              "old_status": sc.get("old_status"), "old_reason": sc.get("old_reason"),
              "groups": sc.get("groups", {}) if sc["status"] == "ok" else {}}
    fd = _files_compact(db.diff_files(old_dir, new_dir))
    gt = db.diff_gametables(old_dir, new_dir)
    data = {
        "from": frm.version, "to": to.version,
        "computed_at": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "tables_total": len(tables), "unchanged": unchanged, "layouthashes": bool(lh_old and lh_new),
        "tables": compact, "spells": spells, "files": fd,
        "gametables": gt if gt is not None else {"status": "NOT EXTRACTED",
                                                 "reason": "no gametables/ for one or both builds: "
                                                           "scryer extract run extract_gametables"},
    }
    _cache_put(cfg, name, fp, data)
    data["cache"] = "computed"
    return data


def table_detail(src, frm, to, table: str, limit: int) -> dict:
    """Row-level output for one table: added, removed, changed with deltas."""
    if not db_mod.valid_name(table):
        return {"table": table, "status": "invalid name", "note": "a table name is letters, digits and _"}
    ns = dm_mod.load(src.cfg)
    db = ns.diff_builds
    old_dir, new_dir = frm.path / "db2", to.path / "db2"
    if not (old_dir / f"{table}.csv").is_file() and not (new_dir / f"{table}.csv").is_file():
        return {"table": table, "status": "absent",
                "note": "no CSV in either build: the table ships empty in both, or the name is wrong"}
    lh_old, lh_new = db.load_layouthashes(frm.version), db.load_layouthashes(to.version)
    # max_field_rows applies in set order, before diff_table sorts the rows:
    # compute deltas for every changed row, then cut the sorted list.
    r = db.diff_table(table, old_dir, new_dir, sys.maxsize, lh_old.get(table), lh_new.get(table))
    if r is None:
        return {"table": table, "status": "unchanged", "note": "byte-identical with an unchanged layout"}
    header = r["header"] or []

    def fields(row):
        return {h: v for h, v in zip(header, row) if v not in ("", "0")}

    out = _compact(r)
    out["status"] = "changed" if r["magnitude"] or r["only_in"] or r["schema_changed"] else "unchanged"
    out["added_rows"] = [{"id": k, "fields": fields(r["new_rows"][k])} for k in r["added"][:limit]]
    out["removed_rows"] = [{"id": k, "fields": fields(r["old_rows"][k])} for k in r["removed"][:limit]]
    out["changed_rows"] = [{"id": k, "deltas": [list(d) for d in deltas]}
                           for k, deltas in r["changed"][:limit]]
    out["truncated"] = any(len(r[x]) > limit for x in ("added", "removed", "changed"))
    return out


# --- hotfix_diff ------------------------------------------------------------


def _find_hot(src, build: str) -> dm_mod.BuildDir:
    if build:
        return _find(src, build, "db2_hotfixed")
    have = [b for b in dm_mod.forever_builds(src.dm) if b.csv and (b.path / "db2").is_dir()]
    if not have:
        raise DiffError(f"no Forever build with db2/ and db2_hotfixed/ under {src.dm.OUT_DIR}")
    return have[-1]


def utc_detected(value: str) -> str:
    """WTL's firstDetected as UTC 'YYYY-MM-DD HH:MM:SS'.

    WTL writes it with DateTime.Now, local time on the machine running WTL
    (source-read: HotfixManager.cs). Read as UTC, a local value west of UTC
    lands hours early against the snapshot folder's UTC time. Converted here,
    with this machine's time zone rules for that date, before any comparison.
    """
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return value


def _index(rows, until: datetime | None = None):
    """((table_lower, record_id) -> [(push, status, firstDetected UTC)], rows), the
    shape diff_hotfixes.fetch_hotfixes returns. `until` drops records first seen
    after that time (they cannot be in an overlay extracted before it)."""
    index, n = defaultdict(list), 0
    for r in rows:
        try:
            key, entry = (r[1].lower(), int(r[2])), (int(r[0]), int(r[4]), utc_detected(r[5]))
        except (ValueError, IndexError):
            continue
        if until is not None:
            try:
                if datetime.fromisoformat(entry[2]).replace(tzinfo=timezone.utc) > until:
                    continue
            except ValueError:
                pass
        index[key].append(entry)
        n += 1
    return index, n


def hotfix_index(b: dm_mod.BuildDir):
    """The index from out/<b>/hotfixes.csv (WTL's list at extraction), or None."""
    path = b.path / "hotfixes.csv"
    if not path.is_file():
        return None
    with open(path, encoding="utf-8", newline="") as fh:
        rd = csv.reader(fh)
        next(rd, None)
        return _index(list(rd))


def _attribution(ns, b, wtl_up: bool):
    """(index, rows, source)."""
    got = hotfix_index(b)
    if got is not None:
        return got[0], got[1], f"out/{b.version}/hotfixes.csv (WTL's hotfix list at extraction)"
    if wtl_up:
        # The live list is cumulative: cap it at the overlay's extraction.
        until = datetime.fromtimestamp((b.path / "db2_hotfixed").stat().st_mtime, timezone.utc)
        st, body = Wtl(getattr(ns.config, "WTL_URL", "http://localhost:5080")).get(
            "/dbc/hotfixes/list", {"draw": 1, "start": 0, "length": 1_000_000}, timeout=600)
        try:
            rows = json.loads(body).get("data", []) if st == 200 else []
        except (TypeError, ValueError):
            rows = []
        if rows:
            index, n = _index(rows, until)
            return index, n, (f"WTL /dbc/hotfixes/list (live), records first seen up to the overlay's "
                              f"extraction {until.strftime('%Y-%m-%d %H:%M:%S')} UTC")
    return {}, 0, None


def snapshot_dir(b: dm_mod.BuildDir, since: str) -> Path:
    """A previous hotfix overlay of build `b`: a snapshot folder name
    (db2_hotfixed.snapshot-20260919) or its date suffix (20260919), always
    inside out/<build>/. A missing folder is an error, never the overlay
    diffed against itself."""
    if any(c in since for c in "/\\:") or since in (".", "..") or ".." in since:
        raise DiffError(f"since is a snapshot name or date, not a path: {since!r}")
    for cand in (b.path / since, b.path / f"{SNAPSHOT_PREFIX}{since}"):
        if cand.is_dir() and cand.name.startswith(SNAPSHOT_PREFIX):
            return cand
    raise DiffError(f"no snapshot {since!r} in out/{b.version}/. Available: "
                    f"{', '.join(x.removeprefix(SNAPSHOT_PREFIX) for x in b.snapshots) or 'none'}"
                    "; a retained build's version also works (its live overlay)")


def scan_wave_tables(ns, baseline_dir: Path, hot_dir: Path) -> dict:
    """Tables whose overlay data differs between two overlays.

    Scans every CSV rather than trusting the hotfix list to name the affected
    tables. Measured 2026-09-21: the list reported new records in 19 tables
    while only 8 tables' exported rows moved, and it named 5 BroadcastText
    records against 11 rows that appeared.
    """
    names = sorted({p.stem for p in baseline_dir.glob("*.csv")} | {p.stem for p in hot_dir.glob("*.csv")})
    results = {}
    for t in names:
        res = ns.diff_hotfixes.diff_table(t, baseline_dir, hot_dir)
        if res["magnitude"]:
            results[t] = res
    return results


def wave_attribution(ns, baseline: Path, until: datetime, results: dict, index: dict, total: int,
                     manifest_tables=None) -> dict | None:
    """Which hotfix pushes were first seen after the baseline was taken and
    by the time the overlay was extracted.

    The window is (baseline folder mtime, `until`], both UTC; `index` holds
    UTC firstDetected values (see utc_detected). firstDetected is when WTL
    first SAW a record, not when Blizzard pushed it, so the window is "new to
    us since the baseline": an upper bound on push time. None without an index.
    """
    cutoff = datetime.fromtimestamp(baseline.stat().st_mtime, timezone.utc)
    if not index:
        return None
    synthetic_base = ns.diff_hotfixes.SYNTHETIC_PUSH_BASE
    fresh = []          # (table, record_id, push, status, detected)
    for (table, record_id), entries in index.items():
        for push, status, detected in entries:
            try:
                seen = datetime.fromisoformat(detected).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if cutoff < seen <= until:
                fresh.append((table, record_id, push, status, detected))

    pushes, synthetic = {}, {}
    for table, record_id, push, status, detected in fresh:
        if push == synthetic_base + record_id:
            synthetic[table] = synthetic.get(table, 0) + 1
            continue
        p = pushes.setdefault(push, {"push": push, "records": [], "detected": detected, "tables": set()})
        p["records"].append((table, record_id, status))
        p["tables"].add(table)
        p["detected"] = min(p["detected"], detected)
    for p in pushes.values():
        p["records"].sort()
        p["tables"] = sorted(p["tables"])

    # The index keys on tableName.lower(): recover the real casing from the
    # diff, else from the manifest (a listed table need not have moved rows).
    proper = {t.lower(): t for t in (manifest_tables or {})}
    proper.update({t.lower(): t for t in results})

    listed = {t for t, _r, _p, _s, _d in fresh}
    moved = {t.lower() for t in results}
    listed_records = {(t, r) for t, r, _p, _s, _d in fresh}

    # Rows that moved with no listed record: a table can be listed and still
    # carry unlisted rows.
    unexplained = []
    for table, res in sorted(results.items()):
        touched = [(k, "added") for k in res["added"]] + [(k, "removed") for k in res["removed"]]
        touched += [(k, "changed") for k, _d in res["changed"]]
        for key, how in touched:
            try:
                rid = int(key)
            except ValueError:
                continue
            if (table.lower(), rid) not in listed_records:
                unexplained.append((table, rid, how))
    unexplained.sort()

    # Status mix of listed tables whose rows did not move: measured, not
    # assumed to be "all invalidated".
    quiet = {}
    for table, _record_id, _push, status, _detected in fresh:
        if table in listed - moved:
            q = quiet.setdefault(table, {"valid": 0, "invalidated": 0})
            q["valid" if status == 1 else "invalidated"] += 1

    return {
        "proper": proper, "cutoff": cutoff, "until": until, "records": len(fresh),
        "hotfix_total": total,
        "pushes": sorted(pushes.values(), key=lambda p: p["push"]),
        "synthetic": dict(sorted(synthetic.items())), "synthetic_total": sum(synthetic.values()),
        "listed_tables": sorted(listed), "listed_not_moved": sorted(listed - moved),
        "moved_not_listed": sorted(proper.get(t, t) for t in moved - listed),
        "quiet": dict(sorted(quiet.items())), "unexplained": unexplained,
        "windows": sorted({d[:16] for _t, _r, _p, _s, d in fresh}),
    }


def client_tables_moved(baseline: Path, b: dm_mod.BuildDir) -> int:
    """Shipped tables that differ between the baseline's build and `b`: 0 for
    a snapshot of the same build. Data rows only: a WoWDBDefs column rename
    rewrites the header line of an unchanged table."""
    if baseline.name != "db2_hotfixed" or baseline.parent.name == b.version:
        return 0
    before, after = baseline.parent / "db2", b.path / "db2"

    def digests(d):
        return {p.name: hashlib.sha256(p.read_bytes().partition(b"\n")[2]).hexdigest()
                for p in d.glob("*.csv")}

    x, y = digests(before), digests(after)
    return sum(1 for k in x.keys() | y.keys() if x.get(k) != y.get(k))


def _baseline(src, b: dm_mod.BuildDir, since: str) -> Path:
    """A snapshot name, its date suffix, or a retained build's version (that
    build's live overlay). Never a path: snapshot_dir looks only in out/<build>/."""
    for x in dm_mod.build_dirs(src.dm):
        if x.version == since and x.version != b.version:
            if x.kind != "forever" or not x.csv:
                raise DiffError(f"{since} has no Forever db2_hotfixed/ to use as a baseline")
            return x.path / "db2_hotfixed"
    return snapshot_dir(b, since)


def _wave_compact(w) -> dict | None:
    if w is None:
        return None
    return {
        "cutoff": w["cutoff"].isoformat(), "until": w["until"].isoformat(),
        "records": w["records"], "hotfix_total": w["hotfix_total"],
        "pushes": [{"push": p["push"], "detected": p["detected"], "tables": p["tables"],
                    "records": len(p["records"]),
                    "statuses": sorted({s for _t, _r, s in p["records"]})} for p in w["pushes"]],
        "synthetic": w["synthetic"], "synthetic_total": w["synthetic_total"],
        "listed_tables": w["listed_tables"], "listed_not_moved": w["listed_not_moved"],
        "moved_not_listed": w["moved_not_listed"], "quiet": w["quiet"],
        "unexplained": [list(x) for x in w["unexplained"]], "windows": w["windows"],
    }


def _hot_compact(ns, r, index) -> dict:
    keys = list(r["added"]) + list(r["removed"]) + [k for k, _ in r["changed"]]
    real, bulk = set(), 0
    for k in keys:
        rp, synthetic = ns.diff_hotfixes.split_pushes(index, r["table"], k)
        real.update(p for p, _s in rp)
        if synthetic and not rp:
            bulk += 1
    return {
        "table": r["table"], "key_column": r["key_column"],
        "rows_before": r["rows_plain"], "rows_after": r["rows_hotfixed"],
        "added": len(r["added"]), "removed": len(r["removed"]), "changed": len(r["changed"]),
        "before_missing": r["plain_missing"], "header_mismatch": r["header_mismatch"],
        "fields_comparable": r["fields_comparable"],
        "pushes": ns.diff_hotfixes.summarize_pushes(index, r["table"], keys) if index else None,
        "real_pushes": sorted(real), "bulk_records": bulk,
    }


def hotfix_summary(cfg, src, b: dm_mod.BuildDir, since: str = "", *, wtl_up: bool = False,
                   refresh: bool = False) -> dict:
    ns = dm_mod.load(src.cfg)
    hot_dir, plain_dir = b.path / "db2_hotfixed", b.path / "db2"
    baseline = _baseline(src, b, since) if since else None
    fp_paths = [b.path / "manifest.json", b.path / "hotfixes.csv"]
    if baseline is not None:
        fp_paths += [baseline, baseline.parent / "manifest.json"]
    fp = _fingerprint(ns, fp_paths)
    tag = "" if baseline is None else "_since_" + (baseline.parent.name if baseline.name == "db2_hotfixed"
                                                   else baseline.name.removeprefix("db2_hotfixed.snapshot-"))
    name = f"hotfix_{b.version}{tag}"
    if not refresh:
        hit = _cache_get(cfg, name, fp)
        if hit is not None and (hit.get("attribution_source") or not wtl_up):
            hit["cache"] = "hit"
            return hit
    manifest = builds_mod.manifest(b)
    index, hrows, asrc = _attribution(ns, b, wtl_up)
    if baseline is None:
        tables = [k for k, v in (manifest.get("tables") or {}).items() if v.get("hotfix_delta")]
        selected = "manifest hotfix_delta flags"
        if not tables:
            tables = sorted({p.stem for p in hot_dir.glob("*.csv")} | {p.stem for p in plain_dir.glob("*.csv")})
            selected = "every CSV (manifest has no hotfix_delta flags)"
        results = {}
        for t in tables:
            r = ns.diff_hotfixes.diff_table(t, plain_dir, hot_dir)
            if r["magnitude"]:
                results[t] = r
        wave, moved = None, None
    else:
        results = scan_wave_tables(ns, baseline, hot_dir)
        selected = "every CSV in both overlays"
        wave = None
        if asrc:
            until = datetime.fromtimestamp(hot_dir.stat().st_mtime, timezone.utc)
            wave = wave_attribution(ns, baseline, until, results, index, hrows,
                                    manifest.get("tables") or {})
        moved = client_tables_moved(baseline, b)
    compact = sorted((_hot_compact(ns, r, index) for r in results.values()),
                     key=lambda x: (-(x["added"] + x["removed"] + x["changed"]), x["table"]))
    real = set()
    bulk = 0
    for c in compact:
        real.update(c["real_pushes"])
        bulk += c["bulk_records"]
    data = {
        "build": b.version, "mode": "wave" if baseline is not None else "overlay",
        "baseline": str(baseline) if baseline is not None else None,
        "baseline_name": (baseline.parent.name if baseline is not None and baseline.name == "db2_hotfixed"
                          else baseline.name if baseline is not None else None),
        "tables_selected_by": selected, "client_tables_moved": moved,
        "computed_at": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "attribution_source": asrc, "hotfix_records": hrows,
        "distinct_real_pushes": len(real), "bulk_records": bulk,
        "tables": compact, "wave": _wave_compact(wave),
    }
    _cache_put(cfg, name, fp, data)
    data["cache"] = "computed"
    return data


def hotfix_table_detail(src, b, since: str, table: str, limit: int, wtl_up: bool = False) -> dict:
    if not db_mod.valid_name(table):
        return {"table": table, "status": "invalid name", "note": "a table name is letters, digits and _"}
    ns = dm_mod.load(src.cfg)
    baseline = _baseline(src, b, since) if since else b.path / "db2"
    hot_dir = b.path / "db2_hotfixed"
    if not (baseline / f"{table}.csv").is_file() and not (hot_dir / f"{table}.csv").is_file():
        return {"table": table, "status": "absent", "note": "no CSV on either side"}
    r = ns.diff_hotfixes.diff_table(table, baseline, hot_dir)
    index, _rows, asrc = _attribution(ns, b, wtl_up)
    header = r["header"] or []

    def fields(row):
        return {h: v for h, v in zip(header, row) if v not in ("", "0")}

    def push(k):
        return ns.diff_hotfixes.attribution_for(index, table, k) or None if index else None

    out = _hot_compact(ns, r, index)
    out["status"] = "changed" if r["magnitude"] else "unchanged"
    out["attribution_source"] = asrc
    out["added_rows"] = [{"id": k, "push": push(k), "fields": fields(r["hot_rows"][k])}
                         for k in r["added"][:limit]]
    out["removed_rows"] = [{"id": k, "push": push(k), "fields": fields(r["plain_rows"][k])}
                           for k in r["removed"][:limit]]
    out["changed_rows"] = [{"id": k, "push": push(k), "deltas": [list(d) for d in deltas]}
                           for k, deltas in r["changed"][:limit]]
    out["truncated"] = any(len(r[x]) > limit for x in ("added", "removed", "changed"))
    return out
