"""One-off sim questions: a set's metrics, item comparisons, close calls."""

from . import tables
from . import weights as W
from .consts import (BUDGETS, DEFAULT_TARGET, ENCOUNTERS, METRICS, PAIRED, RANKING_TARGETS, SEED_COMPARE,
                     SEED_SCREEN, SETTLE_Z, SLOTS, SPELL_SCHOOLS)
from .optimize import _two_hand
from .simdb import db


def encounter_overrides(encounter="boss", targets=1, tschool=None):
    if encounter not in ENCOUNTERS:
        raise ValueError(f"encounter must be one of {', '.join(ENCOUNTERS)}")
    ov = dict(ENCOUNTERS[encounter])
    if targets and int(targets) > 1:
        ov["targets"] = int(targets)
    if tschool:
        t = str(tschool).lower()
        if t not in SPELL_SCHOOLS:
            raise ValueError(f"tschool must be one of {', '.join(SPELL_SCHOOLS)}")
        ov["tschool"] = SPELL_SCHOOLS[t]
    return ov


def sim_gear(ctx, gear, iterations=10000, seed=SEED_COMPARE, target=None, metric=None, **enc):
    """One set's metrics. target: Target ± in percent of metric's mean (95 %),
    run in blocks until met or to `iterations` (the cap); else `iterations`
    fixed. The result's Iterations is the count run, ErrorPct the ± reached."""
    job = gear.job("g", iterations=iterations, seed=seed, concurrent=True, **enc)
    if target:
        job.update(targetErrorPct=float(target), targetMetric=f"PrecisionMetric{metric}")
    o = ctx.run([job])["g"]
    if o["Err"]:
        raise ValueError(o["Err"])
    return o


def halves(alt):
    """(key, off-hand key or None) of an alternative: an item's (id, suffix), or a
    pair of them, a main hand and the off hand beside it."""
    if isinstance(alt[0], (tuple, list)):
        return tuple(alt[0]), tuple(alt[1])
    return tuple(alt), None


def _wears_two_hander(gear):
    return bool(gear.items[14]) and _two_hand(gear.items[14][0])


def placed(ctx, gear, slot, alt):
    """(gear with alt in slot, None), or (None, why it cannot be worn).

    A two-hander in the main hand empties the off hand, and a pair fills both.
    The other slots keep their items; weapon enchants follow the hands (rehand)."""
    key, off = halves(alt)
    why = tables.cannot_wear(db().item(key[0]) or {}, ctx.spec, slot)
    if why:
        return None, why
    g = gear.copy()
    if slot == 14 and (off or _two_hand(key[0])):
        if off and _two_hand(key[0]):
            return None, "it is two-handed: no off hand goes with it"
        g.items[15] = None
    if slot == 15 and _wears_two_hander(gear):
        return None, (f"the main hand, {gear.item_label(14)}, is two-handed: compare in main_hand, "
                      "with 'one-hander + off-hand item' as the item")
    why = ctx.limits.placing(g.items, slot, key[0])
    if not why:
        g.items[slot] = key
        if off:
            why = (tables.cannot_wear(db().item(off[0]) or {}, ctx.spec, 15)
                   or ctx.limits.placing(g.items, 15, off[0]))
            why = why and f"{db().name(off[0])}: {why}"
            g.items[15] = off
    if why:
        return None, f"cannot be worn with the rest of the set: {why}"
    return (ctx.rehand(g, gear) if slot in (14, 15) else g), None


def screen_sets(ctx, gear, slot, alts, objective, iterations=1000, **enc):
    """[(alternative, out)] best first: each in slot of gear by a short sim, one seed."""
    named = {}
    for i, alt in enumerate(alts):
        g, why = placed(ctx, gear, slot, alt)
        if not why:
            named[str(i)] = g
    r = ctx.run([g.job(n, iterations=iterations, seed=SEED_SCREEN, **enc) for n, g in named.items()])
    out = [(alts[int(n)], o) for n, o in r.items() if not o["Err"]]
    out.sort(key=lambda t: -objective.score(t[1]))
    return out


