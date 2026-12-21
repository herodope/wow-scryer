"""Where the sim module keeps its files.

Shipped with the module (read-only):
  config/specs/<spec>.toml   per-spec choices: preset, hands, weights, enchants, toggles
  config/presets/<spec>.json the base RaidSimRequest per spec
  config/rules/<faction>.json rules profile templates
  config/races.toml          the original game's race/class pairs
  bisrun/                    the Go batch harness source

In the user's data_root, under sim/:
  vendor/forever/            the wowsims/forever checkout, at pins.SIM_PIN
  vendor/toolchains/         Go, protoc, protoc-gen-go, GOPATH, GOCACHE
  build/bisrun/              the harness source copy the build compiles
  bin/                       bisrun.exe, build_info.json
  rules/<name>.json          the user's exclusion-rule profiles
  results/<id>/              saved sim results
  jobs/<id>/                 background jobs
  pool/                      the per-spec item pool cache
  state.json                 the rules profile last used per spec

A process works on one data_root: use() sets it (the MCP server and the CLI
from the loaded config, a job runner from its argv), current() returns it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

MODULE_DIR = Path(__file__).resolve().parent
CONFIG_DIR = MODULE_DIR / "config"
PRESETS_DIR = CONFIG_DIR / "presets"
SPECS_DIR = CONFIG_DIR / "specs"
RULES_TEMPLATES_DIR = CONFIG_DIR / "rules"
BISRUN_SRC = MODULE_DIR / "bisrun"
EXE = ".exe" if os.name == "nt" else ""


class NotConfigured(ValueError):
    pass


def sim_root(data_root: Path) -> Path:
    return Path(data_root) / "sim"


def checkout_dir(data_root: Path) -> Path:
    """The wowsims/forever checkout under data_root."""
    return sim_root(data_root) / "vendor" / "forever"


@dataclass(frozen=True)
class SimPaths:
    data_root: Path
    client: Path | None = None      # the client folder character lookups sync from

    @property
    def root(self) -> Path:
        return sim_root(self.data_root)

    @property
    def vendor(self) -> Path:
        return self.root / "vendor"

    @property
    def checkout(self) -> Path:
        return self.vendor / "forever"

    @property
    def toolchains(self) -> Path:
        return self.vendor / "toolchains"

    @property
    def build_dir(self) -> Path:
        return self.root / "build" / "bisrun"

    @property
    def bin(self) -> Path:
        return self.root / "bin"

    @property
    def bisrun(self) -> Path:
        return self.bin / f"bisrun{EXE}"

    @property
    def build_info(self) -> Path:
        return self.bin / "build_info.json"

    @property
    def db_json(self) -> Path:
        return self.checkout / "assets" / "database" / "db.json"

    @property
    def db_bin(self) -> Path:
        return self.checkout / "assets" / "database" / "db.bin"

    @property
    def rules(self) -> Path:
        return self.root / "rules"

    @property
    def results(self) -> Path:
        return self.root / "results"

    @property
    def jobs(self) -> Path:
        return self.root / "jobs"

    @property
    def pool(self) -> Path:
        return self.root / "pool"

    @property
    def state(self) -> Path:
        return self.root / "state.json"


_current: SimPaths | None = None


def use(data_root: Path, client: Path | None = None) -> SimPaths:
    """Set the data_root (and client folder) this process works on."""
    global _current
    _current = SimPaths(Path(data_root), Path(client) if client else None)
    return _current


def current() -> SimPaths:
    if _current is None:
        raise NotConfigured("the sim module has no data_root: no scryer.toml was loaded")
    return _current


def rel(path: Path) -> str:
    """A path for messages: relative to data_root when under it, else the module folder."""
    p = Path(path).resolve()
    for base, prefix in (((_current.data_root if _current else None), "<data_root>/"),
                         (MODULE_DIR, "")):
        if base is None:
            continue
        try:
            return prefix + p.relative_to(Path(base).resolve()).as_posix()
        except ValueError:
            continue
    return p.name
