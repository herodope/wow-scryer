"""git pre-commit hook for the user's addons (installed as .git/hooks/pre-commit).

    python pre_commit.py [--config <scryer.toml>]

Runs in the repository root, as git runs hooks. Lints the working tree with
luacheck (the whole addon) and scan_addon (house rules on, no NIL findings);
any luacheck warning or a MISSING/MOVED/EVENT/STYLE finding blocks the
commit (exit 1). It checks the working tree, not the staged snapshot, so
unstaged edits count. A broken Scryer never blocks a commit: an internal
error prints one line and exits 0. Skip it once with git commit --no-verify.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        from scryer.core import config as config_mod
        from scryer.modules.addon import lint
        cfg_path = Path(argv[argv.index("--config") + 1]) if "--config" in argv else None
        cfg = config_mod.load(cfg_path)
        root = Path(os.getcwd())
        res = lint.lint(cfg, root, house_rules=True, no_nil=True)
    except Exception as exc:  # noqa: BLE001
        print(f"scryer pre-commit: internal error, not checked: {exc}", file=sys.stderr)
        return 0
    if not res.blocking:
        return 0
    print(lint.report(res, f"scryer pre-commit: {root.name} has problems; commit blocked:", max_lines=40),
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
