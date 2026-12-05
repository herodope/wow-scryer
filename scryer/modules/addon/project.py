"""Addon project lifecycle: new, remove, update, relink.

    new     <projects_root>/<Name> from templates/addon, git init, install,
            first commit (the pre-commit hook runs on it), junction into the
            client AddOns folder. Refuses, before writing anything, if the folder
            or the AddOns name exists or git has no user identity.
    remove  removes the junction (only a junction to this project) and the
            registry entry; delete=True also deletes the project folder, only
            for a registered addon whose folder is a direct child of
            projects_root and still holds a .toc. A refused delete changes
            nothing.
    update  sets every registered addon's ## Interface to the configured
            number and re-installs each one.
    relink  after `client` changed in scryer.toml: junctions every registered
            addon into the configured AddOns folder and removes the junctions
            in the old one.

Third-party addons in the AddOns folder are never touched: only junctions
that point at a registered project are created or removed.
"""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from scryer.modules.addon import common, install


def _render(template: str, subs: dict) -> str:
    text = (common.TEMPLATES / "addon" / template).read_text(encoding="utf-8")
    for k, v in subs.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def new(cfg, name: str, notes: str = "", author: str = "", link: bool = True,
        active: set[str] | None = None) -> dict:
    if not common.NAME_RE.match(name):
        raise common.AddonError("addon name must be an identifier (letters, digits, _; starts with a letter)")
    for s in (notes, author):
        if not s.isascii():
            raise common.AddonError("notes and author must be ASCII")
    number, source = common.interface(cfg)
    if number is None:
        raise common.AddonError(f"no interface number ({source})")
    root = common.projects_root(cfg)
    if not root.is_dir():
        raise common.AddonError(f"projects_root {root} does not exist")
    project = root / name
    ad = common.addons_dir(cfg)
    junction = ad / name if (link and ad) else None
    if link and ad is None:
        raise common.AddonError("no WoW Forever client found for the junction (set client in scryer.toml, "
                                "or create the addon without a link)")
    if link and not ad.is_dir():
        raise common.AddonError(f"AddOns folder not found: {ad}")
    if os.path.lexists(project):
        raise common.AddonError(f"project folder already exists: {common.norm(project)}")
    if junction is not None and os.path.lexists(junction):
        raise common.AddonError(f"'{name}' already exists in the AddOns folder: {common.norm(junction)}")
    if name in common.load_registry(cfg):
        raise common.AddonError(f"{name} is already registered (scryer addon remove {name})")
    if shutil.which("git") is None:
        raise common.AddonError("git is not on PATH; install it from git-scm.com")
    if common.run(["git", "var", "GIT_COMMITTER_IDENT"]).returncode != 0:
        raise common.AddonError("git has no user identity, which the project's first commit needs. Run: "
                                "git config --global user.name \"Your Name\" and "
                                "git config --global user.email \"you@example.com\"")

    author = author or common.run(["git", "config", "user.name"]).stdout.strip() or "unknown"
    subs = {"NAME": name, "INTERFACE": str(number), "AUTHOR": author,
            "NOTES": notes or f"{name} addon for WoW Forever."}
    project.mkdir()
    for template, target in (("Addon.toc", f"{name}.toc"), ("Core.lua", "Core.lua"),
                             ("gitignore", ".gitignore")):
        with open(project / target, "w", encoding="ascii", newline="\n") as fh:
            fh.write(_render(template, subs))

    r = common.run(["git", "init", "-q", "-b", "main"], cwd=project)
    if r.returncode != 0:
        raise common.AddonError(f"git init failed: {r.stderr.strip()}")
    out = install.install(cfg, project, active)
    for cmd in (["git", "add", "--", f"{name}.toc", "Core.lua", ".gitignore", "AGENTS.md"],
                ["git", "commit", "-q", "-m", f"Create {name}"]):
        r = common.run(cmd, cwd=project)
        if r.returncode != 0:
            raise common.AddonError(f"{' '.join(cmd)} failed: {(r.stderr or r.stdout).strip()}")
    if junction is not None:
        common.make_junction(junction, project)
        reg = common.load_registry(cfg)
        reg[name]["link"] = common.norm(junction)
        common.save_registry(cfg, reg)
    out.update({"interface": number, "interface_source": source,
                "junction": common.norm(junction) if junction is not None else None})
    return out


def _force_remove(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)  # git pack files are read-only on Windows
    func(path)