def screen_slot(ctx, gear, slot, tog, iterations=1000, objective=None, **enc):
    """Sim every allowed candidate for a slot in gear, one seed. [(key, out)] best first."""
    pick = {}
    for c in ctx.pool:
        if slot in c["slots"] and ctx.allowed(c, tog):
            pick.setdefault(c["id"], (c["id"], c["suffix"]))
    return screen_sets(ctx, gear, slot, [k for k in pick.values() if k != gear.items[slot]],
                       objective, iterations, **enc)


def with_off_hands(ctx, gear, alts, objective, tog, offs=None, **enc):
    """alts for the main hand, each one-hander paired with an off hand when gear
    wears a two-hander and the spec takes either: a one-hander alone would be
    weighed with an empty hand. The off hand is the best that fits of offs
    (default: the items the rules allow), by a short sim beside the first
    one-hander. One with nothing to go beside it stays alone."""
    if not ctx.mixed or not _wears_two_hander(gear):
        return list(alts)
    alone = [a for a in alts if not halves(a)[1] and not _two_hand(halves(a)[0][0])
             and placed(ctx, gear, 14, a)[1] is None]
    if not alone:
        return list(alts)
    if offs is None:
        offs = list({c["id"]: (c["id"], c["suffix"]) for c in reversed(ctx.pool)
                     if 15 in c["slots"] and ctx.allowed(c, tog)}.values())
    ranked = [halves(p)[1] for p, _ in
              screen_sets(ctx, gear, 14, [(tuple(alone[0]), k) for k in offs], objective, **enc)]
    out = []
    for a in alts:
        pairs = ((tuple(a), k) for k in ranked) if a in alone else ()
        out.append(next((p for p in pairs if placed(ctx, gear, 14, p)[1] is None), a))
    return out


def ep_vectors(ctx, gear, objective, **enc):
    """The EP vectors a slot's candidates are picked by: the stat weights at gear
    and, where a rating is worth more below its cap, those with it (below_caps):
    a hit item would else be missed for the slot that holds the set's hit."""
    q, sd = BUDGETS["quick"], ctx.sd["weights"]

    def weigh(stats, bonus=None):
        return W.for_ep(gear, ctx.base, ctx.race, stats, objective.metric, sd["unit"],
                        target=q["weight_target"] * (3 if bonus else 1), iterations=q["weight_iters"],
                        extra={**enc, "bonus": bonus} if bonus else enc, talents=ctx.talents)

    r = weigh(sd["stats"])
    low, _ = W.below_caps(r, sd["stats"], objective.metric, weigh)
    return [W.ep_vector(w, objective.metric) for w in (r["w"], low) if w]


def top_candidates(ctx, gear, slot, n, objective, tog, vecs=None, **enc):
    """The most promising alternatives, at most n of each list: a full-sim screen
    for the spec's screen slots and their pairs (a main hand of each kind when the
    spec takes both), else EP at the gear and EP below its caps. vecs: ep_vectors'
    result, when already measured."""
    screened = ctx.sd["screen_slots"]
    if slot in screened or PAIRED.get(slot) in screened:
        keys = [k for k, _ in screen_slot(ctx, gear, slot, tog, objective=objective, **enc)]
        if slot != 14 or not ctx.mixed:
            return keys[:n]
        both = [k for two in (True, False) for k in [k for k in keys if _two_hand(k[0]) == two][:n]]
        return with_off_hands(ctx, gear, both, objective, tog, **enc)
    out = []
    for vec in vecs or ep_vectors(ctx, gear, objective, **enc):
        best = {}
        for c in ctx.pool:
            if slot in c["slots"] and ctx.allowed(c, tog) and (c["id"], c["suffix"]) != gear.items[slot]:
                e = W.ep(c, vec)
                if c["id"] not in best or e > best[c["id"]][0]:
                    best[c["id"]] = (e, (c["id"], c["suffix"]))
        ranked = [k for _, k in sorted(best.values(), key=lambda t: -t[0])
                  if ctx.fits(gear.items, slot, k[0])]
        out += [k for k in ranked[:n] if k not in out]
    return out


