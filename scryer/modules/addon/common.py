"""Shared pieces of the addon module: paths, the addon registry, the
interface number, .toc parsing and junctions.

The registry of the user's own addons is data_root/addons.json, written by
Scryer (scryer.toml stays hand-edited):

    {"addons": {"<Name>": {"path": ..., "link": ..., "managed_dirs": [...],
                           "managed_allow": [...], "managed_deny": [...]}}}

`link` is the junction Scryer made in the client AddOns folder (null when the
addon was installed without one). The managed_* lists are what the last
install wrote into the addon's .claude/settings.json, so the next install
replaces them instead of adding duplicates.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import unicodedata
from pathlib import Path

from scryer.core import winpaths

MODULE_DIR = Path(__file__).resolve().parent
REPO = MODULE_DIR.parents[2]          # the Scryer checkout
TEMPLATES = MODULE_DIR / "templates"
HOOKS = MODULE_DIR / "hooks"
REGISTRY = "addons.json"
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
# A Lua global name. Every name written into a .luacheckrc must match it:
# luacheck runs that file as Lua.
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Folder names install accepts. They are rendered into markdown and paths,
# so backticks, angle brackets, brackets and control characters are refused.
ADDON_DIR_RE = re.compile(r"^[\w!.+\- ]+$")


class AddonError(Exception):
    """A user-facing refusal: bad name, missing folder, unsafe delete."""


def canon(p) -> str:
    """Absolute path with an upper-case drive letter, so output does not depend
    on the drive-letter case a command was invoked with."""
    s = os.path.abspath(str(p))
    return s[0].upper() + s[1:] if len(s) > 1 and s[1] == ":" else s


def norm(p) -> str:
    """Forward-slash absolute path, as written into settings and rendered files."""
    return canon(p).replace("\\", "/")


def same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def claude_md(addon_dir) -> Path:
    """The addon's Scryer-managed project memory. It holds machine paths, so it
    lives under .claude/ (git-ignored), never in a root CLAUDE.md."""
    return Path(addon_dir) / ".claude" / "CLAUDE.md"


# --- config-derived locations -----------------------------------------------


def client_dir(cfg) -> Path | None:
    flavor = cfg.client if cfg is not None and cfg.client else winpaths.detect_client()
    return Path(flavor) if flavor else None


def addons_dir(cfg) -> Path | None:
    c = client_dir(cfg)
    return c / "Interface" / "AddOns" if c else None


def client_version(cfg) -> str | None:
    c = client_dir(cfg)
    cb = winpaths.client_build(c) if c else None
    return cb.version if cb else None


def interface(cfg, version: str | None = None) -> tuple[int | None, str]:
    """(## Interface number, where it came from). scryer.toml's `interface`
    (verified in game) wins; otherwise it is derived from the client version."""
    if cfg is not None and cfg.interface is not None:
        return cfg.interface, "scryer.toml"
    version = version or client_version(cfg)
    n = winpaths.interface_from_version(version) if version else None
    if n is None:
        return None, "not found: set interface in scryer.toml"
    return n, f"derived from client {version}, NOT verified in game"


def ui_source(cfg) -> Path | None:
    """The Forever UI source tree agents grep: the client dump the API index
    was built from (data_root/ui-source/<index build>), else the Gethe clone."""
    if cfg is None:
        return None
    from scryer.modules.api import paths as api_paths
    from scryer.modules.api.rebuild import read_stamps
    build = read_stamps(api_paths.index_path(cfg)).get("index_build")
    candidates = [api_paths.ui_source(cfg.data_root, build)] if build else []
    candidates.append(api_paths.gethe(cfg.data_root))
    for c in candidates:
        if (c / "Interface" / "AddOns").is_dir():
            return c
    return None


def projects_root(cfg) -> Path:
    if cfg is None or cfg.projects_root is None:
        raise AddonError("scryer.toml has no projects_root (the folder `scryer addon new` "
                         "creates addon projects in)")
    return Path(cfg.projects_root)


# --- registry -----------------------------------------------------------------


def registry_path(cfg) -> Path:
    return Path(cfg.data_root) / REGISTRY


def load_registry(cfg) -> dict:
    """{name: entry}. A missing file is an empty registry."""
    try:
        raw = json.loads(registry_path(cfg).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise AddonError(f"{registry_path(cfg)} is unreadable: {exc}") from exc
    return dict(raw.get("addons", {}))


def save_registry(cfg, addons: dict) -> None:
    path = registry_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"addons": dict(sorted(addons.items()))}, indent=2) + "\n",
                   encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def find_addon(cfg, path) -> tuple[str, Path] | None:
    """(name, project dir) of the registered addon that contains path. realpath
    resolves the AddOns junction, so either spelling matches."""
    rp = os.path.normcase(os.path.realpath(path))
    for name, info in load_registry(cfg).items():
        root = os.path.normcase(os.path.realpath(info["path"]))
        if rp == root or rp.startswith(root + os.sep):
            return name, Path(info["path"])
    return None


# --- .toc -----------------------------------------------------------------------


def find_toc(addon_dir) -> Path | None:
    addon_dir = Path(addon_dir)
    exact = addon_dir / f"{addon_dir.name}.toc"
    if exact.is_file():
        return exact
    tocs = sorted(p for p in addon_dir.iterdir() if p.suffix == ".toc") if addon_dir.is_dir() else []
    return tocs[0] if tocs else None


def parse_toc(path) -> tuple[dict, list[str]]:
    meta, files = {}, []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("##"):
            m = re.match(r"##\s*([^:]+):\s*(.*)", line)
            if m:
                meta[m.group(1).strip()] = m.group(2).strip()
        elif line and not line.startswith("#"):
            files.append(line.replace("\\", "/"))
    return meta, files


def toc_list(meta: dict, key: str) -> list[str]:
    return [x.strip() for x in meta.get(key, "").split(",") if x.strip()]


def saved_variables_raw(meta: dict) -> list[str]:
    return toc_list(meta, "SavedVariables") + toc_list(meta, "SavedVariablesPerCharacter")


def saved_variables(meta: dict) -> list[str]:
    """The .toc's SavedVariables that are Lua identifiers; anything else is dropped."""
    return [x for x in saved_variables_raw(meta) if IDENT.match(x)]


def toc_text(text, limit: int = 200) -> str:
    """A .toc value made safe to quote in a markdown code span: one line, no
    control or format characters, no backticks or angle brackets (which could
    close the code span or forge a managed-block marker), capped at `limit`.
    The .toc is the addon author's text; this keeps it data, not markup."""
    s = str(text or "").splitlines()[0] if str(text or "").strip() else ""
    s = "".join(" " if unicodedata.category(c)[0] in "CZ" and c != " " else c for c in s)
    s = " ".join(s.replace("`", "'").replace("<", "(").replace(">", ")").split())
    return s if len(s) <= limit else s[:limit - 3] + "..."


def set_toc_interface(addon_dir, number: int, dry: bool = False) -> str | None:
    """Rewrites the .toc's ## Interface line. Returns the old value when it
    differed (and was, or with dry=True would be, rewritten), else None."""
    toc = find_toc(addon_dir)
    if toc is None:
        return None
    text = toc.read_text(encoding="utf-8")
    m = re.search(r"^##\s*Interface:(.*)$", text, flags=re.M)
    if not m or m.group(1).strip() == str(number):
        return None
    if not dry:
        new = text[:m.start()] + f"## Interface: {number}" + text[m.end():]
        toc.write_text(new, encoding="utf-8", newline="\n")
    return m.group(1).strip()


# --- junctions ------------------------------------------------------------------


def is_junction(p) -> bool:
    return os.path.isjunction(p)


def junction_target(p) -> str:
    t = os.readlink(p)
    return t[4:] if t.startswith("\\\\?\\") else t


def make_junction(link, target) -> None:
    """Creates a directory junction without a shell: CPython's
    _winapi.CreateJunction (what its own test suite uses), so cmd
    metacharacters in a path (& ^ %) are never interpreted."""
    import _winapi
    try:
        _winapi.CreateJunction(os.path.abspath(target), os.path.abspath(link))
    except OSError as exc:
        raise AddonError(f"could not create the junction {link} -> {target}: {exc}") from exc
    if not is_junction(link):
        raise AddonError(f"could not create the junction {link} -> {target}")


def remove_junction(link, expected_target=None) -> bool:
    """Removes a junction, never its target. False when link is not a junction
    or points somewhere other than expected_target."""
    if not is_junction(link):
        return False
    if expected_target is not None and not same_path(junction_target(link), expected_target):
        return False
    os.rmdir(link)
    return True


def run(cmd, **kw) -> subprocess.CompletedProcess:
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(cmd, **kw)
