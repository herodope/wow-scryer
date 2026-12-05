"""Rebuild api.db: index and FrameXML supplemental together, from one UI tree.

    rebuild(cfg, build, source="auto", ship=False, offline=False) -> dict

Steps:
  1. UI tree. source "wtl" or "auto": dump the client's UI files through WTL
     into data_root/ui-source/<build> (reused when a complete dump exists).
     source "gethe", or "auto" when WTL is down or the dump is incomplete:
     the Gethe/wow-ui-source clone in data_root/cache/wow-ui-source.
  2. index_build.build on the tree's Blizzard_APIDocumentationGenerated.
  3. supplemental.extract from the same tree (FrameXML), the Ketho clone and
     the wiki cache; then supplemental.load.
  4. Build stamps into the scryer_meta table (see STAMP_KEYS).
  5. Install: data_root/api.db, or with ship=True the repo's shipped index
     plus the regenerated references (systems.md, secret-values.md tables).

The work happens in data_root/api-build/<build>/; the installed index is
replaced only after every step succeeded, and in one step (install()), so a
lookup running during the install reads the old index or the new one.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import scryer
from scryer.modules.api import gen_docs, index_build, paths, supplemental, ui_dump

STAMP_KEYS = (
    "index_build",       # client build of Blizzard_APIDocumentationGenerated
    "framexml_build",    # client build of the FrameXML the supplemental was read from
    "ui_source",         # wtl | gethe
    "ui_source_ref",     # client <build> | gethe <commit>
    "ketho_commit",
    "wiki_cache",        # offline | online
    "scryer_version",
)


class RebuildError(Exception):
    pass


def read_stamps(db: Path) -> dict:
    try:
        c = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='scryer_meta'").fetchone():
            return {}
        return dict(c.execute("SELECT key, value FROM scryer_meta"))
    finally:
        c.close()


def _git_commit(path: Path) -> str:
    try:
        return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _files_csv(cfg, build: str) -> Path:
    p = Path(cfg.data_root) / "out" / build / "files.csv"
    if not p.is_file():
        raise RebuildError(f"{p} not found: run scryer extract run inventory --build {build} first")
    return p


def ui_tree(cfg, build: str, source: str, log) -> tuple[Path, str, str, str]:
    """(tree, framexml build, ui_source, ui_source_ref)."""
    notes = []
    if source in ("wtl", "auto"):
        root = paths.ui_source(cfg.data_root, build)
        man = ui_dump.read_manifest(root)
        if man and man.get("build") == build and man.get("written") == man.get("expected") and not man.get("failed"):
            log(f"ui-source: complete dump of {build} already at {root} ({man['written']} files)")
            return root, build, "wtl", f"client {build}"
        loaded = ui_dump.wtl_up(cfg.wtl_url)
        if loaded is None:
            notes.append(f"WTL not reachable at {cfg.wtl_url}")
        else:
            csv_path = _files_csv(cfg, build)
            log(f"ui_dump: {build} through WTL ({loaded} loaded)")
            res = ui_dump.dump(csv_path, root, build, cfg.wtl_url, progress=log)
            log(f"ui_dump: {res.written}/{res.expected} files, {len(res.failed)} failed -> {res.root}")
            if res.complete:
                return res.root, build, "wtl", f"client {build}"
            notes.append(f"ui_dump incomplete: {res.written}/{res.expected}, first failures {res.failed[:3]}")
        if source == "wtl":
            raise RebuildError("; ".join(notes))
        log("falling back to Gethe/wow-ui-source: " + "; ".join(notes))
    try:
        tree, gbuild, commit = ui_dump.gethe_tree(paths.gethe(cfg.data_root))
    except FileNotFoundError as exc:
        raise RebuildError("; ".join(notes + [str(exc)])) from None
    if gbuild != build:
        log(f"WARNING: the Gethe clone is at {gbuild or 'an unknown build'}, not {build}")
    return tree, gbuild or "unknown", "gethe", f"gethe {commit}"


def framexml_url(ui_source: str, ref: str) -> str:
    if ui_source == "wtl":
        # client-sourced records have no web URL: "client <build> Interface/AddOns/<path>:<line>"
        return f"{ref} Interface/AddOns/" + "{path}:{line}"
    commit = ref.split(" ", 1)[1]
    return supplemental.UI_URL.replace("{commit}", commit)


def install(src: Path, target: Path, attempts: int = 20, delay: float = 0.25) -> None:
    """Put src at target in one step: a reader opening target sees the old index
    or the new one, never a partial copy. The copy goes to a staging file beside
    target first. On Windows the replace fails while any connection has target
    open (lookups hold one only during a call), so it is retried for
    attempts * delay seconds. On failure target is unchanged and the staging
    file is removed."""
    staging = target.with_name(f".{target.name}.partial")
    try:
        shutil.copyfile(src, staging)
        for i in range(attempts):
            try:
                os.replace(staging, target)
                return
            except PermissionError:
                if i == attempts - 1:
                    raise
                time.sleep(delay)
    except OSError as exc:
        staging.unlink(missing_ok=True)
        raise RebuildError(f"cannot install {target}: {exc}. The previous index is unchanged; "
                           f"close what has it open and rebuild again (the built index stays "
                           f"at {src})") from None


def rebuild(cfg, build: str, source: str = "auto", ship: bool = False, offline: bool = False,
            log=print) -> dict:
    if source not in ("auto", "wtl", "gethe"):
        raise ValueError("source must be auto, wtl or gethe")
    ketho = paths.ketho(cfg.data_root)
    if not (ketho / "Annotations").is_dir():
        raise RebuildError(f"{ketho} is not a vscode-wow-api clone. Create it with:\n"
                           f"  git clone --depth 1 https://github.com/Ketho/vscode-wow-api \"{ketho}\"")
    tree, fx_build, ui_source, ref = ui_tree(cfg, build, source, log)
    docs = tree / "Interface" / "AddOns" / ui_dump.DOCS_DIR
    work = paths.build_dir(cfg.data_root, build)
    work.mkdir(parents=True, exist_ok=True)
    tmp = work / "api.db"

    log(f"index: {docs}")
    istats = index_build.build(docs, tmp)
    log(f"index: {istats['records']} records, {istats['systems']} systems, "
        f"{istats['n_errors']} errors, {istats['secret_flags']} secret flags")
    if istats["n_errors"]:
        raise RebuildError(f"index build errors: {istats['errors']}")

    supp_dir = work / "supplemental"
    log(f"supplemental: extract from {tree}")
    sstats = supplemental.extract(tmp, supp_dir, str(ketho), str(tree), str(paths.wiki(cfg.data_root)),
                                  offline=offline, framexml_label=ref)
    log(f"supplemental: {sstats['framexml_files']} FrameXML files, "
        f"{sstats['framexml_parse_errors']} parse errors, framexml {sstats['framexml']}")
    counts = supplemental.load(tmp, supp_dir, framexml_url(ui_source, ref))

    index_build_ver = build if ui_source == "wtl" else fx_build
    stamps = {"index_build": index_build_ver, "framexml_build": fx_build, "ui_source": ui_source,
              "ui_source_ref": ref, "ketho_commit": _git_commit(ketho),
              "wiki_cache": "offline" if offline else "online", "scryer_version": scryer.__version__}
    con = sqlite3.connect(tmp)
    con.executescript("DROP TABLE IF EXISTS scryer_meta;"
                      "CREATE TABLE scryer_meta(key TEXT PRIMARY KEY, value TEXT);")
    con.executemany("INSERT INTO scryer_meta VALUES(?,?)", sorted(stamps.items()))
    con.commit()
    con.execute("VACUUM")
    con.close()

    target = paths.API_DB if ship else paths.local_db(cfg.data_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    install(tmp, target)
    log(f"installed {target}")
    warnings = []
    if ship:
        n = gen_docs.write_systems(target, paths.REFERENCES / "systems.md")
        warnings = gen_docs.write_secret_docs(target, paths.REFERENCES / "secret-values.md")
        log(f"references: systems.md ({n} systems), secret-values.md generated tables")
        for w in warnings:
            log("WARNING: " + w)
    return {"target": str(target), "stamps": stamps, "index": istats, "supplemental": sstats,
            "supp_counts": len(counts), "warnings": warnings}