def verdict(diff, se, mean_row, mean_base, margin_pct, lower_better):
    """A row against the current gear by upstream's settle rule: 'ahead' or
    'behind' once |Δ| passes SETTLE_Z paired standard errors (or Δ has no spread
    and is not 0), 'tie' once SETTLE_Z of them fit in the tie margin (margin_pct
    of the lower mean), else 'unsettled' (the row stopped at the cap)."""
    if (se == 0 and diff != 0) or abs(diff) > SETTLE_Z * se:
        return "ahead" if (diff < 0) == lower_better else "behind"
    lower = min(mean_row, mean_base)
    if se == 0 or (lower > 0 and SETTLE_Z * se <= margin_pct * lower / 100):
        return "tie"
    return "unsettled"


# Metrics whose rows rank against the current item one by one, each leaving once
# its own Δ settles. DTPS and TMI rows rank together instead: their spiky
# per-iteration values can pass 3 paired standard errors early by chance
# (measured: a TMI row settled 'behind' at 1,500 iterations, +0.71 ±0.19, whose
# Δ is -0.13 ±0.04 at 40,000).
TO_BASELINE = {"Dps", "Tps"}


def ranking_target(metric):
    """The Target ± (percent of the mean) a ranking of items on metric defaults to."""
    return RANKING_TARGETS.get(metric, DEFAULT_TARGET)


def ranking_info(r, to_baseline=True):
    """What a bulk ranking ran to: target or count, the baseline's iterations and
    the ± it reached (the widest ± of the lanes that finish on the target), the
    cap, the wall time and whether rows ranked against the baseline one by one."""
    return {"target": r.get("TargetErrorPct"), "count": r.get("Iterations"),
            "observed": r.get("ObservedErrorPct"), "cap": r["MaxIterations"],
            "shared": sum(1 for x in r["Rows"] if x.get("SameAs")),
            "base_iterations": r["Baseline"]["Iterations"], "seconds": r["Seconds"],
            "seed": r["Seed"], "to_baseline": to_baseline}


def compare(ctx, gear, slot, alts, objective, target=None, iterations=None,
            seed=SEED_COMPARE, keep=None, **enc):
    """Swap each alternative (placed) into slot and rank it against the current gear
    on upstream's Batch ranking at common seeds. keep: only the best that many rows
    are returned.

    target: Target ± in percent of the mean (default ranking_target); iterations
    instead: a fixed count.
    DPS and TPS rank to the baseline (rank_to_baseline): the current gear runs
    until its 95 % ± is at most the target, and each row leaves once its Δ is
    clear or measured to the tie margin. DTPS and TMI rank every row together
    (TO_BASELINE): all run until adjacent rows are ordered or measured to the
    tie margin and each meets the target, or to the cap. Returns {"base":
    {metric: value}, "rows": [...], "skipped": [...], "ranking": ranking_info}.
    A row's delta is its mean paired difference over its own iterations and its
    noise the paired standard error of that mean (1 σ).
    """
    target = None if iterations else target or ranking_target(objective.metric)
    skipped, named = [], {}

    def skip(alt, why):
        key, off = halves(alt)
        skipped.append({"id": key[0], "why": why,
                        "name": db().name(key[0]) + (f" + {db().name(off[0])}" if off else "")})

    for alt in alts:
        key, off = halves(alt)
        if key == gear.items[slot] and off in (None, gear.items[15]):
            skip(alt, f"already worn in {SLOTS[slot]}")
            continue
        g, why = placed(ctx, gear, slot, alt)
        if why:
            skip(alt, why)
            continue
        named["|".join(map(str, key + (off or ())))] = (alt, g)
    m = objective.metric
    to_base = m in TO_BASELINE
    r = ctx.bulk(gear.job("base", **enc), [g.job(n, **enc) for n, (_, g) in named.items()], m,
                 rank_to_baseline=to_base, top_results=0, target=target, iterations=iterations,
                 seed=seed)
    for s in r.get("Skipped") or []:
        skip(named[s["Name"]][0], s["Err"][:120])
    b = r["Baseline"]["Metrics"]
    margin = target or DEFAULT_TARGET
    rows = []
    for row in r["Rows"]:
        alt, g = named[row["Name"]]
        key, off = halves(alt)
        rm = row["Metrics"]
        name, source = db().name(key[0]), db().sources(key[0], ctx.rules.faction)
        if off:
            name += f" + {db().name(off[0])}"
            source += f" + {db().sources(off[0], ctx.rules.faction)}"
        elif slot == 14 and _wears_two_hander(gear) and not g.items[15] and not _two_hand(key[0]):
            name += " (off hand empty)"
        rows.append({"id": key[0], "suffix": key[1], "off_id": off and off[0], "name": name,
                     "delta": rm[m]["Diff"], "noise": rm[m]["DiffSe"],
                     "deltas": {mm: rm[mm]["Diff"] for mm in METRICS},
                     "noises": {mm: rm[mm]["DiffSe"] for mm in METRICS},
                     "iterations": row["Iterations"], "tie_group": row["TieGroup"],
                     "verdict": verdict(rm[m]["Diff"], rm[m]["DiffSe"], rm[m]["Mean"], b[m]["Mean"],
                                        margin, objective.lower_better),
                     "source": source})
    base = {mm: b[mm]["Mean"] for mm in METRICS}
    return {"slot": SLOTS[slot], "current": gear.item_label(slot), "metric": m,
            "base": base, "rows": rows[:keep], "simmed": len(rows), "skipped": skipped,
            "ranking": ranking_info(r, to_base)}


