"""Gear optimizer: EP-greedy seeds, a full-sim screen, a sim-scored hill climb.

Steps, each simmed with one seed for every candidate (common random numbers):
  1. Stat weights at the starting gear, for EP.
  2. Seeds: EP-greedy (or a given set with disallowed slots refilled), plus a
     forced-set seed per configured set (the spec's seed_sets, and per set
     toggle: its on_pieces while on, tank pieces for dtps/tmi and the others
     for tps/dps; its off_seed_sets while off).
  3. Screen: every allowed item of the spec's screen slots is simmed in the
     first seed, because procs and on-use effects do not show up in EP.
  4. Climb: per seed, slot by slot in a shuffled order, sim every candidate
     swap and keep the best one that beats the current score by 0.05%. Seeds
     climb in parallel.
  5. Rank the climbed sets against the starting gear on the sim's own Batch
     ranking (every distinct set shown, to the budget's Target ±): the first
     row wins (dtps_min_hp: the best objective score of the ranked means).
  6. Enchant pass on the winner, an optional extra climb pass with the chosen
     enchants, then one final sim to the budget's Target ±.

Constraints the sim does not enforce and this module does, over the whole set:
unique items, limit categories (707 Pix Xizzix trinkets, 710 Watchers
signets, 708 Artisan's Tier armor, ...) up to each category's count, and no
off-hand item beside a two-hander (Limits).
"""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import harness, pool, specs, tables
from . import weights as W
from .consts import (BUDGETS, LOWER_BETTER, METRICS, PAIRED, RANKING_CAP, SEED_CLIMB,
                     SEED_ENCH, SEED_FINAL, SEED_RANK, SEED_SCREEN, SEED_WEIGHTS, SLOTS)
from .gear import Gear
from .simdb import db

IMPROVE = 0.0005   # a swap must beat the current score by this fraction


class Limits:
    """Unique items and limit categories, counted over every slot of a set.

    A unique item is worn once. A limit category's items are worn up to its
    count: the rules profile's limit_quantity for the category, else the item
    database's (1 when the database does not state it).
    """

    def __init__(self, rules):
        self.overrides = getattr(rules, "limit_quantity", None) or {}

    def quantity(self, iid):
        cat = db().limcat(iid)
        if cat in self.overrides:
            return self.overrides[cat]
        return db().limit_quantity(iid)

    def over(self, ids):
        """Why the worn item ids break a unique or limit-category rule, or None."""
        seen, per_cat = set(), {}
        for iid in ids:
            if iid is None:
                continue
            if iid in seen and db().unique(iid):
                return f"{db().name(iid)} is unique"
            seen.add(iid)
            cat = db().limcat(iid)
            if cat is not None:
                per_cat[cat] = per_cat.get(cat, 0) + 1
                if per_cat[cat] > self.quantity(iid):
                    return f"more than {self.quantity(iid)} item(s) of limit category {cat}"
        return None

    def placing(self, items, slot, iid):
        """Why iid cannot replace slot's item in items, or None."""
        if slot == 15 and items[14] and _two_hand(items[14][0]):
            return f"the main hand, {db().name(items[14][0])}, is two-handed"
        if slot == 14 and items[15] and _two_hand(iid):
            return f"a two-hander leaves no off hand for {db().name(items[15][0])}"
        return self.over([it[0] for s, it in enumerate(items) if it and s != slot] + [iid])

    def trim(self, items, first=()):
        """items without the items that break a rule: the slots in `first`, then
        the rest in slot order, keep their item while the set stays within the
        rules."""
        out, kept = [None] * len(items), []
        for s in [*first, *(s for s in range(len(items)) if s not in first)]:
            it = items[s]
            if it and self.over(kept + [it[0]]) is None:
                out[s] = it
                kept.append(it[0])
        return out


def _two_hand(iid):
    return (db().item(iid) or {}).get("handType") == tables.HAND_TWO


