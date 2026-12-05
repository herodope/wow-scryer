"""Run one step of the extraction pipeline (scryer/datamine/).

Each step is a pipeline script run as a program with scryer.toml's `python`,
output streamed to this console. The child reads the same scryer.toml
(SCRYER_CONFIG is set for it), so its out/ and vendor/ are this config's.
Steps that read CASC through WTL check first that WTL is reachable and
serving the build they are about to extract, and stop with a message saying
what to do. Scryer never starts WTL: it is a blocking server that needs WoW
closed and Battle.net idle (scryer/datamine/run-wtl.ps1).
"""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from scryer.core import datamine as dm_mod
from scryer.modules.data.wtl import Wtl


@dataclass(frozen=True)
class Step:
    name: str
    script: str | None      # None: a function call, not a script
    wtl: str                # "" none | "reachable" | "loaded": serving the target build
    build_arg: bool         # takes --build
    doc: str


STEPS = {s.name: s for s in (
    Step("fetch_builds", "fetch_builds.py", "", False,
         "capture buildConfig/cdnConfig into builds.json (Battle.net version service)"),
    Step("sync_refs", "sync_refs.py", "", False, "refresh WoWDBDefs, TACTKeys and the listfile in vendor/"),
    Step("extract_db2", "extract_db2.py", "loaded", True, "DB2s -> out/<build>/db2/, db2_hotfixed/, hotfixes.csv"),
    Step("inventory", "inventory.py", "loaded", True, "files.csv: every file in the build"),
    Step("extract_gametables", "extract_gametables.py", "loaded", True, "GameTables -> out/<build>/gametables/"),
    Step("build_db", "build_db.py", "", True, "wow.db from the CSVs (with sod_tags, spell_reach)"),
    Step("check_findings", "check_findings.py", "", True, "re-check the recorded findings (scryer.toml findings)"),
    Step("add_build", "add_build.py", "reachable", False,
         "load an older build into WTL from the CDN and extract it (add_build.py <version>)"),
    Step("content-diff", None, "reachable", False,
         "content-key diff of two builds (diff_builds.diff_contents) -> out/<to>/content_diff_<from>.json"),
)}

CONTENT_DIFF = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[4])\n"
    "import diff_builds\n"
    "cd = diff_builds.diff_contents(sys.argv[1], sys.argv[2], refresh=sys.argv[3] == '1')\n"
    "print('content-diff:', cd['status'], cd.get('reason') or "
    "f\"{len(cd['modified'])} modified, {len(cd['added'])} added, {len(cd['removed'])} removed\")\n"
    "sys.exit(0 if cd['status'] != 'unavailable' else 1)\n"
)


class PipelineError(Exception):
    """A step cannot run: the message says what to do."""


def wtl_state(cfg, force: bool = True) -> tuple[str | None, str]:
    return Wtl(cfg.wtl_url).probe(force=force)


def start_hint(cfg) -> str:
    wtl_dir = Path(cfg.data_root) / "vendor" / "wow.tools.local"
    if not (wtl_dir / "wwwroot").is_dir():
        return (f"WTL is not installed in {wtl_dir}: clone it, write its config.json and start it "
                "(INSTALL.md step 6, docs/datamine/wtl-setup.md).")
    return (f"Start WTL: close WoW, let Battle.net go idle, then in PowerShell run "
            f"& '{dm_mod.PIPELINE_DIR / 'run-wtl.ps1'}' -DataRoot '{cfg.data_root}' and wait for "
            f"{cfg.wtl_url} to answer (about a minute).")


def check_wtl(cfg, need: str, build: str | None) -> str | None:
    """The build WTL serves; raises PipelineError when `need` is not met."""
    if not need:
        return None
    loaded, why = wtl_state(cfg)
    if loaded is None:
        raise PipelineError(f"WTL is {why}. {start_hint(cfg)}")
    if need == "loaded" and build and loaded != build:
        raise PipelineError(
            f"WTL is serving {loaded}, not {build}. Extracting now would store {loaded}'s data "
            f"under {build}'s name. Switch WTL to {build} (its builds page, or restart it after "
            "the client has updated), then re-run.")
    return loaded


def child_env(cfg) -> dict:
    """The environment of a pipeline script: the same scryer.toml, data_root and
    client as this process's `cfg`. Both are set explicitly: launcher variables
    win over the file, so an inherited SCRYER_DATA_ROOT or SCRYER_CLIENT that
    differs from `cfg` would otherwise point the script elsewhere."""
    env = dict(os.environ)
    if cfg.path is not None:
        env["SCRYER_CONFIG"] = str(cfg.path)
    else:
        env.pop("SCRYER_CONFIG", None)
    env["SCRYER_DATA_ROOT"] = str(cfg.data_root)
    if cfg.client is not None:
        env["SCRYER_CLIENT"] = str(cfg.client)
    else:
        env.pop("SCRYER_CLIENT", None)
    return env


def command(cfg, step: Step, build: str | None, extra: list[str],
            frm: str | None = None, to: str | None = None, refresh: bool = False) -> list[str]:
    py = str(cfg.python)
    if step.script is None:
        if not (frm and to):
            raise PipelineError("content-diff needs --from and --to")
        return [py, "-c", CONTENT_DIFF, frm, to, "1" if refresh else "0", str(dm_mod.PIPELINE_DIR)]
    args = [py, str(dm_mod.PIPELINE_DIR / step.script)]
    if step.build_arg and build:
        args += ["--build", build]
    return args + list(extra)


def run_step(cfg, name: str, build: str | None = None, extra: list[str] = (),
             *, frm: str | None = None, to: str | None = None, refresh: bool = False,
             dry: bool = False, log=print) -> int:
    """Run one step; returns the script's exit code (0 in a dry run)."""
    step = STEPS.get(name)
    if step is None:
        raise PipelineError(f"unknown step {name!r}; steps: {', '.join(STEPS)}")
    if not cfg.python.is_file():
        raise PipelineError(f"python = {cfg.python} in scryer.toml does not exist")
    if dry:
        if step.wtl:
            loaded, why = wtl_state(cfg)
            state = f"serving {loaded}" if loaded else why
            log(f"  [dry-run] needs WTL ({step.wtl}); WTL is {state}")
    else:
        loaded = check_wtl(cfg, step.wtl, build)
        if step.wtl == "loaded" and not build:
            build = loaded
    cmd = command(cfg, step, build, list(extra), frm, to, refresh)
    shown = " ".join(c if " " not in c and "\n" not in c else ("<script>" if "\n" in c else f'"{c}"')
                     for c in cmd)
    if dry:
        log(f"  [dry-run] would run: {shown}")
        return 0
    log(f"  $ {shown}")
    sys.stdout.flush()
    return subprocess.run(cmd, cwd=str(dm_mod.REPO), env=child_env(cfg)).returncode