def _delete_target(cfg, name: str, info: dict | None) -> Path:
    """The folder `remove(delete=True)` may delete, or AddonError. Only a registered
    addon's folder qualifies: a name alone never authorizes a recursive delete."""
    if not info:
        raise common.AddonError(f"refusing to delete: {name} is not a registered addon (scryer addon list). "
                                "Scryer deletes only a registered addon's folder; delete any other folder "
                                "yourself.")
    root = Path(os.path.realpath(common.projects_root(cfg)))
    target = Path(os.path.realpath(info["path"]))
    if not common.same_path(target.parent, root) or common.same_path(target, common.REPO):
        raise common.AddonError(f"refusing to delete {common.norm(target)}: not a direct child of "
                                f"{common.norm(root)}")
    if target.is_dir() and common.find_toc(target) is None:
        raise common.AddonError(f"refusing to delete {common.norm(target)}: it has no .toc, so it is not "
                                "the addon that was registered")
    return target


def remove(cfg, name: str, delete: bool = False) -> list[str]:
    """Returns what was done, one line each. With delete=True every check runs
    before anything is changed."""
    log = []
    reg = common.load_registry(cfg)
    info = reg.get(name)
    target = _delete_target(cfg, name, info) if delete else None
    if info:
        project = Path(info["path"])
    else:
        project = common.projects_root(cfg) / name
    links = []
    if info and info.get("link"):
        links.append(Path(info["link"]))
    ad = common.addons_dir(cfg)
    if ad and not any(common.same_path(x, ad / name) for x in links):
        links.append(ad / name)
    for link in links:
        if common.is_junction(link):
            if common.remove_junction(link, project):
                log.append(f"removed junction {common.norm(link)}")
            else:
                log.append(f"left {common.norm(link)}: a junction to {common.junction_target(link)}, "
                           f"not to {common.norm(project)}")
        elif os.path.lexists(link):
            log.append(f"left {common.norm(link)}: not a junction (third-party or copied addon, never touched)")
        else:
            log.append(f"no junction at {common.norm(link)}")
    if info:
        del reg[name]
        common.save_registry(cfg, reg)
        log.append(f"removed {name} from {common.norm(common.registry_path(cfg))}")
    else:
        log.append(f"{name} was not registered")
    if target is not None:
        if target.is_dir():
            try:
                shutil.rmtree(target, onexc=_force_remove)
                log.append(f"deleted {common.norm(target)}")
            except OSError as exc:  # WinError 32: open in an editor, shell or the game
                log.append(f"could NOT delete {common.norm(target)} (it may be partly deleted): {exc}. "
                           f'Close what has it open, then: cmd /c rmdir /s /q "{os.path.normpath(target)}"')
    return log


def update(cfg, active: set[str] | None = None, dry: bool = False) -> list[str]:
    """Interface numbers and a re-install for every registered addon."""
    log = []
    number, source = common.interface(cfg)
    if number is None:
        log.append(f"interface: {source}; .toc files left as they are")
    for name, info in sorted(common.load_registry(cfg).items()):
        path = Path(info["path"])
        if not path.is_dir():
            log.append(f"skip {name}: {info['path']} is missing (scryer addon remove {name})")
            continue
        if number is not None:
            old = common.set_toc_interface(path, number, dry=dry)
            if old is not None:
                log.append(f"{name}.toc: ## Interface {old} -> {number} ({source})"
                           + (" (dry run)" if dry else "; commit this change"))
        if dry:
            log.append(f"would reinstall {name}")
        else:
            install.install(cfg, path, active)
            log.append(f"reinstalled {name}")
        lk = info.get("link")
        ad = common.addons_dir(cfg)
        if lk and ad and not common.same_path(Path(lk).parent, ad):
            log.append(f"{name}: junction {lk} is not in the configured AddOns folder {common.norm(ad)}: "
                       "scryer addon relink")
    return log


def relink(cfg) -> list[str]:
    ad = common.addons_dir(cfg)
    if ad is None:
        raise common.AddonError("no WoW Forever client found (client in scryer.toml)")
    reg = common.load_registry(cfg)
    # refuse before changing anything if a name is taken by something that is not ours
    for name, info in reg.items():
        link = ad / name
        if os.path.lexists(link) and not (common.is_junction(link)
                                          and common.same_path(common.junction_target(link), info["path"])):
            raise common.AddonError(f"'{name}' already exists in {common.norm(ad)} and is not a junction "
                                    f"to {info['path']}")
    log = []
    ad.mkdir(parents=True, exist_ok=True)
    for name, info in sorted(reg.items()):
        link = ad / name
        if not os.path.lexists(link):
            common.make_junction(link, info["path"])
            log.append(f"junction {common.norm(link)} -> {info['path']}")
        old = info.get("link")
        if old and not common.same_path(old, link):
            if common.remove_junction(old, info["path"]):
                log.append(f"removed old junction {old}")
            elif os.path.lexists(old):
                log.append(f"left {old}: not a junction to {info['path']}")
        info["link"] = common.norm(link)
    common.save_registry(cfg, reg)
    return log or ["every registered addon is already linked"]
