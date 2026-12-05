"""Scryer's tests.

Unit tests never see the user's own SCRYER_* environment variables. Launcher
variables win over a scryer.toml, so an inherited SCRYER_DATA_ROOT would point
a test's config at the user's real data root, and the test would write there.
Importing this package removes them from os.environ and keeps them in USER_ENV.

The checks in tests/eval/ read the user's real data on purpose: run as scripts,
they call restore_user_env() before loading the config. (unittest discovery
imports tests.eval too, so the restore cannot live in its __init__.)
"""
import os

USER_ENV = {k: os.environ.pop(k) for k in list(os.environ) if k.upper().startswith("SCRYER_")}


def restore_user_env() -> None:
    """Put the user's SCRYER_* variables back, for a check of the real data."""
    os.environ.update(USER_ENV)
