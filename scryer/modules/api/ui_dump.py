"""The client's own UI files, fetched through WTL; Gethe's wow-ui-source as fallback.

    dump(files_csv, out_root, build, wtl_url) -> DumpResult
    gethe_tree(clone_dir) -> (tree, build or None, commit)

dump() takes every Interface/AddOns/Blizzard_* path in the build's files.csv
(written by the pipeline's inventory.py) and fetches each one with
/casc/fdid?fileDataID=<id>&build=<version>, 8 at a time, into
<out_root>/Interface/AddOns/... It does not use /casc/zip/fdids, whose entries
are named by basename and collide. Files land in <out_root>.partial first;
the folder is renamed to <out_root> only when every file arrived, so an
existing <out_root> is always a complete dump. dump.json beside the files
records the build, the counts and the files that failed.

WTL must be running (Scryer never starts it). `build=` reaches a build WTL
has not loaded, so the loaded build does not have to match.

Paths come from the community listfile, so a path with an empty, `.` or `..`
segment or a `:` (a drive or an NTFS stream) is skipped, never written, and
listed under `skipped` in dump.json; skipped files do not make a dump
incomplete. None of the client's own UI paths has one (measured on
1.60.1.71139: 4,493 paths, 0 skipped).
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

PREFIX = "interface/addons/blizzard_"
DOCS_DIR = "Blizzard_APIDocumentationGenerated"
CONCURRENCY = 8
TIMEOUT = 60
MANIFEST = "dump.json"


@dataclass
class DumpResult:
    build: str
    root: Path
    expected: int
    written: int = 0
    failed: list = field(default_factory=list)    # [(fdid, path, reason)]
    collisions: list = field(default_factory=list)
    skipped: list = field(default_factory=list)   # [(fdid, path)]: unsafe paths, never written

    @property
    def complete(self) -> bool:
        return self.expected > 0 and self.written == self.expected and not self.failed


def unsafe_path(p: str) -> bool:
    """True when a listfile path could land outside the dump folder."""
    return any(s in ("", ".", "..") or ":" in s for s in p.split("/"))


def ui_paths(files_csv: Path, skipped: list | None = None) -> list[tuple[int, str]]:
    """(fdid, path) of every Interface/AddOns/Blizzard_* file in files.csv.
    Unsafe paths (unsafe_path) are left out and appended to `skipped`."""
    out = []
    with open(files_csv, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            p = row.get("path") or ""
            if p.lower().startswith(PREFIX):
                item = (int(row["fdid"]), p.replace("\\", "/"))
                if unsafe_path(item[1]):
                    if skipped is not None:
                        skipped.append(item)
                    continue
                out.append(item)
    return sorted(out, key=lambda x: x[1].lower())


def wtl_up(wtl_url: str, timeout: float = 3.0) -> str | None:
    """The build WTL has loaded, or None when it is not reachable."""
    try:
        with urllib.request.urlopen(wtl_url.rstrip("/") + "/casc/buildname", timeout=timeout) as r:
            return r.read().decode("utf-8", "replace").strip().strip('"')
    except (urllib.error.URLError, OSError, TimeoutError):
        return None


def _fetch(wtl_url, build, fdid, dest: Path):
    q = urllib.parse.urlencode({"fileDataID": fdid, "build": build})
    url = f"{wtl_url.rstrip('/')}/casc/fdid?{q}"
    last = None
    for _ in range(2):
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
                data = r.read()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return None
        except urllib.error.HTTPError as e:
            e.close()
            last = f"HTTP {e.code}"
            if e.code == 404:
                break
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            last = str(getattr(e, "reason", e))
    return last


def dump(files_csv: Path, out_root: Path, build: str, wtl_url: str, progress=None) -> DumpResult:
    skipped: list = []
    items = ui_paths(files_csv, skipped)
    out_root = Path(out_root)
    part = out_root.with_name(out_root.name + ".partial")
    if part.exists():
        shutil.rmtree(part)
    # Created up front: dump.json is written here even when no file arrives
    # (an empty file list, or every fetch failing), so the caller always gets a
    # result it can fall back from.
    part.mkdir(parents=True)
    res = DumpResult(build, out_root, len(items), skipped=skipped)
    base = part.resolve()
    seen = {}
    for fdid, p in items:
        k = p.lower()
        if k in seen:
            res.collisions.append((p, seen[k]))
        seen[k] = p
    done = 0
    # Second line of defence after unsafe_path. It runs here, on one thread
    # before any file is written: Path.resolve() called while the fetch threads
    # write into the same folders can return the \\?\-prefixed form, which
    # is_relative_to(base) rejects (measured on Python 3.14.6, 324 of 4,494).
    outside = {item for item in items if not (part / item[1]).resolve().is_relative_to(base)}

    def work(item):
        fdid, p = item
        if item in outside:
            return item, "path outside the dump folder"
        return item, _fetch(wtl_url, build, fdid, part / p)

    with ThreadPoolExecutor(CONCURRENCY) as ex:
        for (fdid, p), err in ex.map(work, items):
            done += 1
            if err:
                res.failed.append((fdid, p, err))
            else:
                res.written += 1
            if progress and done % 500 == 0:
                progress(f"  {done}/{len(items)} fetched")
    (part / MANIFEST).write_text(json.dumps({
        "build": build, "source": "wtl", "wtl_url": wtl_url, "expected": res.expected,
        "written": res.written, "failed": res.failed, "collisions": res.collisions,
        "skipped": res.skipped,
    }, indent=1) + "\n", encoding="utf-8")
    if res.complete:
        if out_root.exists():
            shutil.rmtree(out_root)
        part.rename(out_root)
        res.root = out_root
    else:
        res.root = part
    return res


def read_manifest(root: Path) -> dict | None:
    try:
        return json.loads((Path(root) / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def gethe_tree(clone: Path) -> tuple[Path, str | None, str]:
    """A Gethe/wow-ui-source clone: (tree, client build from the commit subject, commit)."""
    import re
    import subprocess
    clone = Path(clone)
    if not (clone / "Interface" / "AddOns").is_dir():
        raise FileNotFoundError(
            f"{clone} is not a wow-ui-source clone. Create it with:\n"
            f"  git clone --depth 1 -b forever https://github.com/Gethe/wow-ui-source \"{clone}\"")
    try:
        out = subprocess.check_output(["git", "-C", str(clone), "log", "-1", "--format=%H%n%s"],
                                      text=True).splitlines()
        commit, subject = out[0], out[1] if len(out) > 1 else ""
    except (OSError, subprocess.CalledProcessError, IndexError):
        commit, subject = "unknown", ""
    m = re.match(r"^(\d+\.\d+\.\d+)\s*\((\d+)\)", subject)
    return clone, (f"{m.group(1)}.{m.group(2)}" if m else None), commit


def log(msg):
    print(msg, file=sys.stderr, flush=True)
