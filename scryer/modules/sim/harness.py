"""Run jobs through bisrun and report what the binary was built from."""

import json
import os
import subprocess
import threading

from . import pins
from .paths import PRESETS_DIR, current, rel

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
    from . import specs
    known = specs.load()
    if spec not in known:
        raise SimError(f"unknown spec {spec!r}; known: {', '.join(sorted(known))}")
    return PRESETS_DIR / known[spec]["preset"]


def set_rotation_vars(req, values):
    """Set variables of a preset's rotation to constants, in place, as the site's
    simple rotations do. req: RaidSimRequest data; values: {name: bool or text}.
    A name the rotation does not declare is an error."""
    have = {}
    for party in req["raid"]["parties"]:
        for player in party.get("players") or []:
            for v in (player.get("rotation") or {}).get("valueVariables") or []:
                have[v["name"]] = v
    for name, val in values.items():
        if name not in have:
            raise SimError(f"the rotation has no variable {name!r}; it has: {', '.join(have) or 'none'}")
        val = str(val).lower() if isinstance(val, bool) else str(val)
        have[name]["value"] = {"const": {"val": val}}
    return req


def load_specs():
    """{spec: spec dict} from config/specs/*.toml (specs.load)."""
    from . import specs
    return specs.load()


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


def bulk(request, base, workers=None, on_progress=None):
    """Rank gear sets on upstream's Batch ranking (bisrun bulk).

    request: {"baseline": job, "candidates": [job, ...], "metric":
    "PrecisionMetricTps", "rankToBaseline": bool, "topResults": int,
    "targetErrorPct": float or "iterations": int, "seed": int}; jobs as for
    run() (their own seed and iterations are not read). Returns the result dict:
    Baseline and Rows (rank order), each with Iterations, TieGroup and Metrics
    {Dps, Hps, Tps, Dtps, Tmi: {Mean, Sd, Diff, DiffSe}}, plus Skipped jobs,
    MaxIterations, TargetErrorPct, ObservedErrorPct and Seconds. on_progress(p)
    hears each progress line. Raises SimError when the ranking fails.
    """
    r = _request("bulk", request, base, workers, on_progress)
    r["Rows"] = r["Rows"] or []         # null when no candidate was simmed
    return r


def weights(request, base, on_progress=None):
    """Stat weights on upstream's stat weights run (bisrun weights).

    request: {"job": job, "stats": [stat index], "epReference": stat index,
    "target": {"epCi", "metrics": [StatWeightsTargetMetric name], "maxMultiplier"}
    or "iterations": int, "seed": int, "baseTargetPct": float, "baseMetric":
    PrecisionMetric name}. Returns the result dict: Rows (per stat: Stat,
    Samples, StepLow, StepHigh, Weight and Stdev per metric), Base (the job's
    sim at the same seed), Dropped, Seconds. The sim runs one goroutine per core.
    """
    return _request("weights", request, base, None, on_progress)


def _request(mode, request, base, workers, on_progress):
    """Run one bisrun request mode: the request as JSON on stdin, progress lines
    to on_progress, the Result returned. Raises SimError when it fails."""
    require_built()
    cmd = [str(current().bisrun), mode, "-base", str(base)]
    if workers is not None or mode == "bulk":
        cmd += ["-workers", str(workers or WORKERS)]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            creationflags=flags)

    def feed():
        try:
            proc.stdin.write(json.dumps(request))
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    errbuf = []
    t_in = threading.Thread(target=feed, daemon=True)
    t_err = threading.Thread(target=lambda: errbuf.append(proc.stderr.read()), daemon=True)
    t_in.start()
    t_err.start()
    result = None
    with proc:
        for line in proc.stdout:
            if not line.strip():
                continue
            o = json.loads(line)
            if "Progress" in o:
                if on_progress:
                    on_progress(o["Progress"])
            elif "Result" in o:
                result = o["Result"]
        t_err.join(30)
    t_in.join(5)
    if proc.returncode != 0 or result is None:
        raise SimError(f"bisrun {mode} exited {proc.returncode}: {''.join(errbuf).strip()[-500:]}")
    if result.get("Err"):
        raise SimError(f"bisrun {mode}: {result['Err']}")
    return result

