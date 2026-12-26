"""Stat weights by finite differences, and EP scoring of pool items.

Two methods:

upstream() runs the sim's own stat weights (bisrun weights, on
core.StatWeights): per stat a run below and above the gear (±10 points; armor
±100; a rating the step that buys 1 %; hit and expertise above only) at common
seeds with labeled random streams, the weight the mean paired difference per
point over both sides, to an EP ± target or a fixed count. Its noise is the
standard error of that mean. sim_weights uses it.

weapons() weighs the worn weapon of each hand on the same run: a point of its DPS,
a point of its damage per hit, and its speed. They are reported only: a stat
vector (for_ep) holds no weapon damage, so weapon slots are ranked by sims.

for_ep() picks upstream()'s target or count for an EP vector on one metric;
the optimizer and the top_n / close-calls candidate lists use it.

measure() is the two-seed method (sim_weights method="two-seed"): each weight is
(metric with +delta of one stat - metric of the base) / delta, simmed with one
seed for every job (common random numbers), so the difference is paired. Two
seeds are run and the weight is their mean; the noise figure is half their
spread, i.e. a measured standard error of a two-sample mean.

Weights are local: the slope at the gear they were measured on. A capped stat
(hit, for one) reads ~0 there and can be worth more on other gear. Always say
which set the weights came from.

DTPS here counts melee damage taken only, and Stamina's DTPS weight is 0 by
definition (more HP does not reduce damage taken); TMI, which is normalised by
health, is the metric that values Stamina.
"""

import math

from . import harness
from .consts import (CAP_RAISE, CAP_STEPS, CAPPED_STATS, DEFAULT_EP_CI, DEFAULT_TARGET,
                     EP_TARGET_METRICS, LOWER_BETTER, METRICS,
                     SEED_STRIDE, SEED_WEIGHTS, SLOTS, STAT_INDEX, STAT_NAMES,
                     WEAPON_MAX_MULT, WEAPON_TARGET_MULT, WEIGHT_DELTAS, WEIGHTS_FLOOR,
                     WEIGHTS_MAX_MULT)

# Normalisation stat per metric when the spec names none: Sta = 1 for TMI,
# SP = 1 for TPS/DPS. DTPS is reported per point (Stamina's DTPS weight is 0,
# so it cannot be the unit). A spec file's weights.unit overrides these.
NORMALISE = {"Tmi": 2, "Tps": 5, "Dps": 5, "Dtps": None}


def measure(gear, base, race, iterations=8000, seed=SEED_WEIGHTS, stats=None,
            extra=None, seeds=2, label="", talents=None):
    """{"base": out, "w": {stat_name: {metric: per-point}}, "noise": {...}}.

    gear: a Gear, or None for the preset's own gear.
    extra: job overrides (targets, tlevel, ...).
    talents: a talent string, or None for the preset's talents.
    """
    stats = list(stats or WEIGHT_DELTAS)
    extra = dict(extra or {})
    if talents:
        extra.setdefault("talents", talents)
    jobs = []
    for k in range(seeds):
        sd = seed + k * SEED_STRIDE
        common = {"iterations": iterations, "seed": sd, "race": race, **extra}
        if gear is not None:
            common.update(items=gear.job_items(), full=True)
        jobs.append({"name": f"{label}b{k}", **common})
        for s in stats:
            jobs.append({"name": f"{label}{s}|{k}", **common, "bonus": {str(s): WEIGHT_DELTAS[s]}})
    r = harness.run(jobs, base)
    for o in r.values():
        if o["Err"]:
            raise harness.SimError(o["Err"])
    w, noise = {}, {}
    for s in stats:
        n = STAT_NAMES[s]
        w[n], noise[n] = {}, {}
        for m in METRICS:
            ds = [(r[f"{label}{s}|{k}"][m] - r[f"{label}b{k}"][m]) / WEIGHT_DELTAS[s] for k in range(seeds)]
            w[n][m] = sum(ds) / len(ds)
            noise[n][m] = (max(ds) - min(ds)) / 2 if len(ds) > 1 else None
    return {"base": r[f"{label}b0"], "w": w, "noise": noise,
            "iterations": iterations, "seeds": [seed + k * SEED_STRIDE for k in range(seeds)]}


