"""Run jobs through bisrun and report what the binary was built from."""

import json
import os
import subprocess
import threading

from . import pins
from .paths import PRESETS_DIR, SPECS_FILE, current, rel

# Sim concurrency is CPU-bound: one worker per core.
WORKERS = os.cpu_count() or 2


class SimError(RuntimeError):
    pass


def build_info():
    try:
        return json.loads(current().build_info.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sim_head():
    co = current().checkout
    if not (co / ".git").exists():
        return None
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=co, capture_output=True, text=True,
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None     # git not on PATH: report the checkout as unknown
    return r.stdout.strip() or None


def status():
    """What is built, and whether it still matches the checkout and the pin."""
    p = current()
    info = build_info()
    head = sim_head()
    built = info.get("sim_sha")
    problems = []
    if not p.bisrun.exists():
        problems.append(f"{rel(p.bisrun)} is not built: run scryer sim build "
                        "(first time: scryer sim build --setup-toolchains)")
    if head and built and head != built:
        problems.append(f"bisrun was built from {built[:10]} but the checkout is at "
                        f"{head[:10]}: run scryer sim build")
    if built and built != pins.SIM_PIN:
        problems.append(f"built sim {built[:10]} differs from the pin {pins.SIM_PIN[:10]}")
    return {"sim_sha": built, "head": head, "pin": pins.SIM_PIN,
            "db_json_sha256": info.get("db_json_sha256"),
            "built_at": info.get("built_at"), "problems": problems}


def require_built():
    if not current().bisrun.exists():
        raise SimError("the sim is not built. Run: scryer sim build --setup-toolchains "
                       "(downloads Go and protoc into the data folder, then builds)")


def preset_path(spec):
    specs = load_specs()
    if spec not in specs:
        raise SimError(f"unknown spec {spec!r}; known: {', '.join(sorted(specs))}")
    return PRESETS_DIR / specs[spec]["preset"]


_specs = None


def load_specs():
    global _specs
    if _specs is None:
        _specs = json.loads(SPECS_FILE.read_text(encoding="utf-8"))
    return _specs


def run(jobs, base, workers=None, on_result=None):
    """Run jobs (dicts) against base (a RaidSimRequest JSON path).

    Returns {name: result}. Names must be unique. on_result(result) is called
    as each finishes, in completion order, from this thread.
    """
    require_built()
    names = [j["name"] for j in jobs]
    if len(set(names)) != len(names):
        raise SimError("job names must be unique within a batch")
    if not jobs:
        return {}
    cmd = [str(current().bisrun), "-base", str(base), "-workers", str(workers or WORKERS)]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            creationflags=flags)

    def feed():
        try:
            for j in jobs:
                proc.stdin.write(json.dumps(j) + "\n")
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    errbuf = []
    t_in = threading.Thread(target=feed, daemon=True)
    t_err = threading.Thread(target=lambda: errbuf.append(proc.stderr.read()), daemon=True)
    t_in.start()
    t_err.start()
    out = {}
    with proc:
        for line in proc.stdout:
            if not line.strip():
                continue
            o = json.loads(line)
            out[o["Name"]] = o
            if on_result:
                on_result(o)
        t_err.join(30)
    t_in.join(5)
    if proc.returncode != 0:
        raise SimError(f"bisrun exited {proc.returncode}: {''.join(errbuf).strip()[:500]}")
    missing = [n for n in names if n not in out]
    if missing:
        raise SimError(f"bisrun returned no result for {len(missing)} job(s), e.g. {missing[0]!r}")
    return out


def one(job, base):
    return run([job], base)[job["name"]]

