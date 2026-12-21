"""Candidate item pool for one spec, with each item's exact stat vector.

The pool holds every item the spec can equip at all: the sim's class rules
(tables.py) narrowed by the spec file's hands, and the spec's phase, level,
minimum ilvl and quality. It is rule-independent: rules.py filters it per
profile at use time.

Each entry's "st" is its ComputeStats GearStats with only that item equipped,
minus the empty-gear GearStats. GearStats includes base stats and imbues, so
the subtraction matters; a main hand still carries the preset's weapon oil
(+36 SP on the prot preset), which is the same for every main hand.

Cached at data_root/sim/pool/<spec>_<sim sha>_<db hash>_<config hash>.json,
the config hash covering the spec's pool choices and its class's tables;
scryer sim build deletes the cache when the sim sha or db changes.
"""

import hashlib
import json

from . import harness, tables
from .paths import current
from .simdb import db


def candidates(spec):
    sp = harness.load_specs()[spec]["pool"]
    d = db()
    out = []
    for it in d.items.values():
        if it["phase"] != sp["phase"] or it.get("reqLvl", 0) > sp["max_req_level"]:
            continue
        if it["quality"] < sp["min_quality"]:
            continue
        slots = tables.slots_for(it, spec)
        if not slots:
            continue
        ilvl = it["scalingOptions"].get("0", {}).get("ilvl", 0)
        if ilvl < sp["min_ilvl"]:
            continue
        for sfx in it.get("randomSuffixOptions") or [0]:
            out.append({"id": it["id"], "name": it["name"], "suffix": sfx, "slots": slots,
                        "q": it["quality"], "ilvl": ilvl, "set": it.get("setName"),
                        "setId": it.get("setId"), "unique": bool(it.get("unique")),
                        "limcat": it.get("limitCategory"),
                        "src": d.source_tags(it), "armorType": it.get("armorType")})
    return out


def config_hash(spec):
    """What the pool depends on besides the sim and its db: the spec's pool
    choices and its preset player's class tables."""
    cfg = {"pool": harness.load_specs()[spec]["pool"], "player": tables.player(spec),
           "class": tables.class_caps(spec)}
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:8]


def cache_path(spec):
    info = harness.build_info()
    sha = (info.get("sim_sha") or "unbuilt")[:10]
    return current().pool / f"{spec}_{sha}_{db().sha256[:10]}_{config_hash(spec)}.json"


def load(spec, log=print):
    path = cache_path(spec)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    cands = candidates(spec)
    log(f"pool: computing stats for {len(cands)} candidates ({spec})")
    base = harness.preset_path(spec)
    jobs = [{"name": "empty", "full": True, "statsOnly": True}]
    jobs += [{"name": str(i), "full": True, "statsOnly": True,
              "items": [{"slot": c["slots"][0], "id": c["id"], "suffix": c["suffix"]}]}
             for i, c in enumerate(cands)]
    res = harness.run(jobs, base)
    emp = res["empty"]["Gear"]
    keep = []
    errs = 0
    for i, c in enumerate(cands):
        o = res[str(i)]
        if o["Err"]:
            errs += 1
            continue
        c["st"] = [round(a - b, 4) for a, b in zip(o["Gear"], emp)]
        keep.append(c)
    log(f"pool: {len(keep)} items, {errs} the sim could not equip")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(keep), encoding="utf-8")
    return keep