def upgrade_candidates(ctx, gear, tog, slots=None, source=None, ep_vec=None):
    """The single-change gear sets of an upgrade search: every allowed pool item
    not worn, placed alone in each slot it fits, as upstream's Drops mode
    (BulkSettings.single_change) places them. A two-hander in the main hand
    leaves the off hand empty; under a worn two-hander an off-hand or one-hand
    item makes no set; a set that breaks a unique or limit-category rule is
    left out. The slot keeps its enchant, except that a two-hander over a worn
    one-hander takes the spec's first two-hand enchant. A random-suffix item takes its best
    suffix by EP: ep_vec is the EP vector, or a function that makes it, called
    only when some item has more than one suffix. slots: slot indices to place in (default all); source: a
    text the item's source must contain (zone, boss, vendor), case ignored.

    Returns (sets, counted) where sets is [{"key": (id, suffix), "slot", "gear"}]
    and counted the number of distinct items considered."""
    worn = {it for it in gear.items if it}
    two_worn = gear.items[14] and _two_hand(gear.items[14][0])
    by_id, src_ok = {}, {}
    for c in ctx.pool:
        key = (c["id"], c["suffix"])
        if key in worn or not ctx.allowed(c, tog):
            continue
        if source:
            if c["id"] not in src_ok:
                src_ok[c["id"]] = source.lower() in db().sources(c["id"], ctx.rules.faction,
                                                                 limit=99).lower()
            if not src_ok[c["id"]]:
                continue
        by_id.setdefault(c["id"], []).append(c)
    if callable(ep_vec) and any(len(cs) > 1 for cs in by_id.values()):
        ep_vec = ep_vec()
    best = [max(cs, key=lambda c: W.ep(c, ep_vec)) if len(cs) > 1 else cs[0]
            for cs in by_id.values()]
    sets = []
    for c in best:
        key = (c["id"], c["suffix"])
        for s in c["slots"]:
            if slots is not None and s not in slots:
                continue
            items = list(gear.items)
            if s in (14, 15) and two_worn and not (s == 14 and _two_hand(c["id"])):
                continue
            if s == 14 and _two_hand(c["id"]):
                items[15] = None
            if items[s] == key:
                continue
            items[s] = key
            if ctx.limits.over([it[0] for it in items if it]):
                continue
            g = gear.copy()
            g.items = items
            if s == 14 and gear.items[14] and not two_worn and _two_hand(c["id"]) and gear.ench.get(14):
                ctx.rehand(g, gear)
            sets.append({"key": key, "slot": s, "gear": g})
    return sets, len(best)


