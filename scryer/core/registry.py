"""Module registry.

A module is a folder with a `module.toml`:

    name = "api"
    version = "0.0.1"          # must equal scryer.__version__
    status = "active"          # active | parked
    description = "..."
    requires = ["data"]        # other modules that must be active
    tools = ["api_lookup"]     # every MCP tool the module registers
    skills = ["api"]
    binaries = ["luacheck"]    # executables it uses; reported by doctor
    long_running = false       # true: work that runs for minutes (sim)
    instructions = "..."       # optional: a line added to the MCP server
                               # instructions while the module is active

Built-in modules live in scryer/modules/<name>/. `[modules] extra_paths` in
scryer.toml adds more: each entry is a module folder or a folder of them. An
elevated (administrator) Scryer loads built-in modules only: scryer.toml and
the folders it names may be writable by other accounts, and their code would
run as administrator.

States:
- parked:   status = "parked". Registers nothing, whatever the config says.
- disabled: turned off in scryer.toml `[modules]`, or by SCRYER_MODULE_<NAME>.
- blocked:  a required module is not active, or the requirements form a cycle.
- invalid:  the manifest or the module code is broken.
- active:   everything else. Its code is imported and its `register(host)` runs.

Active module code is a Python package: `scryer.modules.<name>` for built-in
modules, the folder's `__init__.py` for extra ones. It defines
`register(host)` and declares each tool through `host.tool(...)`.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Callable, Mapping

import scryer

BUILTIN_DIR = Path(__file__).resolve().parent.parent / "modules"
MANIFEST = "module.toml"
STATUSES = ("active", "parked")
STATES = ("active", "parked", "disabled", "blocked", "invalid")

_LIST_KEYS = ("requires", "tools", "skills", "binaries")
_KNOWN = frozenset(("name", "version", "status", "description", "long_running", "instructions")
                   + _LIST_KEYS)


class ManifestError(Exception):
    pass


@dataclass(frozen=True)
class ModuleSpec:
    name: str
    version: str
    status: str
    description: str
    requires: tuple[str, ...]
    tools: tuple[str, ...]
    skills: tuple[str, ...]
    binaries: tuple[str, ...]
    long_running: bool
    path: Path
    builtin: bool
    instructions: str = ""


@dataclass
class ModuleState:
    spec: ModuleSpec | None     # None when the manifest could not be parsed
    state: str
    reason: str = ""
    path: Path | None = None

    @property
    def name(self) -> str:
        return self.spec.name if self.spec else (self.path.name if self.path else "?")


@dataclass
class Registry:
    modules: dict[str, ModuleState] = field(default_factory=dict)
    invalid: list[ModuleState] = field(default_factory=list)   # unparseable or duplicate
    warnings: list[str] = field(default_factory=list)

    def active(self) -> list[ModuleSpec]:
        return [m.spec for m in self.modules.values() if m.state == "active"]

    def all(self) -> list[ModuleState]:
        return sorted(self.modules.values(), key=lambda m: m.name) + self.invalid


def parse_manifest(path: Path, builtin: bool = False) -> ModuleSpec:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ManifestError(f"{path}: {exc}") from exc
    unknown = sorted(set(raw) - _KNOWN)
    if unknown:
        raise ManifestError(f"{path}: unknown keys {unknown}")
    for key in ("name", "version", "status"):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise ManifestError(f"{path}: '{key}' must be a non-empty string")
    if raw["status"] not in STATUSES:
        raise ManifestError(f"{path}: status must be one of {STATUSES}")
    if raw["name"] != path.parent.name:
        raise ManifestError(f"{path}: name {raw['name']!r} does not match its "
                            f"folder {path.parent.name!r}")
    lists = {}
    for key in _LIST_KEYS:
        v = raw.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ManifestError(f"{path}: '{key}' must be a list of strings")
        lists[key] = tuple(v)
    lr = raw.get("long_running", False)
    if not isinstance(lr, bool):
        raise ManifestError(f"{path}: 'long_running' must be true or false")
    desc = raw.get("description", "")
    if not isinstance(desc, str):
        raise ManifestError(f"{path}: 'description' must be a string")
    instr = raw.get("instructions", "")
    if not isinstance(instr, str):
        raise ManifestError(f"{path}: 'instructions' must be a string")
    if raw["status"] == "parked" and lists["tools"]:
        raise ManifestError(f"{path}: a parked module declares no tools")
    return ModuleSpec(name=raw["name"], version=raw["version"], status=raw["status"],
                      description=desc, long_running=lr, path=path.parent,
                      builtin=builtin, instructions=instr.strip(), **lists)


def _manifests(folder: Path) -> list[Path]:
    """module.toml files in `folder` itself or in its direct subfolders."""
    if (folder / MANIFEST).is_file():
        return [folder / MANIFEST]
    if not folder.is_dir():
        return []
    return sorted(p / MANIFEST for p in folder.iterdir() if (p / MANIFEST).is_file())


def is_elevated() -> bool:
    """True when this process runs as administrator. Fails closed: if the
    check itself fails, the process is treated as elevated."""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return True


def discover(modules_config: Mapping[str, bool] | None = None,
             extra_paths: tuple[Path, ...] = (),
             builtin_dir: Path = BUILTIN_DIR,
             from_env: frozenset[str] = frozenset()) -> Registry:
    """Find every module and resolve its state. `from_env` names the modules
    whose switch came from a SCRYER_MODULE_<NAME> variable, not the file."""
    modules_config = dict(modules_config or {})
    reg = Registry()
    sources = [(p, True) for p in _manifests(builtin_dir)]
    if extra_paths and is_elevated():
        reg.warnings.append(
            "running as administrator: the extra_paths modules of scryer.toml are not loaded "
            "(their code would run as administrator)")
        extra_paths = ()
    for extra in extra_paths:
        found = _manifests(Path(extra))
        if not found:
            reg.warnings.append(f"extra path {extra} holds no {MANIFEST}")
        sources += [(p, False) for p in found]

    for manifest, builtin in sources:
        try:
            spec = parse_manifest(manifest, builtin=builtin)
        except ManifestError as exc:
            reg.invalid.append(ModuleState(None, "invalid", str(exc), manifest.parent))
            continue
        if spec.name in reg.modules:
            first = reg.modules[spec.name].spec.path
            reg.invalid.append(ModuleState(spec, "invalid",
                                           f"duplicate module name; {first} is used", spec.path))
            continue
        if spec.status == "parked":
            state = ModuleState(spec, "parked", "planned; registers nothing")
        elif modules_config.get(spec.name, True) is False:
            state = ModuleState(spec, "disabled", (
                f"turned off by SCRYER_MODULE_{spec.name.upper()}=false (a launcher setting, "
                "such as the Claude Desktop extension's switch)" if spec.name in from_env
                else "turned off in scryer.toml [modules]"))
        elif spec.version != scryer.__version__:
            state = ModuleState(spec, "invalid", f"version {spec.version} does not "
                                f"match scryer {scryer.__version__}")
        else:
            state = ModuleState(spec, "active")
        reg.modules[spec.name] = state

    for name in modules_config:
        if name not in reg.modules:
            reg.warnings.append(f"scryer.toml [modules] names unknown module {name!r}")

    _resolve_requires(reg)
    return reg


def _resolve_requires(reg: Registry) -> None:
    """Block active modules whose requirements are not active, to a fixed point."""
    changed = True
    while changed:
        changed = False
        for st in reg.modules.values():
            if st.state != "active":
                continue
            for req in st.spec.requires:
                dep = reg.modules.get(req)
                if dep is None:
                    st.state, st.reason = "blocked", f"requires unknown module {req!r}"
                elif dep.state != "active":
                    st.state, st.reason = "blocked", f"requires {req!r}, which is {dep.state}"
                else:
                    continue
                changed = True
                break
    # Cycles among otherwise active modules.
    for st in reg.modules.values():
        if st.state == "active" and _in_cycle(st.spec.name, reg):
            st.state, st.reason = "blocked", "requirements form a cycle"


def _in_cycle(start: str, reg: Registry) -> bool:
    seen, stack = set(), list(reg.modules[start].spec.requires)
    while stack:
        n = stack.pop()
        if n == start:
            return True
        if n in seen or n not in reg.modules or reg.modules[n].spec is None:
            continue
        seen.add(n)
        stack.extend(reg.modules[n].spec.requires)
    return False


# --- module code --------------------------------------------------------------


@dataclass(frozen=True)
class ToolDef:
    module: str
    name: str
    fn: Callable
    description: str
    read_only: bool
    always_load: bool
    title: str | None = None


class ToolHost:
    """Passed to a module's register(). Records tools; the server adds them."""

    def __init__(self, module: str, context: object = None):
        self.module = module
        self.context = context          # the core Context (config, registry)
        self.tools: list[ToolDef] = []

    def tool(self, name: str, description: str, *, read_only: bool = True,
             always_load: bool = False, title: str | None = None):
        def deco(fn):
            self.tools.append(ToolDef(self.module, name, fn, description,
                                      read_only, always_load, title))
            return fn
        return deco


