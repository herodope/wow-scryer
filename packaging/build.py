"""Build the Claude Desktop extension and the skill uploads.

    python packaging/build.py [--out DIR] [--show]

Writes, into DIR (default: dist/ in the repository):

    scryer-<version>.mcpb      the extension: packaging/mcpb/manifest.json with
                               its tool list filled in from the module
                               registry, plus the tracked files the server
                               needs (scryer/, builds.json, sod_*.json, LICENSE,
                               NOTICES.md, README.md)
    skills/scryer-<name>.zip   each skill in skills/, as a folder named
                               scryer-<name> for Claude Desktop's skill upload

Only git-tracked files go into the bundle, so local state never ships. The
zips are reproducible: the same files give the same bytes.

Then it reports what each Claude install runs: whether Claude Code loads the
plugin from this clone, and whether Claude Desktop's installed extension and
uploaded skills match the new build. --show opens DIR in Explorer when Claude
Desktop needs a reinstall or an upload.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import scryer  # noqa: E402
from scryer.core import config as config_mod  # noqa: E402
from scryer.core import context as context_mod  # noqa: E402
from scryer.core import registry as registry_mod  # noqa: E402

MANIFEST = REPO / "packaging" / "mcpb" / "manifest.json"
BUNDLE_PATHS = ("scryer/", "builds.json", "sod_allowlist.json", "sod_manual.json",
                "LICENSE", "NOTICES.md", "README.md")
CORE_TOOLS = (
    ("doctor", "Scryer health and version-mismatch report."),
    ("modules", "Scryer's modules, their state and what each needs."),
)
ZIP_DATE = (1980, 1, 1, 0, 0, 0)


def tracked_files(paths=BUNDLE_PATHS) -> list[str]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--", *paths],
                         capture_output=True, check=True).stdout.decode("utf-8")
    return sorted(f for f in out.split("\0") if f and (REPO / f).is_file())


def first_sentence(text: str) -> str:
    text = " ".join(text.split())
    end = text.find(". ")
    return text if end < 0 else text[:end + 1]


def tool_list() -> list[dict]:
    """Every tool of every module that is not parked, as the server registers it."""
    cfg = config_mod.from_dict({}, env={})
    reg = registry_mod.discover({}, ())
    ctx = context_mod.Context(cfg, None, reg)
    tools = [{"name": n, "description": d} for n, d in CORE_TOOLS]
    tools += [{"name": t.name, "description": first_sentence(t.description)}
              for t in registry_mod.collect_tools(reg, ctx)]
    return tools


def manifest() -> dict:
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if m["version"] != scryer.__version__:
        raise SystemExit(f"{MANIFEST.name} version {m['version']} != scryer {scryer.__version__}")
    m["tools"] = tool_list()
    m["tools_generated"] = False
    return m


def put(z: zipfile.ZipFile, name: str, data: bytes | str) -> None:
    """Add one entry with a fixed date and mode, so a rebuild gives the same bytes."""
    info = zipfile.ZipInfo(name, ZIP_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    z.writestr(info, data)


def build_mcpb(out: Path) -> Path:
    path = out / f"scryer-{scryer.__version__}.mcpb"
    with zipfile.ZipFile(path, "w") as z:
        put(z, "manifest.json", json.dumps(manifest(), indent=2) + "\n")
        for f in tracked_files():
            put(z, f, (REPO / f).read_bytes())
    return path


def build_skills(out: Path) -> list[Path]:
    made = []
    (out / "skills").mkdir(parents=True, exist_ok=True)
    for skill in sorted((REPO / "skills").glob("*/SKILL.md")):
        name = skill.parent.name
        folder = f"scryer-{name}"
        text = skill.read_text(encoding="utf-8").replace(f"\nname: {name}\n",
                                                         f"\nname: {folder}\n", 1)
        path = out / "skills" / f"{folder}.zip"
        with zipfile.ZipFile(path, "w") as z:
            put(z, f"{folder}/SKILL.md", text)
            for rel in tracked_files([f"skills/{name}/"]):
                f = REPO / rel
                if f != skill:
                    put(z, f"{folder}/{f.relative_to(skill.parent).as_posix()}", f.read_bytes())
        made.append(path)
    return made


# --- what the Claude installs run --------------------------------------------

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def same_path(a: str | Path, b: Path) -> bool:
    try:
        return os.path.normcase(Path(a).resolve()) == os.path.normcase(b.resolve())
    except OSError:
        return False


def code_status(home: Path, repo: Path = REPO) -> str:
    """How Claude Code loads the plugin: from this clone, or from a cache copy."""
    markets = read_json(home / ".claude" / "plugins" / "known_marketplaces.json")
    if markets is None:
        return "no marketplaces found"
    for name, m in markets.items():
        if same_path(m.get("installLocation", ""), repo):
            return (f"loads the plugin from this clone (marketplace {name}): "
                    "start a new session to pick up edits")
    return ("this clone is not a marketplace: a plugin from GitHub is a cache copy that "
            "changes only with a version bump and claude plugin update (INSTALL.md)")


def installed_manifest(claude: Path, ext_id: str, record: dict) -> dict:
    """The manifest of an installed extension: in its record, or in its unpacked folder."""
    return record.get("manifest") or read_json(
        claude / "Claude Extensions" / ext_id / "manifest.json") or {}


def extension_status(bundle: Path, claude: Path) -> tuple[str, bool]:
    """(report line, needs reinstall) for the installed Claude Desktop extension.

    Claude Desktop records the sha256 of the .mcpb it installed in
    extensions-installations.json."""
    installs = read_json(claude / "extensions-installations.json")
    if installs is None:
        return "Claude Desktop not found", False
    for ext_id, rec in installs.get("extensions", {}).items():
        m = installed_manifest(claude, ext_id, rec)
        if m.get("name") == "scryer":
            break
    else:
        return "not installed", False
    version = rec.get("version") or m.get("version")
    if rec.get("hash") == sha256(bundle):
        return f"current ({version})", False
    return f"STALE: install {bundle} (replaces {version})", True


def synced_skills(claude: Path) -> dict[str, Path]:
    """Claude Desktop's local copy of each uploaded scryer-* skill, newest per name."""
    found: dict[str, Path] = {}
    rpm = claude / "rpm"
    if rpm.is_dir():
        hits = rpm.glob("*/*/*/skills/scryer-*/SKILL.md")
        for p in sorted(hits, key=lambda p: p.stat().st_mtime):
            found[p.parent.name] = p.parent
    return found


