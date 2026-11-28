"""The core context shared by the CLI, the server and every module."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from scryer.core import config as config_mod
from scryer.core import registry as registry_mod


@dataclass
class Context:
    config: config_mod.Config | None
    config_error: str | None
    registry: registry_mod.Registry


def load(config_path: Path | None = None) -> Context:
    """Load config and discover modules. A broken config still yields a
    context, with the error recorded and modules discovered on defaults, so
    doctor can report it."""
    try:
        cfg = config_mod.load(config_path)
        err = None
    except config_mod.ConfigError as exc:
        cfg, err = None, str(exc)
    reg = registry_mod.discover(cfg.modules if cfg else None,
                                cfg.extra_paths if cfg else (),
                                from_env=cfg.modules_from_env if cfg else frozenset())
    return Context(cfg, err, reg)
