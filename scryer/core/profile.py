r"""Profiles: the user's own house rules, kept outside the repo.

A profile is a folder data_root/profiles/<name>/ (name from `profile` in
scryer.toml, default "default") holding any of:

    rules.md       house rules for the user's own addons. code_rules returns
                   its sections next to the shipped references.
    profile.toml   machine-readable rules:

        [[scan.style]]            # an extra STYLE check for scan_addon
        label = "OnUpdate"
        pattern = '''(?:SetScript|HookScript)\s*\(\s*["']OnUpdate["']'''
        message = "OnUpdate is banned; use events"

House rules apply to the user's own addons only, never to a third-party addon
being scanned or ported. profiles/example/ in the repo is a template.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

RULES = "rules.md"
TOML = "profile.toml"


@dataclass(frozen=True)
class StyleRule:
    label: str
    pattern: re.Pattern
    message: str


@dataclass
class Profile:
    name: str
    path: Path | None
    rules_md: Path | None = None
    style: list[StyleRule] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def exists(self) -> bool:
        return self.path is not None and self.path.is_dir()


def load(cfg) -> Profile:
    if cfg is None:
        return Profile("default", None)
    folder = Path(cfg.data_root) / "profiles" / cfg.profile
    prof = Profile(cfg.profile, folder)
    if not folder.is_dir():
        return prof
    if (folder / RULES).is_file():
        prof.rules_md = folder / RULES
    toml = folder / TOML
    if toml.is_file():
        try:
            raw = tomllib.loads(toml.read_text(encoding="utf-8-sig"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            prof.errors.append(f"{toml}: {exc}")
            return prof
        for i, r in enumerate(raw.get("scan", {}).get("style", [])):
            try:
                prof.style.append(StyleRule(str(r["label"]), re.compile(r["pattern"]), str(r["message"])))
            except (KeyError, TypeError, re.error) as exc:
                prof.errors.append(f"{toml}: scan.style[{i}]: {exc}")
    return prof
