"""PostToolUse hook (Edit|Write|MultiEdit) for the user's addons.

    python post_edit.py [--config <scryer.toml>]

Reads the hook JSON on stdin. For a .lua/.toc/.xml file inside an addon in
Scryer's registry it runs luacheck on the file (.lua only) and scan_addon on
the addon (no NIL findings). Problems: a short report on stderr and exit 2,
which Claude Code shows to Claude. Clean, or not one of the user's addons:
exit 0, silent. A broken Scryer never blocks work: an internal error prints
one line and exits 0. Editing the .toc, or a missing .luacheckrc,
regenerates the .luacheckrc first.

Each check has its own timeout (lint.TIMEOUT). A check that times out is
reported (exit 2) instead of passing; the other still runs. 2 x the timeout
plus start-up stays under the hook timeout install.py writes (HOOK_TIMEOUT).
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

EXTS = (".lua", ".toc", ".xml")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        data = json.load(sys.stdin)
        path = (data.get("tool_input") or {}).get("file_path") or ""
        if not path.lower().endswith(EXTS):
            return 0
        if not os.path.isabs(path):
            path = os.path.join(data.get("cwd") or os.getcwd(), path)
        from scryer.core import config as config_mod
        from scryer.modules.addon import common, lint, luacheckrc
        cfg_path = Path(argv[argv.index("--config") + 1]) if "--config" in argv else None
        cfg = config_mod.load(cfg_path)
        hit = common.find_addon(cfg, path)
        if not hit or not os.path.isfile(path):
            return 0
        name, addon_dir = hit
        addon_dir = Path(os.path.realpath(addon_dir))
        rel = os.path.relpath(os.path.realpath(path), addon_dir)
        if path.lower().endswith(".toc") or not (addon_dir / luacheckrc.FILE).is_file():
            luacheckrc.write(addon_dir, cfg)
        files = [rel] if path.lower().endswith(".lua") else None
        if files:
            lc = lint.run_luacheck(cfg, addon_dir, files)
        else:
            lc = lint.Part("ok", "not a .lua file")
        sc, _ = lint.run_scan(cfg, addon_dir, house_rules=True, no_nil=True)
        res = lint.LintResult(common.norm(addon_dir), lc, sc)
    except Exception as exc:  # noqa: BLE001 - never block work because Scryer is broken
        print(f"scryer addon hook: internal error: {exc}", file=sys.stderr)
        return 0
    if not res.blocking:
        return 0
    print(lint.report(res, f"scryer check failed for {name}/{rel.replace(os.sep, '/')}:"), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
