"""luacheck plus scan_addon on one addon: the check behind addon_lint, the
PostToolUse hook and the git pre-commit hook.

luacheck always runs with a .luacheckrc generated for the run into a
temporary file, never with a .luacheckrc found in the addon folder: luacheck
executes its config as Lua with the full standard library, so a folder's own
config is code from whoever wrote the folder. The generated file holds the
same content install writes into the addon (for editors), so lint never
writes into the addon. scan_addon runs in-process against the API index the
tools use, with the profile's house rules (the user's own addons).

Blocking: any luacheck warning or error, and scan findings MISSING, MOVED,
EVENT, STYLE. SECRET and NIL are reported, not blocking.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from scryer.core import profile as profile_mod
from scryer.modules.addon import common, luacheckrc

TIMEOUT = 20


@dataclass
class Part:
    status: str                 # ok | problems | not run | timeout | failed
    detail: str = ""
    lines: list[str] = field(default_factory=list)


@dataclass
class LintResult:
    path: str
    luacheck: Part
    scan: Part
    scan_result: object = None  # scan.ScanResult when the scan ran

    @property
    def blocking(self) -> bool:
        return self.luacheck.status in ("problems", "timeout", "failed") or \
            self.scan.status in ("problems", "timeout", "failed")


def run_luacheck(cfg, addon_dir: Path, files: list[str] | None = None, timeout: int = TIMEOUT) -> Part:
    exe = cfg.luacheck if cfg is not None else None
    if exe is None:
        return Part("not run", "luacheck is not configured (luacheck = '<path to luacheck.exe>' in scryer.toml)")
    if not Path(exe).is_file():
        return Part("not run", f"luacheck not found at {exe}")
    fd, tmp = tempfile.mkstemp(suffix=".luacheckrc")
    os.close(fd)
    try:
        try:
            luacheckrc.write(addon_dir, cfg, Path(tmp))
        except (OSError, sqlite3.Error) as exc:
            return Part("failed", f"could not generate the .luacheckrc, luacheck NOT run: {exc}")
        targets = files or ["."]
        try:
            r = subprocess.run([str(exe), "--config", tmp, "--codes", "--no-color",
                                "--formatter", "plain", *targets],
                               cwd=addon_dir, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return Part("timeout", f"luacheck timed out after {timeout}s and was NOT checked")
        except OSError as exc:
            return Part("failed", f"luacheck did not run: {exc}")
    finally:
        os.unlink(tmp)
    if r.returncode == 0:
        return Part("ok", "no warnings")
    out = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.strip()]
    return Part("problems", f"luacheck exited {r.returncode}", out or [f"luacheck exited {r.returncode}"])


def run_scan(cfg, addon_dir: Path, house_rules: bool = True, no_nil: bool = True,
             timeout: int = TIMEOUT) -> tuple[Part, object]:
    from scryer.modules.api import paths as api_paths
    from scryer.modules.api import scan
    prof = profile_mod.load(cfg)
    box: dict = {}

    def work():
        try:
            box["res"] = scan.scan(addon_dir, api_paths.index_path(cfg), no_nil=no_nil,
                                   house_style=prof.style if house_rules else ())
        except Exception as exc:  # noqa: BLE001 - reported, never raised into a hook
            box["err"] = exc

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return Part("timeout", f"scan_addon timed out after {timeout}s and was NOT checked"), None
    if "err" in box:
        if isinstance(box["err"], FileNotFoundError):
            return Part("not run", f"scan_addon checked nothing: {box['err']}"), None
        return Part("failed", f"scan_addon failed: {box['err']}"), None
    res = box["res"]
    hard = [f"{f[1]}:{f[2]}: [{f[0]}] {f[3]} - {f[4]}" for f in res.findings if f[0] in scan.BLOCKING]
    counts = ", ".join(f"{k} {v}" for k, v in res.counts.items() if v)
    libs = f" (+{res.lib_files} in library folders)" if res.lib_files else ""
    detail = f"{res.files} lua file(s){libs}; {counts or 'no findings'}"
    if prof.errors:
        detail += "; profile errors: " + "; ".join(prof.errors)
    return Part("problems" if hard else "ok", detail, hard), res


def lint(cfg, addon_dir, files: list[str] | None = None, house_rules: bool = True,
         no_nil: bool = True, timeout: int = TIMEOUT) -> LintResult:
    addon_dir = Path(addon_dir).resolve()
    lc = run_luacheck(cfg, addon_dir, files, timeout)
    sc, res = run_scan(cfg, addon_dir, house_rules, no_nil, timeout)
    return LintResult(common.norm(addon_dir), lc, sc, res)


def report(res: LintResult, title: str, max_lines: int = 30) -> str:
    """ASCII text for hooks: the problems of each part, capped."""
    from scryer.modules.api import scan
    lines = [title]
    for label, part, hint in (("luacheck", res.luacheck, ""),
                              ("scan_addon", res.scan, " (fix MISSING/MOVED/EVENT/STYLE; "
                                                      "api_lookup each name for the current API)")):
        if part.status in ("problems", "timeout", "failed"):
            lines.append(f"-- {label}{hint}: {part.detail}")
            lines += ["  " + " ".join(x.translate(scan.ASCII_PUNCT).split()) for x in part.lines]
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"  ... {len(lines) - max_lines} more lines"]
    return "\n".join(lines).encode("ascii", "replace").decode("ascii")
