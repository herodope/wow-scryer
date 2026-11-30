"""Windows locations: the default data_root and the WoW Forever client.

A WoW install root holds `.build.info` (one row per installed product) and one
folder per flavor. The Forever flavor folder is `_forever_` and its
`.flavor.info` names the product (`wowf`).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

FOREVER_FLAVOR_DIR = "_forever_"
FOREVER_PRODUCT = "wowf"

# Stock Battle.net install root, tried when no client is configured.
STOCK_INSTALL_ROOT = r"C:\Program Files (x86)\World of Warcraft"  # betterleaks:allow (stock default)

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)\.(\d+)$")


def default_data_root() -> Path:
    """%LOCALAPPDATA%\\scryer, the default data_root."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "scryer"


@dataclass(frozen=True)
class ClientBuild:
    version: str          # e.g. 1.60.1.71139
    product: str          # e.g. wowf
    branch: str | None    # e.g. us
    flavor_dir: Path      # the _forever_ folder
    install_root: Path    # the folder holding .build.info

    @property
    def build_id(self) -> int:
        return int(self.version.rsplit(".", 1)[1])


def parse_build_info(text: str) -> list[dict[str, str]]:
    """Rows of a .build.info file as dicts keyed by column name.

    The header row is `Name!TYPE:size|...`; only the name part is kept.
    """
    lines = [ln.rstrip("\r\n") for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    header = [h.split("!", 1)[0] for h in lines[0].split("|")]
    return [dict(zip(header, ln.split("|"))) for ln in lines[1:]]


def flavor_product(flavor_dir: Path) -> str | None:
    """The product code in <flavor>/.flavor.info (its last non-empty line)."""
    try:
        lines = [ln.strip() for ln in (flavor_dir / ".flavor.info").read_text(
            encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return None
    return lines[-1] if len(lines) > 1 else None


def client_build(flavor_dir: Path) -> ClientBuild | None:
    """The installed build of the flavor folder, from the parent's .build.info.

    Returns None when either file is missing or no row matches the product.
    """
    flavor_dir = Path(flavor_dir)
    product = flavor_product(flavor_dir)
    if product is None and flavor_dir.name.lower() == FOREVER_FLAVOR_DIR:
        product = FOREVER_PRODUCT
    if product is None:
        return None
    root = flavor_dir.parent
    try:
        rows = parse_build_info((root / ".build.info").read_text(encoding="utf-8"))
    except OSError:
        return None
    for row in rows:
        if row.get("Product") == product and _VERSION_RE.match(row.get("Version", "")):
            return ClientBuild(version=row["Version"], product=product,
                               branch=row.get("Branch") or None,
                               flavor_dir=flavor_dir, install_root=root)
    return None


def _registry_install_root() -> Path | None:
    """Install root from the Battle.net registry entry, if present."""
    try:
        import winreg
    except ImportError:
        return None
    for hive, key in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Blizzard Entertainment\World of Warcraft"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Blizzard Entertainment\World of Warcraft"),
    ):
        try:
            with winreg.OpenKey(hive, key) as k:
                path, _ = winreg.QueryValueEx(k, "InstallPath")
        except OSError:
            continue
        p = Path(path)
        # InstallPath usually names a flavor folder such as _retail_.
        return p.parent if p.name.startswith("_") and p.name.endswith("_") else p
    return None


def detect_client() -> Path | None:
    """The Forever flavor folder, from the registry or the stock location."""
    candidates = []
    reg = _registry_install_root()
    if reg:
        candidates.append(reg / FOREVER_FLAVOR_DIR)
    candidates.append(Path(STOCK_INSTALL_ROOT) / FOREVER_FLAVOR_DIR)
    for c in candidates:
        if client_build(c):
            return c
    return None


def interface_from_version(version: str) -> int | None:
    """`## Interface` number derived from a client version: 1.60.1 -> 16001."""
    m = _VERSION_RE.match(version or "")
    if not m:
        return None
    major, minor, patch = (int(x) for x in m.groups()[:3])
    return major * 10000 + minor * 100 + patch