class Context:
    """Spec, rules and pool: everything a sim question needs besides the gear."""

    def __init__(self, spec, rules, race=None, log=print, talents=None):
        self.spec = spec
        self.sd = harness.load_specs()[spec]
        self.base = harness.preset_path(spec)
        self.rules = rules
        self.race = race or rules.race
        tables.check_race(spec, self.race)
        self.talents = talents or None     # None: the preset's talents
        self.log = log
        self.pool = pool.load(spec, log)
        self.bykey = {(c["id"], c["suffix"]): c for c in self.pool}
        self.limits = Limits(rules)

    def toggles(self, given=None):
        """{name: on} for the spec's set toggles: defaults, then given."""
        return specs.toggles(self.sd, given)

    def fits(self, items, slot, iid):
        """Whether iid can replace slot's item in items (Limits)."""
        return self.limits.placing(items, slot, iid) is None

    def _player(self, j):
        j.setdefault("race", self.race)
        if self.talents:
            j.setdefault("talents", self.talents)
        return j

    def run(self, jobs, **kw):
        for j in jobs:
            self._player(j)
        return harness.run(jobs, self.base, **kw)

    def bulk(self, baseline, candidates, metric, *, rank_to_baseline=True, top_results=0,
             target=None, iterations=None, seed, on_progress=None):
        """Rank candidate jobs against a baseline job on upstream's Batch ranking
        (harness.bulk). metric: Dps, Tps, Dtps or Tmi. target: Target ± in percent
        of the mean (95 %); else a fixed iterations count."""
        if not target and not iterations:
            raise ValueError("a ranking needs a Target ± or an iterations count")
        req = {"baseline": self._player(baseline),
               "candidates": [self._player(j) for j in candidates],
               "metric": f"PrecisionMetric{metric}", "rankToBaseline": rank_to_baseline,
               "topResults": int(top_results or 0), "seed": int(seed)}
        if target:
            req["targetErrorPct"] = float(target)
            if iterations:
                raise ValueError("give a Target ± or an iterations count, not both")
        else:
            req["iterations"] = int(iterations)
        return harness.bulk(req, self.base, on_progress=on_progress)

    def allowed(self, c, tog):
        return self.rules.allowed(c, specs.off_sets(self.sd, tog))

    def reason(self, c, tog):
        return self.rules.excluded_reason(c, specs.off_sets(self.sd, tog))

    def cand(self, key):
        """Pool entry for (id, suffix); items outside the pool get a stub."""
        c = self.bykey.get(tuple(key))
        if c:
            return c
        it = db().item(key[0]) or {"name": f"item {key[0]}", "quality": 0}
        return {"id": key[0], "name": it["name"], "suffix": key[1], "slots": [-1],
                "q": it.get("quality", 0), "ilvl": db().ilvl(key[0]), "src": [],
                "setId": it.get("setId"), "armorType": it.get("armorType"), "st": []}

    def default_ench(self, g):
        opts = self.sd.get("enchant_options", {})
        return {int(s): v[0] for s, v in opts.items() if g.items[int(s)]}


