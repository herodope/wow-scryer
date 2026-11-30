"""The core library catalog (data/libraries.toml) and which catalog
libraries an addon embeds.

    load(path) -> Catalog
    Catalog.embedded(addon_dir) -> [Library]      found in the addon's library folders
    Catalog.globals_for(addon_dir) -> set         the globals those libraries set
    Catalog.library_for(rel_path) -> Library|None the library a file belongs to
    Catalog.reviewed_note(library, kind, api, file) -> str|None

A library counts as embedded when a folder with one of its `folders` names is
inside a library folder (scan.LIB_DIRS) below the addon root. A library the
addon loads only as a separate addon (## Dependencies, ## OptionalDeps) is not
detected.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from scryer.modules.api import paths

CATALOG = paths.DATA / "libraries.toml"


@dataclass
class Library:
    name: str
    folders: list[str]
    globals: list[str]
    release: str = ""
    forever_toc: str = ""
    forever_scan: str = ""
    docs: str = ""
    source: str = ""
    reviewed: list[dict] = field(default_factory=list)


@dataclass
class Catalog:
    index_build: str | None
    checked: str | None
    libraries: list[Library]

    def by_folder(self) -> dict[str, Library]:
        return {f: lib for lib in self.libraries for f in lib.folders}

    def embedded(self, addon_dir) -> list[Library]:
        from scryer.modules.api.scan import LIB_DIRS
        index = self.by_folder()
        found: dict[str, Library] = {}
        addon_dir = Path(addon_dir)
        for root, dirs, _ in os.walk(addon_dir):
            dirs[:] = [d for d in dirs if d != ".git"]
            rel = [p for p in os.path.relpath(root, addon_dir).split(os.sep) if p != "."]
            if not any(p in LIB_DIRS for p in rel):
                continue
            for d in dirs:
                if d in index:
                    found[index[d].name] = index[d]
        return [lib for lib in self.libraries if lib.name in found]

    def globals_for(self, addon_dir) -> set[str]:
        return {g for lib in self.embedded(addon_dir) for g in lib.globals}

    def library_for(self, rel_path: str) -> Library | None:
        """The catalog library a file path (relative to the addon) lies in:
        the innermost folder with a catalog folder name."""
        index = self.by_folder()
        parts = rel_path.replace("\\", "/").split("/")[:-1]
        for p in reversed(parts):
            if p in index:
                return index[p]
        return None

    @staticmethod
    def reviewed_note(lib: Library, kind: str, api: str, file: str) -> str | None:
        name = os.path.basename(file.replace("\\", "/"))
        for r in lib.reviewed:
            if r.get("kind") == kind and r.get("api") == api and r.get("file") == name:
                return r.get("note") or "reviewed"
        return None


def load(path: Path | None = None) -> Catalog:
    """The catalog; an empty one when the file is missing or unreadable."""
    try:
        data = tomllib.loads(Path(path or CATALOG).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return Catalog(None, None, [])
    meta = data.get("meta", {})
    libs = []
    for e in data.get("library", []):
        libs.append(Library(name=e["name"], folders=list(e.get("folders", [])),
                            globals=list(e.get("globals", [])), release=e.get("release", ""),
                            forever_toc=e.get("forever_toc", ""), forever_scan=e.get("forever_scan", ""),
                            docs=e.get("docs", ""), source=e.get("source", ""),
                            reviewed=list(e.get("reviewed", []))))
    return Catalog(meta.get("index_build"), meta.get("checked"), libs)
