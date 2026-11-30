"""Build the Claude Desktop extension and the skill uploads.

    python packaging/build.py [--out DIR]

Writes, into DIR (default: dist/ in the repository):

    scryer-<version>.mcpb      the extension: packaging/mcpb/manifest.json with
                               its tool list filled in from the module
                               registry, plus the tracked files the server
                               needs (scryer/, builds.json, sod_*.json, LICENSE,
                               NOTICES.md, README.md)
    skills/scryer-<name>.zip   each skill in skills/, as a folder named
                               scryer-<name> for Claude Desktop's skill upload

Only git-tracked files go into the bundle, so local state never ships.
"""
from __future__ import annotations

import argparse
import json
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


def build_mcpb(out: Path) -> Path:
    path = out / f"scryer-{scryer.__version__}.mcpb"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest(), indent=2) + "\n")
        for f in tracked_files():
            z.write(REPO / f, f)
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
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(f"{folder}/SKILL.md", text)
            for rel in tracked_files([f"skills/{name}/"]):
                f = REPO / rel
                if f != skill:
                    z.write(f, f"{folder}/{f.relative_to(skill.parent).as_posix()}")
        made.append(path)
    return made


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=REPO / "dist")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    bundle = build_mcpb(args.out)
    print(f"{bundle} ({bundle.stat().st_size / 1e6:.1f} MB)")
    for p in build_skills(args.out):
        print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
