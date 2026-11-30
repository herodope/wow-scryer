"""The addon's .luacheckrc.

read_globals come from the API index the tools use (api.db): every Blizzard
`function` record, `Enum` and `Constants`, the FrameXML supplemental records
that are real globals (functions, tables, mixins, named frames, fonts,
GlobalStrings, colors; LEGACY `overload` records are left out) and
known_globals.txt. A dotted name adds its top-level table; a field of a Lua
standard table (string.split, table.wipe) becomes a field of that table.
The globals of the catalog libraries (data/libraries.toml) the addon embeds
in a library folder are read_globals too.

globals (writable) are the addon's own: SavedVariables and
SavedVariablesPerCharacter from its .toc, the names under
`## Intentional globals` in its .claude/CLAUDE.md, and SlashCmdList.

luacheck runs the file as Lua with the full standard library, so every name
written into it is a Lua identifier (common.IDENT) and nothing else from the
addon's files reaches it; a .toc entry that is not an identifier is left out.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from scryer.modules.addon import common

IDENT = common.IDENT
_STAMP = re.compile(r"[^\w.\- ]")
SUPP_GLOBAL_KINDS = ("function", "table", "mixin", "frame", "font", "globalstring", "color")
LUA_STD_TABLES = {"string", "table", "math", "os", "io", "coroutine", "debug", "package", "bit"}
ALWAYS_WRITABLE = ["SlashCmdList"]
FILE = ".luacheckrc"


def wow_globals(db: Path, known: Path) -> tuple[set, dict]:
    """(top-level read-only names, {std table: set of extra fields})."""
    names: set = set()
    fields: dict = {}

    def add(full: str) -> None:
        top, _, rest = full.replace(":", ".").partition(".")
        if not IDENT.match(top):
            return
        if top in LUA_STD_TABLES:
            field = rest.split(".")[0]
            if IDENT.match(field):
                fields.setdefault(top, set()).add(field)
        else:
            names.add(top)

    c = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        for kind, full in c.execute("SELECT kind, full FROM api"):
            if kind == "function":
                add(full)
            elif kind == "enumeration":
                names.add("Enum")
            elif kind == "constants":
                names.add("Constants")
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='supp'").fetchone():
            marks = ",".join("?" * len(SUPP_GLOBAL_KINDS))
            for (full,) in c.execute(f"SELECT full FROM supp WHERE kind IN ({marks})", SUPP_GLOBAL_KINDS):
                add(full)
    finally:
        c.close()
    try:
        for line in Path(known).read_text(encoding="ascii", errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                add(line)
    except OSError:
        pass
    return names, fields


def intentional_globals(addon_dir) -> list[str]:
    """Names under '## Intentional globals' in .claude/CLAUDE.md, one '- Name' per line."""
    path = common.claude_md(addon_dir)
    if not path.is_file():
        return []
    out, inside = [], False
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("#"):
            inside = line.strip().lower() == "## intentional globals"
            continue
        if inside:
            m = re.match(r"\s*[-*]\s*`?([A-Za-z_][A-Za-z0-9_]*)`?", line)
            if m:
                out.append(m.group(1))
    return out


def addon_globals(addon_dir) -> list[str]:
    names = list(ALWAYS_WRITABLE)
    toc = common.find_toc(addon_dir)
    if toc:
        meta, _ = common.parse_toc(toc)
        names += common.saved_variables(meta)
    names += intentional_globals(addon_dir)
    return sorted(set(names))


def _lua_list(names, indent="    ", per_line=6) -> str:
    items = [f'"{n}"' for n in sorted(names) if IDENT.match(n)]
    return "\n".join(indent + ", ".join(items[i:i + per_line]) + ","
                     for i in range(0, len(items), per_line))


def exclude_globs() -> list[str]:
    """Library folders at any depth below the addon (luacheck resolves these
    against the folder it runs in), plus spec/."""
    from scryer.modules.api.scan import LIB_DIRS
    return [g for d in LIB_DIRS for g in (f"{d}/**", f"**/{d}/**")] + ["spec/**"]


def library_globals(addon_dir) -> list[str]:
    """Globals set by the catalog libraries the addon embeds (LibStub,
    ChatThrottleLib): read-only for the addon's own code."""
    from scryer.modules.api import catalog
    return sorted(g for g in catalog.load().globals_for(addon_dir) if IDENT.match(g))


def render(addon_dir, db: Path, known: Path, build: str | None = None) -> str:
    read, fields = wow_globals(db, known)
    mine = addon_globals(addon_dir)
    libs = [g for g in library_globals(addon_dir) if g not in mine]
    read |= set(libs)
    read -= set(mine)
    build = _STAMP.sub("", build)[:64] if build else None
    std_ext = "\n".join(
        f"    {t} = {{ fields = {{ {', '.join(n + ' = {}' for n in sorted(fs))} }} }},"
        for t, fs in sorted(fields.items()))
    return f"""-- Generated by Scryer (scryer addon install). Do not edit: re-run the install,
-- or edit the .toc / the "## Intentional globals" list in .claude/CLAUDE.md.
-- Source: API index {build or '(no build stamp)'} (Blizzard functions, Enum, Constants,
-- FrameXML globals minus LEGACY records, known_globals.txt)
max_line_length = false
codes = true
ignore = {{ "212/self" }}
exclude_files = {{ {", ".join(f'"{g}"' for g in exclude_globs())} }}

-- the addon's own globals: SavedVariables + "## Intentional globals" in .claude/CLAUDE.md
globals = {{
{_lua_list(mine)}
}}

-- WoW extensions to Lua std tables
stds.wow_std_ext = {{
  read_globals = {{
{std_ext}
  }},
}}
std = "lua51+wow_std_ext" -- Lua 5.1 plus the WoW fields above

-- Forever API, FrameXML and runtime globals ({len(read)} names), plus the globals of
-- the catalog libraries embedded under a library folder: {", ".join(libs) or "none"}
read_globals = {{
{_lua_list(read)}
}}
"""


def _index(cfg) -> tuple[Path, Path, str | None]:
    from scryer.modules.api import paths as api_paths
    from scryer.modules.api.rebuild import read_stamps
    db = api_paths.index_path(cfg)
    return db, api_paths.KNOWN_GLOBALS, read_stamps(db).get("index_build")


def text_for(addon_dir, cfg) -> str:
    db, known, build = _index(cfg)
    return render(addon_dir, db, known, build)


def write(addon_dir, cfg, path: Path | None = None) -> Path:
    """Writes the .luacheckrc (to `path`, default the addon's own) if it changed."""
    path = Path(path) if path else Path(addon_dir) / FILE
    text = text_for(addon_dir, cfg)
    try:
        if path.read_text(encoding="ascii") == text:
            return path
    except (OSError, UnicodeDecodeError):
        pass
    with open(path, "w", encoding="ascii", errors="replace", newline="\n") as fh:
        fh.write(text)
    return path