def import_module_code(spec: ModuleSpec) -> ModuleType:
    if spec.builtin:
        return importlib.import_module(f"scryer.modules.{spec.name}")
    init = spec.path / "__init__.py"
    if not init.is_file():
        raise ImportError(f"{spec.path} has no __init__.py")
    modname = f"scryer_ext_{spec.name}"
    ispec = importlib.util.spec_from_file_location(
        modname, init, submodule_search_locations=[str(spec.path)])
    mod = importlib.util.module_from_spec(ispec)
    sys.modules[modname] = mod
    ispec.loader.exec_module(mod)
    return mod


def collect_tools(reg: Registry, context: object = None) -> list[ToolDef]:
    """Import every active module and gather its tools.

    A module whose code fails to import, has no register(), or registers a tool
    set different from its manifest's `tools` is marked invalid and
    contributes nothing.
    """
    out: list[ToolDef] = []
    seen: dict[str, str] = {}
    for spec in reg.active():
        st = reg.modules[spec.name]
        host = ToolHost(spec.name, context)
        try:
            mod = import_module_code(spec)
            register = getattr(mod, "register", None)
            if not callable(register):
                raise ImportError("module code defines no register(host)")
            register(host)
        except Exception as exc:  # noqa: BLE001 - any failure invalidates the module
            st.state, st.reason = "invalid", f"code failed to load: {type(exc).__name__}: {exc}"
            continue
        got = [t.name for t in host.tools]
        if sorted(got) != sorted(spec.tools) or len(set(got)) != len(got):
            st.state, st.reason = "invalid", (
                f"registers tools {sorted(got)} but module.toml lists {sorted(spec.tools)}")
            continue
        clash = [n for n in got if n in seen]
        if clash:
            st.state, st.reason = "invalid", f"tool names {clash} already registered by {seen[clash[0]]}"
            continue
        for t in host.tools:
            seen[t.name] = spec.name
        out.extend(host.tools)
    # Requirements may now be broken by a module that failed to load.
    _resolve_requires(reg)
    active = {s.name for s in reg.active()}
    return [t for t in out if t.module in active]
