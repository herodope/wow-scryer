"""Run one background sim job: python <this file> <job id> --data-root <folder>.

Runs below normal priority, and so do the sims it starts: they use every core
but give way to other programs. Spawned detached by jobs.start(); not meant to
be run by hand except to re-run a job folder. Run as a script, it puts the
Scryer checkout on sys.path. Reads <data_root>/sim/jobs/<id>/args.json, logs to
log.txt (its stdout), writes state.json as it goes and result.json at the end.
"""
import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

if not __package__:
    # This folder's files (jobs.py, paths.py, ...) must not shadow other modules.
    here = Path(__file__).resolve().parent
    sys.path = [p for p in sys.path if Path(p or ".").resolve() != here]
    sys.path.insert(0, str(here.parents[2]))

from scryer.modules.sim import api, jobs, paths  # noqa: E402


def lower_priority() -> None:
    """Put this process below normal priority; the processes it starts inherit it."""
    if os.name != "nt":
        os.nice(5)
        return
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = ctypes.c_void_p       # a pseudo handle, -1: cut to 32 bits it is refused
    k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    if not k.SetPriorityClass(k.GetCurrentProcess(), 0x4000):       # BELOW_NORMAL_PRIORITY_CLASS
        print(f"priority not lowered: Windows error {ctypes.get_last_error()}", flush=True)


def main(job_id: str, data_root: Path) -> None:
    p = paths.use(data_root)
    d = p.jobs / job_id
    args = json.loads((d / "args.json").read_text(encoding="utf-8"))
    paths.use(data_root, args.get("client"))
    # Started detached (possibly through WMI): no console, no inherited handles.
    sys.stdout = sys.stderr = open(d / "log.txt", "a", encoding="utf-8", buffering=1)

    lower_priority()

    def log(msg):
        print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)

    jobs.write_state(job_id, status="running", started=time.time(), phase="setup")
    try:
        progress = lambda phase: jobs.write_state(job_id, phase=phase)  # noqa: E731
        if args["kind"] == "optimize":
            res = api.run_optimize(args, log=log, progress=progress)
        elif args["kind"] == "upgrades":
            t0 = time.time()
            res = api.run_upgrades(args, log=log, progress=progress)
            res.update(kind="upgrades", elapsed_s=time.time() - t0)
        else:
            raise ValueError(f"unknown job kind {args['kind']!r}")
        res["job_id"] = job_id
        tmp = d / "result.json.tmp"
        tmp.write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
        tmp.replace(d / "result.json")
        if args["kind"] == "optimize":
            e = res["eval"]
            log(f"done in {res['elapsed_s']:.0f}s: TPS {e['Tps']:.1f} DPS {e['Dps']:.1f} "
                f"DTPS {e['Dtps']:.1f} TMI {e['Tmi']:.1f}")
        else:
            top = res["rows"][0] if res["rows"] else None
            log(f"done in {res['elapsed_s']:.0f}s: {len(res['rows'])} rows"
                + (f", first {top['name']} ({top['slot']}) {top['delta']:+.2f}" if top else ""))
        jobs.write_state(job_id, status="done", phase="done", finished=time.time())
    except Exception as exc:  # noqa: BLE001 -- recorded for sim_job_status, then exit 1
        traceback.print_exc()
        jobs.write_state(job_id, status="failed", finished=time.time(),
                         error=f"{type(exc).__name__}: {exc}"[:500])
        sys.exit(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="run one background sim job")
    ap.add_argument("job_id")
    ap.add_argument("--data-root", type=Path, required=True)
    a = ap.parse_args()
    main(a.job_id, a.data_root)
