"""The datamine pipeline in scryer/datamine/, loaded in-process.

The pipeline's scripts import their siblings by bare name (`import config`,
`from diff_hotfixes import ...`), so they are loaded with scryer/datamine/
first on sys.path and stay in sys.modules under those bare names. Scryer's own
modules are package paths (scryer.core.config), so the names cannot collide
inside Scryer; a foreign module already holding one of the names is an error,
never silently reused.

The pipeline's `config` module is given the caller's scryer.toml config
before it runs (see its docstring), so every path it hands out (out/,
vendor/, the findings record) is the one scryer.toml names. load(cfg) with a
different config object re-points it.
"""
from __future__ import annotations

import importlib
import importlib.util
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace

PIPELINE_DIR = Path(__file__).resolve().parent.parent / "datamine"
REPO = PIPELINE_DIR.parents[1]

# The scripts loaded in-process, in import order, and every bare name they
# can pull in (sod_tags is imported lazily by spell_reach).
LOAD_ORDER = ("config", "diff_hotfixes", "spell_reach", "diff_builds")
NAMES = LOAD_ORDER + ("sod_tags",)

_lock = threading.RLock()
_state: dict = {"mtimes": None, "ns": None, "cfg": None}

# Held while a caller swaps a module attribute for one call.
call_lock = threading.RLock()


class ScriptsError(Exception):
    """The pipeline scripts cannot be imported: the message says why."""


def _mtimes() -> dict:
    out = {}
    for n in NAMES:
        p = PIPELINE_DIR / f"{n}.py"
        out[n] = p.stat().st_mtime if p.is_file() else None
    return out


def _forget() -> None:
    for n in NAMES:
        sys.modules.pop(n, None)


def _import_config(cfg) -> ModuleType:
    spec = importlib.util.spec_from_file_location("config", PIPELINE_DIR / "config.py")
    mod = importlib.util.module_from_spec(spec)
    mod._SCRYER_CFG = cfg
    sys.modules["config"] = mod
    spec.loader.exec_module(mod)
    return mod


def load(cfg) -> SimpleNamespace:
    """config, diff_builds, diff_hotfixes, spell_reach, configured for `cfg`.

    Re-imported when a script file changes; re-configured when `cfg` is a
    different config object.
    """
    if cfg is None:
        raise ScriptsError("no scryer.toml loaded")
    with _lock:
        mt = _mtimes()
        ns = _state["ns"]
        if ns is not None and _state["mtimes"] == mt:
            if _state["cfg"] is not cfg:
                ns.config.configure(cfg)
                _state["cfg"] = cfg
            return ns
        here = PIPELINE_DIR.resolve()
        for n in NAMES:
            mod = sys.modules.get(n)
            f = getattr(mod, "__file__", None) if mod else None
            if mod is not None and (not f or Path(f).resolve().parent != here):
                raise ScriptsError(f"a module named {n!r} from {f or 'a built-in'} is already "
                                   "loaded; the pipeline scripts need that bare name")
        _forget()
        sys.path.insert(0, str(here))
        try:
            mods = {"config": _import_config(cfg)}
            for n in LOAD_ORDER[1:]:
                mods[n] = importlib.import_module(n)
        except SystemExit as exc:
            _forget()
            raise ScriptsError(f"importing the pipeline scripts exited ({exc})") from None
        except Exception as exc:  # noqa: BLE001 - any import failure means no pipeline
            _forget()
            raise ScriptsError(f"cannot import the pipeline scripts from {here}: "
                               f"{type(exc).__name__}: {exc}") from exc
        finally:
            try:
                sys.path.remove(str(here))
            except ValueError:
                pass
        ns = SimpleNamespace(scripts=here, **mods)
        _state.update(mtimes=mt, ns=ns, cfg=cfg)
        return ns


def load_config(cfg) -> ModuleType:
    """The pipeline's config module, configured for `cfg`."""
    return load(cfg).config


def version_key(v: str) -> tuple:
    return tuple(int(x) for x in v.split(".") if x.isdigit())


@dataclass
class BuildDir:
    version: str            # folder name, e.g. 1.60.1.71139
    kind: str               # forever | sod_reference | beta | other
    path: Path
    wow_db: bool
    csv: bool               # db2_hotfixed/ present
    snapshots: list[str] = field(default_factory=list)   # db2_hotfixed.snapshot-<date>

    @property
    def build_id(self) -> int | None:
        tail = self.version.rsplit(".", 1)[-1]
        return int(tail) if tail.isdigit() else None


def classify(dm: ModuleType, name: str) -> str:
    parts = name.rsplit(".", 1)
    if (len(parts) == 2 and parts[1].isdigit()
            and dm.is_forever_build(name, int(parts[1]), warn=False)):
        return "forever"
    if re.match(dm.SOD_REFERENCE_VERSION_PATTERN, name):
        return "sod_reference"
    if name.startswith(dm.BETA_PRODUCT_CODE + "-"):
        return "beta"
    return "other"


def build_dirs(dm: ModuleType) -> list[BuildDir]:
    """Every build folder in out/, oldest first within a kind."""
    out_dir = Path(dm.OUT_DIR)
    found = []
    if out_dir.is_dir():
        for d in out_dir.iterdir():
            if not d.is_dir():
                continue
            snaps = sorted(p.name for p in d.iterdir()
                           if p.is_dir() and p.name.startswith("db2_hotfixed.snapshot-"))
            found.append(BuildDir(d.name, classify(dm, d.name), d, (d / "wow.db").is_file(),
                                  (d / "db2_hotfixed").is_dir(), snaps))
    found.sort(key=lambda b: (b.kind, version_key(b.version.split("-")[-1])))
    return found


def forever_builds(dm: ModuleType) -> list[BuildDir]:
    return [b for b in build_dirs(dm) if b.kind == "forever"]


def not_retained(dm: ModuleType) -> list[str]:
    """Forever versions of the live product captured in builds.json with no
    out/ folder. Beta-product entries are betas (not retained), never listed."""
    raw = dm.load_builds()
    have = {b.version for b in build_dirs(dm)}
    out = set()
    for entry in raw.values():
        v, bid = entry.get("version"), entry.get("buildId")
        if not v or not isinstance(bid, int):
            continue
        if dm.builds_entry_product(entry) != dm.PRODUCT_CODE:
            continue
        if dm.is_forever_build(v, bid, warn=False) and v not in have:
            out.add(v)
    return sorted(out, key=version_key)


def extracted_builds(dm: ModuleType) -> dict:
    """Forever, SoD-reference and other build folders, as doctor reports them."""
    forever, sod, other = [], [], []
    for b in build_dirs(dm):
        entry = {"version": b.version, "wow_db": b.wow_db}
        {"forever": forever, "sod_reference": sod}.get(b.kind, other).append(entry)
    return {"out_dir": str(dm.OUT_DIR), "forever": forever, "sod_reference": sod, "other": other}


def wowdbdefs_dir(dm: ModuleType) -> Path:
    return Path(dm.WOWDBDEFS_DIR)