class Optimizer:
    def __init__(self, ctx, objective, toggles, budget="quick", log=None, progress=None):
        if budget not in BUDGETS:
            raise ValueError(f"budget must be one of {', '.join(BUDGETS)}")
        self.ctx = ctx
        self.obj = objective
        self.toggles = dict(toggles)
        self.budget_name = budget
        self.b = BUDGETS[budget]
        self._lock = threading.Lock()
        self._log = log or ctx.log
        self.progress = progress or (lambda phase: None)
        self.screen = {}
        self.W = None

    def log(self, msg):
        with self._lock:
            self._log(msg)

    # --- helpers ---------------------------------------------------------------

    def allowed_in(self, slot):
        return [c for c in self.ctx.pool if slot in c["slots"] and self.ctx.allowed(c, self.toggles)]

    def best_suffix_by_id(self, slot, vec):
        best = {}
        for c in self.allowed_in(slot):
            e = W.ep(c, vec)
            if c["id"] not in best or e > best[c["id"]][0]:
                best[c["id"]] = (e, c)
        return best

    def sim(self, named_gears, iters, seed, **kw):
        jobs = [g.job(n, iterations=iters, seed=seed, **kw) for n, g in named_gears.items()]
        return self.ctx.run(jobs)

    # --- seeds -----------------------------------------------------------------

    def epgreedy(self, vec, forced=None):
        """EP-best allowed item per slot around the forced {slot: key} items,
        which go in first so no pick breaks a limit with a forced item."""
        forced = forced or {}
        g = Gear()
        for s, k in forced.items():
            g.items[s] = tuple(k)
        for s in range(len(SLOTS)):
            if s in forced:
                continue
            ranked = sorted(self.allowed_in(s), key=lambda c: -W.ep(c, vec))
            for c in ranked:
                if self.ctx.fits(g.items, s, c["id"]):
                    g.items[s] = (c["id"], c["suffix"])
                    break
        g.ench = self.ctx.default_ench(g)
        return g

    def refill(self, g, vec):
        """Keep g's allowed items within the limits (earlier slots first); EP-fill the rest."""
        items = [it if it and self.ctx.allowed(self.ctx.cand(it), self.toggles) else None
                 for it in g.items]
        keep = {s: it for s, it in enumerate(self.ctx.limits.trim(items)) if it}
        out = self.epgreedy(vec, keep)
        out.ench = {s: e for s, e in g.ench.items() if out.items[s]} or out.ench
        for s, e in self.ctx.default_ench(out).items():
            out.ench.setdefault(s, e)
        return out

    def set_pieces(self, set_id, names=None):
        """{slot: key} for a set's allowed pieces; with names, those pieces only.

        Several items can share a name at different ilvls; the highest ilvl wins.
        """
        out = {}
        for c in self.ctx.pool:
            if c.get("setId") != set_id or not self.ctx.allowed(c, self.toggles):
                continue
            if names is not None and c["name"] not in names:
                continue
            s = c["slots"][0]
            if s not in out or (c["ilvl"] or 0) > (self.ctx.cand(out[s])["ilvl"] or 0):
                out[s] = (c["id"], c["suffix"])
        return out

    def with_pieces(self, start, pieces, vec):
        """A forced-set seed: the set's pieces over the start set, else over EP-greedy.

        Over a start set, the other slots keep a climbed set's items, so the
        seed can reach a multi-piece bonus a one-slot climb cannot cross to.
        """
        if start is None:
            return self.epgreedy(vec, pieces)
        g = start.copy()
        for s, k in pieces.items():
            g.items[s] = k
        g.items = self.ctx.limits.trim(g.items, first=sorted(pieces))
        return self.refill(g, vec)

    def seeds(self, vec, start=None, start_label="seed_from"):
        sd = self.ctx.sd
        seeds = {}
        if start is not None:
            start = seeds[start_label] = self.refill(start, vec)
        else:
            seeds["ep"] = self.epgreedy(vec)
        for name, sid in (sd.get("seed_sets") or {}).items():
            pieces = self.set_pieces(sid)
            total = len(db().sets.get(sid, []))
            if pieces and len(pieces) == total:
                seeds[name] = self.with_pieces(start, pieces, vec)
            else:
                self.log(f"seed {name}: skipped, {len(pieces)}/{total} pieces allowed")
        variant = "tank" if self.obj.metric in LOWER_BETTER else "dps"
        for tname, t in sd["toggles"].items():
            if self.toggles.get(tname):
                names = t["on_pieces"].get(variant)
                if names:
                    pieces = self.set_pieces(t["set_id"], set(names))
                    seeds[f"{tname}_{variant}{len(names)}"] = self.with_pieces(start, pieces, vec)
                continue
            for name, sid in t["off_seed_sets"].items():
                pieces = self.set_pieces(sid)
                if pieces:
                    seeds[name] = self.with_pieces(start, pieces, vec)
        return seeds

    # --- screen ------------------------------------------------------------------

    def run_screen(self, g, vec):
        """Sim every allowed candidate of the screen slots in g. {slot: {key: out}}."""
        slots = self.ctx.sd.get("screen_slots", [])
        named, meta = {}, {}
        for s in slots:
            for _, c in self.best_suffix_by_id(s, vec).values():
                key = (c["id"], c["suffix"])
                if not self.ctx.fits(g.items, s, c["id"]):
                    continue
                n = f"s{s}|{key[0]}|{key[1]}"
                named[n] = g.with_slot(s, key)
                meta[n] = (s, key)
        self.log(f"screen: {len(named)} candidates in slots "
                 f"{', '.join(SLOTS[s] for s in slots)} at {self.b['screen_iters']} iterations")
        r = self.sim(named, self.b["screen_iters"], SEED_SCREEN)
        out = {s: {} for s in slots}
        for n, (s, key) in meta.items():
            if not r[n]["Err"]:
                out[s][key] = r[n]
        self.screen = out
        return out

    # --- climb -------------------------------------------------------------------

    def cands_for(self, s, g, vec, n_armor):
        best = self.best_suffix_by_id(s, vec)
        ranked = [c for _, c in sorted(best.values(), key=lambda t: -t[0])]
        scr = self.screen.get(s)
        if scr is None and PAIRED.get(s) in self.screen:
            # The pair's screen, for the items that fit this slot too.
            scr = {k: o for k, o in self.screen[PAIRED[s]].items() if s in self.ctx.cand(k)["slots"]}
        if scr:
            keys = sorted(scr, key=lambda k: -self.obj.score(scr[k]))
            out = [self.ctx.cand(k) for k in keys][: self.b["screen_top"]]
        else:
            out = ranked[:n_armor]
        climb_sets = set(self.ctx.sd.get("climb_set_ids") or [])
        for _, c in best.values():
            if c.get("setId") in climb_sets and c not in out:
                out.append(c)
        res = []
        for c in out:
            key = (c["id"], c["suffix"])
            if key == g.items[s]:
                continue
            if not self.ctx.fits(g.items, s, c["id"]):
                continue
            res.append(key)
        return res

    def climb(self, g, vec, label, passes, iters, seed=SEED_CLIMB):
        g = g.copy()
        cur = self.obj.score(self.sim({"b": g}, iters, seed)["b"])
        for p in range(passes):
            improved = False
            order = list(range(len(SLOTS)))
            random.Random(p).shuffle(order)
            for s in order:
                cs = self.cands_for(s, g, vec, self.b["armor_cands"])
                if not cs:
                    continue
                named = {f"{k[0]}|{k[1]}": g.with_slot(s, k) for k in cs}
                r = self.sim(named, iters, seed)
                bestk, bests = None, cur
                for k in cs:
                    sc = self.obj.score(r[f"{k[0]}|{k[1]}"])
                    if sc > bests + abs(cur) * IMPROVE:
                        bestk, bests = k, sc
                if bestk:
                    self.log(f"  [{label}] p{p} {SLOTS[s]}: {g.item_label(s)} -> "
                             f"{db().name(bestk[0])}  {cur:.2f} -> {bests:.2f}")
                    g.items[s] = bestk
                    for k2, v in self.ctx.default_ench(g).items():
                        g.ench.setdefault(k2, v)
                    cur, improved = bests, True
            if not improved:
                break
        return g, cur

    # --- enchants ------------------------------------------------------------------

    def ench_pass(self, g, rounds=2):
        opts = {int(s): v for s, v in self.ctx.sd.get("enchant_options", {}).items() if g.items[int(s)]}
        ench = dict(g.ench)
        for s, v in opts.items():
            ench.setdefault(s, v[0])
        for rnd in range(rounds):
            named, meta = {}, {}
            for s, v in opts.items():
                for e in v:
                    g2 = g.copy()
                    g2.ench = dict(ench)
                    g2.ench[s] = e
                    n = f"e{s}|{e}"
                    named[n], meta[n] = g2, (s, e)
            r = self.sim(named, self.b["ench_iters"], SEED_ENCH)
            changed = False
            for s, v in opts.items():
                best = max(v, key=lambda e: self.obj.score(r[f"e{s}|{e}"]))
                if best != ench[s]:
                    self.log(f"  enchant {SLOTS[s]}: {db().enchant_name(ench[s], s)} -> "
                             f"{db().enchant_name(best, s)}")
                    ench[s] = best
                    changed = True
            if not changed:
                break
        g = g.copy()
        g.ench = ench
        return g

    # --- ranking -------------------------------------------------------------------

    def rank_seeds(self, results, start_gear):
        """Rank the climbed seed sets against start_gear on the sim's Batch ranking.

        Seeds that climbed to the same set share one lane. Every distinct set is
        a shown row, run to the budget's Target ± until adjacent rows are in a
        settled order or measured to the tie margin. Returns (rows best first,
        ranking info); each row: seeds, mean, diff and se vs the start gear,
        tie_group, iterations, score. The first row is the rank order's, except
        for dtps_min_hp: the best objective score of the ranked means.
        """
        from .analysis import ranking_info
        groups = {}
        for n, (g, _) in results.items():
            groups.setdefault(g.key(), []).append(n)
        lanes = {names[0]: results[names[0]][0] for names in groups.values()}
        names_of = {names[0]: names for names in groups.values()}
        m, t = self.obj.metric, self.b["final_target"]
        self.log(f"rank: {len(lanes)} distinct set(s) from {len(results)} seed(s) against the "
                 f"starting gear, Target ±{t:g}% on {m}")
        r = self.ctx.bulk(start_gear.job("start"), [g.job(n) for n, g in lanes.items()], m,
                          rank_to_baseline=False, top_results=0, target=t, seed=SEED_RANK)
        rows = []
        for row in r["Rows"]:
            rm = row["Metrics"]
            o = {k: rm[k]["Mean"] for k in METRICS}
            o["Final"] = row["Final"]
            rows.append({"seeds": names_of[row["Name"]], "mean": round(rm[m]["Mean"], 3),
                         "diff": round(rm[m]["Diff"], 3), "se": round(rm[m]["DiffSe"], 3),
                         "tie_group": row["TieGroup"], "iterations": row["Iterations"],
                         "score": round(self.obj.score(o), 3)})
        if self.obj.min_hp:
            rows.sort(key=lambda x: -x["score"])
        info = ranking_info(r, to_baseline=False)
        for x in rows:
            self.log(f"  {'/'.join(x['seeds'])}: {m} {x['mean']:.2f}, {x['diff']:+.2f} ±{x['se']:.2f} "
                     f"vs start, tie group {x['tie_group']}, {x['iterations']} iterations")
        self.log(f"rank: {r['Seconds']:.0f} s, ±{(info['observed'] or 0):.3f}% reached")
        return rows, info

    # --- excluded report ---------------------------------------------------------

    def excluded_above(self, g, vec, limit=15):
        """Items the rules excluded that outrank the chosen item by EP, per slot."""
        rows = []
        seen = set()
        for s in range(len(SLOTS)):
            if not g.items[s]:
                continue
            chosen = W.ep(self.ctx.cand(g.items[s]), vec) if self.ctx.cand(g.items[s]).get("st") else 0
            per = []
            for c in self.ctx.pool:
                if s not in c["slots"] or c["id"] in seen:
                    continue
                why = self.ctx.reason(c, self.toggles)
                if why is None or why == "random suffix":
                    continue
                gain = W.ep(c, vec) - chosen
                if gain > 0:
                    per.append((gain, c, why))
            per.sort(key=lambda t: -t[0])
            for gain, c, why in per[:2]:
                seen.add(c["id"])
                rows.append({"slot": SLOTS[s], "id": c["id"], "name": c["name"],
                             "reason": why, "ep_gain": round(gain, 2)})
        rows.sort(key=lambda r: -r["ep_gain"])
        return rows[:limit]

    # --- run ---------------------------------------------------------------------

    def run(self, start=None, start_label="seed_from"):
        t0 = time.time()
        b = self.b
        self.progress("weights")
        wgear = start if start is not None else Gear.from_preset(self.ctx.base)
        m = self.obj.metric
        self.log(f"weights: measuring at {'the seed set' if start is not None else 'the preset gear'}, "
                 f"{W.ep_how(m, b['weight_target'], b['weight_iters'])}")
        r = W.for_ep(wgear, self.ctx.base, self.ctx.race, self.ctx.sd["weights"]["stats"], m,
                     self.ctx.sd["weights"]["unit"], target=b["weight_target"],
                     iterations=b["weight_iters"], talents=self.ctx.talents, seed=SEED_WEIGHTS)
        self.W = r["w"]
        self.log(f"weights: {r['seconds']:g} s, {min(r['samples'].values())}-"
                 f"{max(r['samples'].values())} paired iterations per stat")
        vec = W.ep_vector(self.W, self.obj.metric)

        self.progress("seeds")
        seeds = self.seeds(vec, start, start_label)
        self.log(f"seeds: {', '.join(seeds)}")

        self.progress("screen")
        self.run_screen(next(iter(seeds.values())), vec)

        self.progress("climb")
        self.log(f"climb: {len(seeds)} seed(s) in parallel, {b['passes']} pass(es), "
                 f"{b['climb_iters']} iterations")
        with ThreadPoolExecutor(max_workers=len(seeds)) as ex:
            futs = {n: ex.submit(self.climb, g, vec, n, b["passes"], b["climb_iters"])
                    for n, g in seeds.items()}
            results = {n: f.result() for n, f in futs.items()}
        for n, (_, sc) in results.items():
            self.log(f"  seed {n}: score {sc:.2f}")

        self.progress("rank")
        start_gear = start if start is not None else Gear.from_preset(self.ctx.base)
        ranking, rinfo = self.rank_seeds(results, start_gear)
        best_name = ranking[0]["seeds"][0]
        g = results[best_name][0]

        self.progress("enchants")
        self.log(f"enchants: best seed {best_name}, {b['ench_iters']} iterations")
        g = self.ench_pass(g)
        if b["post_ench_passes"]:
            self.progress("climb with enchants")
            g, _ = self.climb(g, vec, "post-ench", b["post_ench_passes"], b["climb_iters"] * 2, seed=304)

        self.progress("final")
        t = b["final_target"]
        self.log(f"final: Target ±{t:g}% on {self.obj.metric}, cap {RANKING_CAP} iterations")
        o = self.sim({"final": g}, RANKING_CAP, SEED_FINAL, concurrent=True, targetErrorPct=t,
                     targetMetric=f"PrecisionMetric{self.obj.metric}")["final"]
        if o["Err"]:
            raise harness.SimError(o["Err"])
        self.log(f"final: ±{o.get('ErrorPct', 0):.3f}% at {o['Iterations']} iterations")
        st = harness.status()
        return {
            "kind": "optimize", "spec": self.ctx.spec, "objective": self.obj.name,
            "metric": self.obj.metric, "toggles": self.toggles, "rules": self.ctx.rules.name,
            "rules_sha256": self.ctx.rules.sha256, "budget": self.budget_name,
            "race": self.ctx.race, "talents": self.ctx.talents, "encounter": "boss",
            "sim_sha": st["sim_sha"],
            "db_json_sha256": db().sha256,
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **g.to_json(),
            "desc": {SLOTS[s]: g.item_label(s) for s in range(len(SLOTS)) if g.items[s]},
            "eval": {k: o[k] for k in ("Dps", "Tps", "Dtps", "Tmi", "Cod", "DpsSd", "TpsSd", "DtpsSd", "TmiSd")},
            "final_iters": o["Iterations"], "final_target": t,
            "final_error_pct": o.get("ErrorPct"), "final": o["Final"], "sets": o["Sets"],
            "seeds": {n: round(sc, 3) for n, (_, sc) in results.items()}, "best_seed": best_name,
            "seed_ranking": ranking, "ranking": rinfo,
            "excluded": self.excluded_above(g, vec),
            "elapsed_s": round(time.time() - t0, 1),
        }