def upstream(gear, base, race, stats, ref, *, target=DEFAULT_EP_CI, target_metrics=("Tps",),
             iterations=None, seed=SEED_WEIGHTS, extra=None, talents=None, base_metric="Tps",
             cap_mult=WEIGHTS_MAX_MULT, on_progress=None):
    """Weights on the sim's own stat weights run, in measure()'s shape plus
    samples (paired iterations per stat over both sides; 0 at a cap, where
    the runs repeat the gear's) and steps ((below, above) per stat).

    stats: proto stat indices; ref: the stat the targeted EPs divide by (always
    weighed). target: each targeted metric's EP ± (90 %, in EP of ref), from
    WEIGHTS_FLOOR iterations per side to cap_mult times that; iterations
    instead: a fixed count per stat, both sides together. target_metrics: of
    EP_TARGET_METRICS. The base is the gear's sim at the same seed, to the
    default Target ± on base_metric (or the iterations count).
    """
    job = {"race": race, **dict(extra or {})}
    if talents:
        job["talents"] = talents
    if gear is not None:
        job.update(items=gear.job_items(), full=True)
    stats = list(stats)
    req = {"job": job, "stats": stats, "epReference": int(ref), "seed": int(seed),
           "baseMetric": f"PrecisionMetric{base_metric}"}
    if iterations:
        req["iterations"] = int(iterations)
    else:
        req["target"] = {"epCi": float(target), "maxMultiplier": int(cap_mult),
                         "metrics": [f"StatWeightsTargetMetric{m}" for m in target_metrics]}
        req["baseTargetPct"] = DEFAULT_TARGET
    r = harness.weights(req, base, on_progress=on_progress)
    rows = {row["Stat"]: row for row in r["Rows"]}
    w, noise, samples, steps = {}, {}, {}, {}
    for s in stats + ([ref] if ref not in stats else []):
        row = rows.get(s)
        if row is None:
            raise harness.SimError(f"the stat weights run returned no row for {STAT_NAMES[s]}")
        n = STAT_NAMES[s]
        k = row["Samples"]
        w[n] = {m: row["Weight"][m] for m in METRICS}
        noise[n] = {m: (row["Stdev"][m] / k ** 0.5 if k else 0.0) for m in METRICS}
        samples[n] = int(k)
        steps[n] = (row.get("StepLow", 0), row["StepHigh"])
    return {"base": r["Base"], "w": w, "noise": noise, "samples": samples, "steps": steps,
            "ref": STAT_NAMES[ref], "target": None if iterations else float(target),
            "target_metrics": list(target_metrics), "iterations": iterations,
            "dropped": [m.removeprefix("StatWeightsTargetMetric") for m in r.get("Dropped") or []],
            "seed": seed, "seconds": r["Seconds"], "base_seconds": r["BaseSeconds"]}


WEAPON_HANDS = {14: "MH", 15: "OH", 16: "Ranged"}


def weapons(gear, base, race, hands, ref, *, target=DEFAULT_EP_CI, target_metrics=("Tps",),
            iterations=None, seed=SEED_WEIGHTS, extra=None, talents=None,
            cap_mult=WEIGHTS_MAX_MULT):
    """Weights of the worn weapon in each of hands (slot indices), in upstream()'s
    shape: rows named "MH DPS at 3.8 s", "MH DPS", "MH damage per hit" and "MH speed (s)"
    ("Ranged attacks per s" for the ranged slot).

    A weapon's worth is DPS × "DPS" + DPS × speed × "damage per hit" + speed ×
    "speed" (for the ranged slot 1 / speed × "attacks per s"); "DPS at" the worn speed is
    the first two together, a point of DPS on a weapon that fast. Upstream measures
    them from the worn weapon's DPS raised and lowered by 5, at its own speed and
    at the far end of its kind's speeds. target: the stats' EP ±, run to
    WEAPON_TARGET_MULT times it or to "cap" iterations per side. "none": the hands without a weapon; "missing":
    True when bisrun was built before it could weigh weapons."""
    job = {"race": race, **dict(extra or {})}
    if talents:
        job["talents"] = talents
    if gear is not None:
        job.update(items=gear.job_items(), full=True)
    req = {"job": job, "stats": [], "weapons": list(hands), "epReference": int(ref),
           "seed": int(seed), "noBase": True}
    t = None if iterations else float(target) * WEAPON_TARGET_MULT
    if t:
        cap_mult = min(cap_mult, math.ceil(WEAPON_MAX_MULT * max(1, DEFAULT_EP_CI / target) ** 2))
    if iterations:
        req["iterations"] = int(iterations)
    else:
        req["target"] = {"epCi": t, "maxMultiplier": int(cap_mult),
                         "metrics": [f"StatWeightsTargetMetric{m}" for m in target_metrics]}
    r = harness.weights(req, base)
    out = {"w": {}, "noise": {}, "samples": {}, "steps": {}, "target": t, "seconds": r["Seconds"],
           "cap": cap_mult * WEIGHTS_FLOOR, "missing": "Weapons" not in r, "hands": []}
    for hand in r.get("Weapons") or []:
        h, ranged = WEAPON_HANDS[hand["Slot"]], hand["PerAttack"]
        out["hands"].append({"slot": hand["Slot"], "dps": hand["WeaponDps"], "speed": hand["Speed"]})
        for name, key in ((f"{h} DPS at {hand['Speed']:g} s", "AtSpeed"), (f"{h} DPS", "Dps"),
                          (f"{h} damage per hit", "Hit"),
                          (f"{h} attacks per s" if ranged else f"{h} speed (s)", "SpeedTerm")):
            row = hand[key]
            k = row["Samples"]
            out["w"][name] = {m: row["Weight"][m] for m in METRICS}
            out["noise"][name] = {m: (row["Stdev"][m] / k ** 0.5 if k else 0.0) for m in METRICS}
            out["samples"][name] = int(k)
            out["steps"][name] = ("±5 DPS" if key == "AtSpeed" else
                                  f"{hand['Speed']:g} → {hand['OtherSpeed']:g} s")
    worn = {x["slot"] for x in out["hands"]}
    out["none"] = [SLOTS[s] for s in hands if s not in worn]
    return out


