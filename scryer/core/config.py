"""User configuration: scryer.toml.

Lookup order, first hit wins:

1. the file named by `SCRYER_CONFIG` (must exist)
2. `%SCRYER_DATA_ROOT%\\scryer.toml`
3. `%LOCALAPPDATA%\\scryer\\scryer.toml`

`data_root` is `SCRYER_DATA_ROOT` when set, else the file's `data_root`, else
the folder holding the config file. With no file, everything takes its
default and doctor says so.

Launchers (the Claude Code plugin, the Claude Desktop extension) pass their
options as environment variables, which win over the file: `SCRYER_DATA_ROOT`,
`SCRYER_CLIENT`, `SCRYER_HOTFIX_AUTO_CAPTURE` = true|false, and
`SCRYER_MODULE_<NAME>` = true|false per module. An empty value, or a `${...}`
placeholder a launcher left unsubstituted, counts as unset.

Relative paths in the file
resolve against the file's folder. Unknown keys are warnings, not errors;
wrong types are errors. See scryer.example.toml for every key.
"""
from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from scryer.core import winpaths

CONFIG_NAME = "scryer.toml"
CONFIG_ENV = "SCRYER_CONFIG"
DATA_ROOT_ENV = "SCRYER_DATA_ROOT"
CLIENT_ENV = "SCRYER_CLIENT"
AUTO_CAPTURE_ENV = "SCRYER_HOTFIX_AUTO_CAPTURE"
MODULE_ENV_PREFIX = "SCRYER_MODULE_"
_TRUE, _FALSE = ("true", "1", "yes", "on"), ("false", "0", "no", "off")
DEFAULT_WTL_URL = "http://localhost:5080"
DEFAULT_PROFILE = "default"
DEFAULT_LOGS_CACHE_MB = 200

_PATH_KEYS = ("data_root", "client", "python", "luacheck", "projects_root", "findings")
_STR_KEYS = ("wtl_url", "profile")
_BOOL_KEYS = ("hotfix_auto_capture",)
_INT_KEYS = ("logs_cache_mb",)
_TABLE_KEYS = ("modules",)
KNOWN_KEYS = frozenset(_PATH_KEYS + _STR_KEYS + _BOOL_KEYS + _INT_KEYS + _TABLE_KEYS + ("interface",))


class ConfigError(Exception):
    """scryer.toml is unreadable or has a value of the wrong type."""


@dataclass(frozen=True)
class Config:
    path: Path | None               # the file loaded; None when running on defaults
    found_by: str                   # how the file was found, or why none was
    data_root: Path
    client: Path | None             # Forever flavor folder; None = auto-detect
    wtl_url: str
    python: Path                    # interpreter for the pipeline scripts (scryer/datamine/)
    luacheck: Path | None
    projects_root: Path | None      # where `scryer addon new` creates addon projects
    findings: Path | None           # findings record check_findings.py re-checks; None = none
    profile: str
    interface: int | None           # verified in-game value; None = derive
    modules: Mapping[str, bool]     # module name -> enabled
    extra_paths: tuple[Path, ...]   # extra module folders
    warnings: tuple[str, ...] = field(default=())
    modules_from_env: frozenset[str] = field(default=frozenset())  # switched by SCRYER_MODULE_*
    hotfix_auto_capture: bool = False   # capture DBCache.bin on every Scryer call (opt-in)
    logs_cache_mb: int = DEFAULT_LOGS_CACHE_MB  # Warcraft Logs answers kept on disk; 0 = none


def env_value(env: Mapping[str, str], key: str) -> str | None:
    """A launcher-set environment value, or None when it is unset, empty or an
    unsubstituted `${...}` placeholder."""
    v = (env.get(key) or "").strip()
    if not v or (v.startswith("${") and v.endswith("}")):
        return None
    return v


def find_config(env: Mapping[str, str] | None = None) -> tuple[Path | None, str]:
    """(path or None, how it was found or where it was looked for)."""
    env = os.environ if env is None else env
    explicit = env_value(env, CONFIG_ENV)
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            raise ConfigError(f"{CONFIG_ENV} names {p}, which does not exist")
        return p, f"{CONFIG_ENV}"
    looked = []
    root = env_value(env, DATA_ROOT_ENV)
    if root:
        p = Path(root) / CONFIG_NAME
        if p.is_file():
            return p, f"{DATA_ROOT_ENV}"
        looked.append(str(p))
    p = _default_root(env) / CONFIG_NAME
    if p.is_file():
        return p, "default location"
    looked.append(str(p))
    return None, "no scryer.toml at " + " or ".join(looked)


def _default_root(env: Mapping[str, str]) -> Path:
    base = env.get("LOCALAPPDATA")
    return Path(base) / "scryer" if base else winpaths.default_data_root()