def zip_files(path: Path) -> dict[str, bytes]:
    folder = path.stem + "/"
    with zipfile.ZipFile(path) as z:
        return {n[len(folder):]: z.read(n) for n in z.namelist()
                if n.startswith(folder) and not n.endswith("/")}


def dir_files(path: Path) -> dict[str, bytes]:
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def skill_status(zips: list[Path], claude: Path) -> list[tuple[str, str, bool]]:
    """(skill, state, needs upload) for each built skill zip."""
    synced = synced_skills(claude)
    rows = []
    for z in zips:
        have = synced.get(z.stem)
        if have is None:
            rows.append((z.stem, f"not uploaded: upload {z}", True))
        elif dir_files(have) == zip_files(z):
            rows.append((z.stem, "current", False))
        else:
            rows.append((z.stem, f"STALE: upload {z}", True))
    return rows


def report(bundle: Path, zips: list[Path], home: Path, claude: Path) -> bool:
    """Print what each install runs; True when Claude Desktop needs an install or upload."""
    print(f"\nClaude Code: {code_status(home)}")
    line, stale = extension_status(bundle, claude)
    print(f"Claude Desktop extension: {line}")
    if claude.is_dir():
        for name, state, upload in skill_status(zips, claude):
            print(f"Claude Desktop skill {name}: {state}")
            stale = stale or upload
    if stale:
        print("\nIn Claude Desktop: install the .mcpb under Settings > Extensions (or open it "
              "with Claude Desktop), upload each stale skill zip under Settings > Capabilities "
              "> Skills, then restart Claude Desktop.")
    return stale


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=REPO / "dist")
    ap.add_argument("--show", action="store_true",
                    help="open the output folder when Claude Desktop needs an install or upload")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    bundle = build_mcpb(args.out)
    print(f"{bundle} ({bundle.stat().st_size / 1e6:.1f} MB)")
    zips = build_skills(args.out)
    for p in zips:
        print(p)
    claude = Path(os.environ.get("APPDATA", "")) / "Claude"
    if report(bundle, zips, Path.home(), claude) and args.show:
        os.startfile(args.out)  # Windows only, like the rest of Scryer
    return 0


if __name__ == "__main__":
    sys.exit(main())
