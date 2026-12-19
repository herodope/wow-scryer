"""The ScryerSnapshot addon in the client's AddOns folder: status, install, remove.

Install copies the shipped folder (store.ADDON_DIR) into
<client>/Interface/AddOns/ScryerSnapshot and writes the configured ## Interface
into the copy's .toc; the shipped files are never written. A marker file in
the copy lists every file it installed with its SHA-256, so status can tell
an up-to-date copy from an outdated or hand-edited one, and remove deletes
only those files. A folder of that name without the marker is never replaced
or deleted. A directory junction of that name (how earlier versions
installed) is replaced by the copy; removing a junction never touches the
folder it points at.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import store as S

MARKER = ".scryer-install.json"
TOC = f"{S.SNAPSHOT}.toc"


def _common():
    from scryer.modules.addon import common
    return common


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def toc_value(folder: Path, field: str) -> str | None:
    try:
        text = (Path(folder) / TOC).read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(rf"^##\s*{re.escape(field)}:(.*)$", text, flags=re.M)
    return m.group(1).strip() if m else None


def shipped_files(interface: int | None) -> dict[str, bytes]:
    """{relative path: bytes as installed}: the shipped files, the .toc with
    the given ## Interface."""
    out = {}
    for p in sorted(S.ADDON_DIR.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.name == MARKER:
            continue
        rel = p.relative_to(S.ADDON_DIR).as_posix()
        data = p.read_bytes()
        if rel == TOC and interface is not None:
            text = data.decode("utf-8")
            text = re.sub(r"^##\s*Interface:.*$", f"## Interface: {interface}", text, count=1,
                          flags=re.M)
            data = text.encode("utf-8")
        out[rel] = data
    return out


def _read_marker(folder: Path) -> dict | None:
    try:
        m = json.loads((folder / MARKER).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"files": {}, "unreadable": True}
    if not isinstance(m, dict) or not isinstance(m.get("files"), dict):
        return {"files": {}, "unreadable": True}
    return m


def _inside(folder: Path, rel: str) -> Path | None:
    """folder/rel when it stays inside folder (the marker is a file on disk,
    so its paths are checked before anything is deleted), else None."""
    p = (folder / rel).resolve()
    root = folder.resolve()
    return p if p != root and root in p.parents else None


def _modified(folder: Path, marker: dict) -> list[str]:
    """Marker files that are missing or no longer hold the installed bytes."""
    out = []
    for rel, h in sorted(marker.get("files", {}).items()):
        p = _inside(folder, rel)
        try:
            same = p is not None and _sha(p.read_bytes()) == h
        except OSError:
            same = False
        if not same:
            out.append(rel)
    return out


def _target(cfg) -> tuple[Path | None, int | None, str]:
    common = _common()
    addons = common.addons_dir(cfg)
    n, src = common.interface(cfg)
    return (addons / S.SNAPSHOT if addons else None), n, src


def status(cfg) -> dict:
    """kind: None (missing), "copy" (installed by Scryer), "link" (a junction,
    the earlier install), "foreign" (a folder Scryer did not install).
    installed: the game finds an addon there. problems: what to fix."""
    common = _common()
    path, n, _ = _target(cfg)
    shipped_version = toc_value(S.ADDON_DIR, "Version")
    st = {"shipped": str(S.ADDON_DIR), "version": shipped_version, "path": str(path) if path else None,
          "kind": None, "installed": False, "installed_version": None, "interface": n,
          "modified": [], "outdated": False, "problems": []}
    if path is None:
        st["problems"].append("no client folder: set client in scryer.toml")
        return st
    if common.is_junction(path):
        target = common.junction_target(path)
        st.update(kind="link", target=target, installed=(Path(target) / TOC).is_file(),
                  installed_version=toc_value(Path(target), "Version"))
        st["problems"].append(f"{path} is a link to {target} (an earlier install); run `scryer "
                              f"characters addon install` to replace the link with a copy (the "
                              f"folder it points at is not touched)")
        return st
    if not path.exists():
        return st
    if not path.is_dir():
        st["problems"].append(f"{path} is a file, not an addon folder; delete it, then install")
        return st
    st["installed_version"] = toc_value(path, "Version")
    st["installed"] = (path / TOC).is_file()
    marker = _read_marker(path)
    if marker is None:
        st["kind"] = "foreign"
        st["problems"].append(f"{path} is a folder Scryer did not install (version "
                              f"{st['installed_version']}, shipped {shipped_version}); install "
                              f"never replaces it: delete or rename it, then run `scryer "
                              f"characters addon install`")
        return st
    st["kind"] = "copy"
    if marker.get("unreadable"):
        st["problems"].append(f"{path / MARKER} is unreadable; run `scryer characters addon "
                              f"install` to reinstall")
        st["outdated"] = True
        return st
    st["modified"] = _modified(path, marker)
    expected = {rel: _sha(b) for rel, b in shipped_files(n).items()}
    st["outdated"] = expected != marker["files"]
    if st["modified"]:
        st["problems"].append(f"changed since install: {', '.join(st['modified'])}; `scryer "
                              f"characters addon install --force` puts the shipped files back")
    if st["outdated"]:
        why = []
        if st["installed_version"] != shipped_version:
            why.append(f"installed version {st['installed_version']}, shipped {shipped_version}")
        if n is not None and toc_value(path, "Interface") != str(n):
            why.append(f"## Interface {toc_value(path, 'Interface')}, the client's is {n}")
        if not why:
            why.append("the shipped files changed")
        st["problems"].append(f"out of date ({'; '.join(why)}): run `scryer characters addon "
                              f"install` to update it")
    return st


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _delete_listed(folder: Path, rels) -> None:
    for rel in rels:
        p = _inside(folder, rel)
        if p is not None and p.is_file():
            p.unlink()


def _prune_empty(folder: Path) -> None:
    """Removes empty subfolders, deepest first, and folder itself when empty."""
    for d in sorted((p for p in folder.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        try:
            d.rmdir()
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def install(cfg, force: bool = False) -> dict:
    common = _common()
    path, n, src = _target(cfg)
    if path is None or not path.parent.is_dir():
        raise S.CharacterError(f"no AddOns folder at {path.parent if path else None}: set client "
                               f"in scryer.toml")
    st = status(cfg)
    out = {"path": str(path), "source": str(S.ADDON_DIR), "version": st["version"], "notes": []}
    old_files: dict = {}
    if st["kind"] == "link":
        common.remove_junction(path)
        out["notes"].append(f"replaced the link to {st['target']} with a copy (that folder is "
                            f"not touched)")
    elif st["kind"] == "foreign":
        raise S.CharacterError(f"{path} is a folder Scryer did not install; Scryer never replaces "
                               f"one. Delete or rename it, then run install again")
    elif st["kind"] == "copy":
        if st["modified"] and not force:
            raise S.CharacterError(f"files changed since install: {', '.join(st['modified'])}. "
                                   f"`scryer characters addon install --force` replaces them")
        if not st["outdated"] and not st["modified"]:
            out["result"] = "already installed"
            return out
        old_files = (_read_marker(path) or {}).get("files", {})
    elif path.exists():
        raise S.CharacterError(f"{path} is a file, not an addon folder; delete it, then install")
    files = shipped_files(n)
    _delete_listed(path, [rel for rel in old_files if rel not in files])
    for rel, data in files.items():
        _write(path / rel, data)
    marker = {"module": "characters", "addon": S.SNAPSHOT, "version": st["version"],
              "interface": n, "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              "files": {rel: _sha(b) for rel, b in files.items()}}
    _write(path / MARKER, (json.dumps(marker, indent=1) + "\n").encode("utf-8"))
    out["result"] = "updated" if st["kind"] == "copy" else "installed"
    if n is None:
        out["notes"].append(f"## Interface left at the shipped {toc_value(S.ADDON_DIR, 'Interface')}"
                            f" ({src})")
    else:
        out["notes"].append(f"## Interface {n} ({src})")
    out["notes"].append("restart the game so it loads the addon's files")
    return out


def remove(cfg, force: bool = False) -> dict:
    common = _common()
    path, _, _ = _target(cfg)
    st = status(cfg)
    if st["kind"] == "link":
        target = st["target"]
        common.remove_junction(path)
        return {"result": "removed", "path": str(path),
                "notes": [f"removed the link only; {target} is not touched"]}
    if st["kind"] == "foreign":
        raise S.CharacterError(f"{path} is a folder Scryer did not install; nothing removed")
    if st["kind"] != "copy":
        raise S.CharacterError(f"no ScryerSnapshot install at {path}; nothing removed")
    if st["modified"] and not force:
        raise S.CharacterError(f"files changed since install: {', '.join(st['modified'])}. "
                               f"`scryer characters addon remove --force` deletes them too")
    marker = _read_marker(path) or {}
    _delete_listed(path, marker.get("files", {}))
    (path / MARKER).unlink(missing_ok=True)
    _prune_empty(path)
    out = {"result": "removed", "path": str(path), "notes": []}
    if path.exists():
        left = sorted(p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file())
        out["notes"].append(f"kept files Scryer did not install: {', '.join(left)}")
    return out