def upgrades(ctx, gear, objective, tog, slots=None, source=None, top_n=15, target=None,
             iterations=None, seed=SEED_COMPARE, on_progress=None, log=None, **enc):
    """Rank every single-change upgrade with the worn gear as the baseline on
    upstream's Batch ranking at common seeds, every metric alike: the top_n rows
    run together with the gear until adjacent rows are in settled order or
    measured to the tie margin and each meets the target, or to the cap; the
    other placements leave once they cannot reach those rows (upstream's cull).
    Returns compare()'s shape plus the counts, rows best first, every row with
    its slot and the item it replaces."""
    log = log or (lambda m: None)
    m = objective.metric
    target = None if iterations else target or ranking_target(m)

    def vec():
        q = BUDGETS["quick"]
        log("upgrades: stat weights for the best random suffix of each item")
        w = W.for_ep(gear, ctx.base, ctx.race, ctx.sd["weights"]["stats"], m,
                     ctx.sd["weights"]["unit"], target=q["weight_target"],
                     iterations=q["weight_iters"], extra=enc, talents=ctx.talents)["w"]
        return W.ep_vector(w, m)

    sets, n_items = upgrade_candidates(ctx, gear, tog, slots, source, vec)
    log(f"upgrades: {len(sets)} placements of {n_items} items")
    if not sets:
        return {"metric": m, "base": None, "rows": [], "skipped": [], "items": n_items,
                "placements": 0, "ranking": None}
    named = {f"{x['key'][0]}|{x['key'][1]}|{x['slot']}": x for x in sets}
    r = ctx.bulk(gear.job("base", **enc), [x["gear"].job(n, **enc) for n, x in named.items()], m,
                 rank_to_baseline=False, top_results=int(top_n),
                 target=target, iterations=iterations, seed=seed, on_progress=on_progress)
    skipped = [{"id": named[s["Name"]]["key"][0], "name": db().name(named[s["Name"]]["key"][0]),
                "slot": SLOTS[named[s["Name"]]["slot"]], "why": s["Err"][:120]}
               for s in r.get("Skipped") or []]
    b = r["Baseline"]["Metrics"]
    margin = target or DEFAULT_TARGET
    rows = []
    for row in r["Rows"]:
        x = named[row["Name"]]
        rm = row["Metrics"]
        s = x["slot"]
        rows.append({"id": x["key"][0], "suffix": x["key"][1], "name": db().name(x["key"][0]),
                     "slot": SLOTS[s], "replaces": gear.item_label(s),
                     "delta": rm[m]["Diff"], "noise": rm[m]["DiffSe"],
                     "deltas": {mm: rm[mm]["Diff"] for mm in METRICS},
                     "iterations": row["Iterations"], "tie_group": row["TieGroup"],
                     "verdict": verdict(rm[m]["Diff"], rm[m]["DiffSe"], rm[m]["Mean"], b[m]["Mean"],
                                        margin, objective.lower_better),
                     "source": db().sources(x["key"][0], ctx.rules.faction)})
    rows.sort(key=lambda x: x["delta"] if objective.lower_better else -x["delta"])
    counts = {}
    for x in rows:
        counts[x["verdict"]] = counts.get(x["verdict"], 0) + 1
    return {"metric": m, "base": {mm: b[mm]["Mean"] for mm in METRICS}, "rows": rows,
            "skipped": skipped, "items": n_items, "placements": len(sets), "verdicts": counts,
            "dropped": r.get("Dropped", 0), "ranking": ranking_info(r, False)}


def close_calls(ctx, gear, objective, tog, slots=None, n=4, target=None,
                iterations=None, **enc):
    """Per slot (default: the spec's close_call_slots), the best alternatives and
    how far behind the current item they are."""
    out = []
    vecs = ep_vectors(ctx, gear, objective, **enc)
    for s in ctx.sd["close_call_slots"] if slots is None else slots:
        if not gear.items[s]:
            continue
        alts = top_candidates(ctx, gear, s, n, objective, tog, vecs, **enc)
        out.append(compare(ctx, gear, s, alts, objective, target=target, iterations=iterations,
                           keep=n, **enc))
    return out