def load(path: Path | None = None, env: Mapping[str, str] | None = None) -> Config:
    """Load the config at `path`, or find one with find_config()."""
    env = os.environ if env is None else env
    if path is None:
        path, found_by = find_config(env)
    else:
        path, found_by = Path(path), "given path"
    raw: dict = {}
    if path is not None:
        try:
            # utf-8-sig: Windows tools (PowerShell 5.1, older Notepad) write a BOM.
            raw = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
        except OSError as exc:
            raise ConfigError(f"cannot read {path}: {exc}") from exc
        except tomllib.TOMLDecodeError as exc:
            hint = (". Windows paths need single quotes: client = 'C:\\...'"
                    if "\\" in str(exc) or "escape" in str(exc).lower() else "")
            raise ConfigError(f"{path} is not valid TOML: {exc}{hint}") from exc
    return from_dict(raw, path=path, found_by=found_by, env=env)


def from_dict(raw: dict, *, path: Path | None = None, found_by: str = "dict",
              env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    base = Path(path).resolve().parent if path is not None else None
    warnings = [f"unknown key {k!r}" for k in sorted(raw) if k not in KNOWN_KEYS]

    def get_path(key: str) -> Path | None:
        v = raw.get(key)
        if v is None or v == "":
            return None
        if not isinstance(v, str):
            raise ConfigError(f"{key} must be a string path, not {type(v).__name__}")
        p = Path(os.path.expandvars(v))
        if not p.is_absolute() and base is not None:
            p = base / p
        return p

    def get_str(key: str, default: str) -> str:
        v = raw.get(key, default)
        if not isinstance(v, str) or not v:
            raise ConfigError(f"{key} must be a non-empty string")
        return v

    # SCRYER_DATA_ROOT wins over the file's data_root, as every launcher option
    # does; without either, the config file's folder, else the default location.
    env_root = env_value(env, DATA_ROOT_ENV)
    if env_root:
        data_root = Path(os.path.expandvars(env_root))
    else:
        data_root = get_path("data_root") or (Path(path).resolve().parent if path is not None
                                              else _default_root(env))

    interface = raw.get("interface")
    if interface is not None and (isinstance(interface, bool) or not isinstance(interface, int)):
        raise ConfigError("interface must be an integer such as 16001")

    modules_raw = raw.get("modules", {})
    if not isinstance(modules_raw, dict):
        raise ConfigError("[modules] must be a table")
    modules: dict[str, bool] = {}
    extra: list[Path] = []
    for k, v in modules_raw.items():
        if k == "extra_paths":
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ConfigError("[modules] extra_paths must be a list of paths")
            for x in v:
                p = Path(os.path.expandvars(x))
                extra.append(base / p if not p.is_absolute() and base else p)
        elif isinstance(v, bool):
            modules[k] = v
        else:
            raise ConfigError(f"[modules] {k} must be true or false")
    from_env = set()
    for key in sorted(env):
        if not key.upper().startswith(MODULE_ENV_PREFIX):
            continue
        v = (env_value(env, key) or "").lower()
        if v in _TRUE or v in _FALSE:
            name = key[len(MODULE_ENV_PREFIX):].lower()
            modules[name] = v in _TRUE
            from_env.add(name)
        elif v:
            warnings.append(f"{key.upper()}={env[key]!r} is not true or false; ignored")
    env_client = env_value(env, CLIENT_ENV)

    auto_capture = raw.get("hotfix_auto_capture", False)
    if not isinstance(auto_capture, bool):
        raise ConfigError("hotfix_auto_capture must be true or false")
    cache_mb = raw.get("logs_cache_mb", DEFAULT_LOGS_CACHE_MB)
    if isinstance(cache_mb, bool) or not isinstance(cache_mb, int) or cache_mb < 0:
        raise ConfigError("logs_cache_mb must be a whole number of megabytes, 0 or more")
    env_auto = (env_value(env, AUTO_CAPTURE_ENV) or "").lower()
    if env_auto in _TRUE or env_auto in _FALSE:
        auto_capture = env_auto in _TRUE
    elif env_auto:
        warnings.append(f"{AUTO_CAPTURE_ENV}={env[AUTO_CAPTURE_ENV]!r} is not true or false; ignored")

    return Config(
        path=Path(path) if path is not None else None,
        found_by=found_by,
        data_root=data_root,
        client=Path(os.path.expandvars(env_client)) if env_client else get_path("client"),
        wtl_url=get_str("wtl_url", DEFAULT_WTL_URL).rstrip("/"),
        python=get_path("python") or Path(sys.executable),
        luacheck=get_path("luacheck"),
        projects_root=get_path("projects_root"),
        findings=get_path("findings"),
        profile=get_str("profile", DEFAULT_PROFILE),
        interface=interface,
        modules=modules,
        extra_paths=tuple(extra),
        warnings=tuple(warnings),
        modules_from_env=frozenset(from_env),
        hotfix_auto_capture=auto_capture,
        logs_cache_mb=cache_mb,
    )
