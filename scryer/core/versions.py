"""Version stamps: Scryer's one version string, module versions, git commits."""
from __future__ import annotations

import subprocess
from pathlib import Path

import scryer
from scryer.core.registry import Registry


def scryer_version() -> str:
    return scryer.__version__


def module_mismatches(reg: Registry) -> list[str]:
    """Modules whose module.toml version differs from scryer's."""
    v = scryer.__version__
    return [f"{st.spec.name} {st.spec.version} != scryer {v}"
            for st in reg.all() if st.spec is not None and st.spec.version != v]


def git_commit(repo: Path) -> dict | None:
    """{'commit': short sha, 'dirty': bool} for a git checkout, else None."""
    try:
        sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        if sha.returncode != 0:
            return None
        st = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {"commit": sha.stdout.strip(), "dirty": bool(st.stdout.strip())}