def for_ep(gear, base, race, stats, metric, units=None, *, target, iterations, extra=None,
           talents=None, seed=SEED_WEIGHTS):
    """upstream() weights for an EP vector on metric: each stat to target (EP ±,
    90 %, in EP of the metric's unit stat) for DPS or TPS; for DTPS or TMI,
    which upstream's target cannot apply to, iterations per stat."""
    if metric in EP_TARGET_METRICS:
        ref = unit_stat(metric, units)
        return upstream(gear, base, race, stats, STAT_INDEX["sp"] if ref is None else ref,
                        target=target, target_metrics=[metric], extra=extra, talents=talents,
                        seed=seed, base_metric=metric)
    return upstream(gear, base, race, stats, STAT_INDEX["sp"], iterations=iterations, extra=extra,
                    talents=talents, seed=seed, base_metric=metric)


def below_caps(r, stats, metric, measure_at):
    """(weights, names): r's weights with each rating that has a cap (hit,
    expertise) at its worth below the cap where that is clearly more, and the
    names of those ratings; (None, []) when there are none.

    measure_at(stats, bonus): for_ep's result for those stats with bonus
    {stat index: amount} on the gear. A finished set sits at or past the caps,
    so the weights at it call the ratings nearly worthless, while a set built
    from other items starts below them."""
    sign = -1 if metric in LOWER_BETTER else 1
    left = [s for s in CAPPED_STATS if s in stats]
    w, raised = dict(r["w"]), []
    for step in CAP_STEPS:
        if not left:
            break
        low = measure_at(left, {str(s): -step for s in left})
        for s in list(left):
            n = STAT_NAMES[s]
            if not low["samples"][n]:
                continue                                # still at the cap: take more off
            left.remove(s)
            at, below = (sign * x["w"][n][metric] for x in (r, low))
            if below > max(at, 0) * CAP_RAISE:
                w[n] = low["w"][n]
                raised.append(n)
    return (w, raised) if raised else (None, [])


def ep_how(metric, target, iterations):
    """How for_ep measures metric's weights, for logs."""
    if metric in EP_TARGET_METRICS:
        return f"the sim's stat weights to EP ±{target:g} (90 %) on {metric.upper()}"
    return f"the sim's stat weights, {iterations} iterations per stat"


def unit_stat(metric, units=None):
    """The stat index a metric's weights are normalised to, or None."""
    return (units or {}).get(metric, NORMALISE.get(metric))


def normalised(w, metric, units=None):
    """Weights for one metric, sign-flipped so bigger is better, and normalised
    to the unit stat (units: the spec's {Metric: stat index})."""
    sign = -1 if metric in LOWER_BETTER else 1
    raw = {k: sign * v[metric] for k, v in w.items()}
    unit = unit_stat(metric, units)
    un = STAT_NAMES.get(unit) if unit is not None else None
    if un and raw.get(un):
        return {k: v / raw[un] for k, v in raw.items()}, un
    return raw, None


def ep_vector(w, metric):
    """Per-stat EP vector (index -> value, bigger is better) from measured weights."""
    sign = -1 if metric in LOWER_BETTER else 1
    by_name = {v: k for k, v in STAT_NAMES.items()}
    vec = [0.0] * (max(STAT_NAMES) + 1)
    for name, ms in w.items():
        vec[by_name[name]] = sign * ms[metric]
    return vec


def ep(cand, vec):
    return sum(a * b for a, b in zip(cand["st"], vec))
