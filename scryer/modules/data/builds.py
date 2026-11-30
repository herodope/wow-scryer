"""Which extracted builds the data tools can read.

The extraction lives in <data_root>/out/<build>/ (wow.db and the CSVs),
written by the pipeline in scryer/datamine/. The default build is the newest
Forever build with a wow.db.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from scryer.core import datamine as dm_mod


class BuildError(Exception):
    """No usable build: the message says what to do."""


@dataclass(frozen=True)
class Source:
    dm: ModuleType      # the pipeline's config module, configured for cfg
    cfg: object


def source(cfg) -> Source:
    if cfg is None:
        raise BuildError("no scryer.toml loaded")
    try:
        return Source(dm_mod.load_config(cfg), cfg)
    except Exception as exc:  # noqa: BLE001 - any failure here means no data
        raise BuildError(f"cannot load the pipeline config (scryer/datamine/config.py): {exc}") from exc


def forever(src: Source) -> list[dm_mod.BuildDir]:
    return dm_mod.forever_builds(src.dm)


def pick(src: Source, build: str | None = None, *, need_db: bool = True) -> dm_mod.BuildDir:
    """The named build, or the newest Forever build with a wow.db."""
    builds = forever(src)
    with_db = [b for b in builds if b.wow_db]
    if not build:
        if not with_db:
            raise BuildError(f"no Forever build with a wow.db under {src.dm.OUT_DIR}: run scryer sync")
        return with_db[-1]
    for b in dm_mod.build_dirs(src.dm):
        if b.version == build:
            if b.kind != "forever":
                raise BuildError(f"{build} is a {b.kind} build, not Forever")
            if need_db and not b.wow_db:
                raise BuildError(f"{build} has no wow.db (CSVs only: older builds keep no wow.db). Builds with "
                                 f"a wow.db: {', '.join(x.version for x in with_db) or 'none'}")
            return b
    gone = dm_mod.not_retained(src.dm)
    if build in gone:
        raise BuildError(f"{build} is NOT RETAINED: captured in builds.json but never extracted "
                         "or pruned. Extract it with scryer sync to read it.")
    raise BuildError(f"no extracted build {build}. Forever builds: "
                     f"{', '.join(b.version for b in builds) or 'none'}")


def db_path(b: dm_mod.BuildDir) -> Path:
    return b.path / "wow.db"


def manifest(b: dm_mod.BuildDir) -> dict:
    import json
    try:
        return json.loads((b.path / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
