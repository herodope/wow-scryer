"""Run the pipeline's own checks (sod_tags, spell_reach) against the user's
extraction: the newest build in <data_root>/out/ that has a wow.db.

    python -m tests.eval.check_pipeline

The scryer.toml is found as the CLI finds it (SCRYER_CONFIG, SCRYER_DATA_ROOT,
%LOCALAPPDATA%\\scryer). The checks skip, not fail, when no wow.db exists.
Exit 1 when a check fails.
"""
from __future__ import annotations

import sys
import unittest

from scryer.core import config as config_mod
from scryer.core import datamine as dm_mod

MODULES = ("tests.eval.pipeline_sod_tags", "tests.eval.pipeline_spell_reach")


def main() -> int:
    try:
        cfg = config_mod.load()
    except config_mod.ConfigError as exc:
        print(f"scryer.toml: {exc}", file=sys.stderr)
        return 2
    dm = dm_mod.load_config(cfg)
    print(f"pipeline checks over {dm.OUT_DIR}")
    # The checks import sod_tags and spell_reach by bare name.
    sys.path.insert(0, str(dm_mod.PIPELINE_DIR))
    suite = unittest.defaultTestLoader.loadTestsFromNames(MODULES)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    from tests import restore_user_env
    restore_user_env()
    sys.exit(main())
