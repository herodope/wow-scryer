"""Gear optimizer: EP-greedy seeds, a full-sim screen, a sim-scored hill climb.

Steps, each simmed with one seed for every candidate (common random numbers):
  1. Stat weights at the starting gear, for EP.
  2. Seeds: EP-greedy (or a given set with disallowed slots refilled), plus a
     forced-set seed per configured set (the spec's seed_sets, and per set
     toggle: its on_pieces while on, tank pieces for dtps/tmi and the others
     for tps/dps; its off_seed_sets while off).
  3. Screen: every allowed item of the spec's screen slots is simmed in the
     first seed, because procs and on-use effects do not show up in EP: all at a
     few iterations, then the best of each slot at the full count (first_cut).
  4. Climb: per seed, slot by slot in a shuffled order, sim every candidate
     swap and keep the best one that beats the current score by 0.05%. Seeds
     climb in parallel. A spec that takes both a two-hander and a one-hander
     with an off hand also tries the other kind at the main hand, as a pair.
  5. Finish: from the best climbed sets, the best swaps one and two slots at a
     time on the sim's own Batch ranking, until none is clearly ahead: two swaps
     can gain together what neither does alone (set bonuses, hit). Then the pairs
     of set pieces that switch on a bonus, whatever each piece is worth alone.
  6. Rank the climbed sets against the starting gear on the sim's own Batch
     ranking (every distinct set shown, to the budget's Target ±): the first
     row wins (dtps_min_hp: the best objective score of the ranked means).
  7. Enchant pass on the winner, an optional extra climb pass with the chosen
     enchants, then one final sim to the budget's Target ±.

Constraints the sim does not enforce and this module does, over the whole set:
unique items, limit categories (707 Pix Xizzix trinkets, 710 Watchers
signets, 708 Artisan's Tier armor, ...) up to each category's count, and no
off-hand item beside a two-hander (Limits).
"""

import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from itertools import combinations, product

from . import harness, pool, specs, tables
from . import weights as W
from .consts import (BONUS_TARGET, BUDGETS, FINISH_PER_SLOT, FINISH_ROUNDS, FINISH_TARGETS, LOWER_BETTER,
                     METRICS, PAIRED, RANKING_CAP, SCREEN_FIRST, SCREEN_KEEP, SEED_CLIMB, SEED_ENCH, SEED_FINAL,
                     SEED_FINISH, SEED_RANK, SEED_SCREEN, SEED_WEIGHTS, SLOTS)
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
        hand = (db().item(iid) or {}).get("handType")
        if (slot, hand) in ((14, tables.HAND_OFF), (15, tables.HAND_MAIN), (15, tables.HAND_TWO)):
            kind = {tables.HAND_OFF: "off-hand", tables.HAND_MAIN: "main-hand", tables.HAND_TWO: "two-hand"}[hand]
            return f"{db().name(iid)} is a {kind} item"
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


def mixed_hands(sd):
    """Whether the spec fills its hands either way: a two-hander, or a one-hander
    with something in the off hand."""
    return {"one_hand", "two_hand"} <= set(sd["pool"]["main_hand"]) and bool(sd["pool"]["off_hand"])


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
        self.mixed = mixed_hands(self.sd)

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

    def ench_options(self, g):
        """{slot: [effectId]}: the spec's enchant options that fit g's items."""
        out = {}
        for s, v in self.sd.get("enchant_options", {}).items():
            it = g.items[int(s)]
            fit = [e for e in v if it and db().enchant_fits(e, int(s), it[0])]
            if fit:
                out[int(s)] = fit
        return out

    def default_ench(self, g):
        return {s: v[0] for s, v in self.ench_options(g).items()}

    def other_hands(self, g):
        """g, whose hands changed kind, with the spec's first fitting weapon
        enchants: a one-hand enchant also fits a two-hander but is worth less."""
        g.ench = {s: e for s, e in g.ench.items() if s not in (14, 15)}
        return self.fit_ench(g)

    def rehand(self, g, worn):
        """g, made from the set worn by changing its hands, with weapon enchants
        that suit them: one that does not fit, and all of them when the hands
        changed kind, gives way to the spec's first that fits. A hand worn without
        an enchant stays without; no other slot is touched."""
        two = lambda s: bool(s.items[14]) and _two_hand(s.items[14][0])
        changed = two(g) != two(worn)
        had = {s for s in (14, 15) if worn.ench.get(s)}
        ench = {s: e for s, e in g.ench.items() if s not in (14, 15)}
        for s in (14, 15):
            if not g.items[s] or not (had if changed else s in had):
                continue
            e = g.ench.get(s)
            if changed or not e or not db().enchant_fits(e, s, g.items[s][0]):
                e = self.default_ench(g).get(s)
            if e:
                ench[s] = e
        g.ench = ench
        return g

    def fit_ench(self, g):
        """g with every weapon enchant its item cannot take replaced by the
        spec's first that fits, and empty slots given theirs."""
        g.ench = {s: e for s, e in g.ench.items()
                  if s not in (14, 15) or (g.items[s] and db().enchant_fits(e, s, g.items[s][0]))}
        for s, e in self.default_ench(g).items():
            g.ench.setdefault(s, e)
        return g


def either_way(g):
    """A key of set g that is the same with its rings or its trinkets swapped."""
    worn = [(it, g.ench.get(s)) for s, it in enumerate(g.items)]
    for a, b in ((10, 11), (12, 13)):
        worn[a], worn[b] = sorted((worn[a], worn[b]), key=str)
    return tuple(worn)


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
        self.unscreened = {}
        self.W = None
        self._ranked = {}       # (slot, EP vector): best_suffix_by_id
        self._simmed = {}       # (gear key, iterations, seed): result
        self._bonuses = None    # set_bonuses
        self._short = {}        # kind of change: (keys tried, keys kept), of the set being finished: shortlist
        self._finished = None   # {either_way(set): that set finished}, while finish_best runs with finish_keep
        self.low_vec = None     # EP below the hit and expertise caps, where that differs

    def log(self, msg):
        with self._lock:
            self._log(msg)

    # --- helpers ---------------------------------------------------------------

    def allowed_in(self, slot):
        return [c for c in self.ctx.pool if slot in c["slots"] and self.ctx.allowed(c, self.toggles)]

    def best_suffix_by_id(self, slot, vec):
        """{item id: (EP, pool entry)} of the slot's allowed items, each with its
        best suffix by EP."""
        at = (slot, tuple(vec))
        if at not in self._ranked:
            self._ranked[at] = self._best_suffixes(slot, vec)
        return self._ranked[at]

    def _best_suffixes(self, slot, vec):
        best = {}
        for c in self.allowed_in(slot):
            e = W.ep(c, vec)
            if c["id"] not in best or e > best[c["id"]][0]:
                best[c["id"]] = (e, c)
        return best

    def sim(self, named_gears, iters, seed, **kw):
        """{name: result}. A set already simmed at this count and seed is not run
        again: the same job gives the same result, and seeds and passes meet."""
        keys = {n: (g.key(), iters, seed, *sorted(kw.items())) for n, g in named_gears.items()}
        todo = {}
        for n, k in keys.items():
            if k not in self._simmed:
                todo.setdefault(k, n)
        r = self.ctx.run([named_gears[n].job(n, iterations=iters, seed=seed, **kw) for n in todo.values()])
        self._simmed.update({k: r[n] for k, n in todo.items()})
        return {n: self._simmed[k] for n, k in keys.items()}

    # --- seeds -----------------------------------------------------------------

    def fill(self, g, s, vec, two=None):
        """Put the EP-best allowed item that fits into slot s of g; its EP, or None.
        two: only two-handers (True) or only other items (False)."""
        for c in sorted(self.allowed_in(s), key=lambda c: -W.ep(c, vec)):
            if two is not None and _two_hand(c["id"]) != two:
                continue
            if self.ctx.fits(g.items, s, c["id"]):
                g.items[s] = (c["id"], c["suffix"])
                return W.ep(c, vec)
        return None

    def hands(self, g, vec, two):
        """(g with the EP-best two-hander, or one-hander and off hand, and fitting
        enchants; their EP), or None when the rules allow no such main hand."""
        g = g.copy()
        g.items[14] = g.items[15] = None
        ep = self.fill(g, 14, vec, two)
        if ep is None:
            return None
        if not two:
            ep += self.fill(g, 15, vec) or 0
        return self.ctx.other_hands(g), ep

    def epgreedy(self, vec, forced=None):
        """EP-best allowed item per slot around the forced {slot: key} items,
        which go in first so no pick breaks a limit with a forced item. A spec
        with mixed hands takes the two-hander or the pair, whichever has more EP."""
        forced = forced or {}
        g = Gear()
        for s, k in forced.items():
            g.items[s] = tuple(k)
        for s in range(len(SLOTS)):
            if s in forced:
                continue
            if s in (14, 15) and self.ctx.mixed and not {14, 15} & set(forced):
                if s == 14:
                    ways = [h for h in (self.hands(g, vec, True), self.hands(g, vec, False)) if h]
                    if ways:
                        g.items = max(ways, key=lambda h: h[1])[0].items
                continue
            self.fill(g, s, vec)
        g.ench = self.ctx.default_ench(g)
        return g

    def refill(self, g, vec):
        """Keep g's allowed items within the limits (earlier slots first); EP-fill the rest."""
        items = [it if it and self.ctx.allowed(self.ctx.cand(it), self.toggles) else None
                 for it in g.items]
        keep = {s: it for s, it in enumerate(self.ctx.limits.trim(items)) if it}
        out = self.epgreedy(vec, keep)
        out.ench = {s: e for s, e in g.ench.items() if out.items[s]} or out.ench
        return self.ctx.fit_ench(out)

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
            total = db().set_size(sid)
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
        """Sim every allowed candidate of the screen slots in g. {slot: {key: out}}.

        An item that clashes with another slot of g (a unique trinket worn in the
        other trinket slot) has no score: it goes to self.unscreened, and the climb
        tries it wherever it fits by then."""
        slots = self.ctx.sd.get("screen_slots", [])
        self.unscreened = {s: [] for s in slots}
        named, meta = {}, {}
        two = pair = None
        if self.ctx.mixed:
            # Weapons are screened in a set of their own kind: a two-hander with no
            # off hand, a one-hander or an off-hand item beside the EP-best other.
            two, pair = [h and h[0] for h in (self.hands(g, vec, t) for t in (True, False))]
        for s in slots:
            for _, c in self.best_suffix_by_id(s, vec).values():
                key = (c["id"], c["suffix"])
                b = g
                if self.ctx.mixed and s in (14, 15):
                    b = two if _two_hand(c["id"]) else pair
                if not b:
                    continue
                if not self.ctx.fits(b.items, s, c["id"]):
                    self.unscreened[s].append(key)
                    continue
                n = f"s{s}|{key[0]}|{key[1]}"
                named[n] = b.with_slot(s, key)
                meta[n] = (s, key)
        iters = self.b["screen_iters"]
        first = round(iters * SCREEN_FIRST)
        self.log(f"screen: {len(named)} candidates in slots "
                 f"{', '.join(SLOTS[s] for s in slots)} at {first} iterations")
        keep = self.first_cut(named, meta, first)
        self.log(f"screen: the best {len(keep)} again at {iters} iterations")
        r = self.sim({n: named[n] for n in keep}, iters, SEED_SCREEN)
        out = {s: {} for s in slots}
        for n in keep:
            s, key = meta[n]
            if not r[n]["Err"]:
                out[s][key] = r[n]
        self.screen = out
        return out

    def first_cut(self, named, meta, iters):
        """The screen's candidates worth the full iterations, by a short sim of each:
        per slot the best SCREEN_KEEP * screen_top, and every one within a standard
        error of the difference to the last of them. With mixed hands the main hand
        keeps that many of each kind, since the climb takes the best of both."""
        r = self.sim(named, iters, SEED_SCREEN)
        groups = {}
        for n, (s, key) in meta.items():
            if not r[n]["Err"]:
                kind = _two_hand(key[0]) if self.ctx.mixed and s == 14 else None
                groups.setdefault((s, kind), []).append(n)
        n_keep = SCREEN_KEEP * self.b["screen_top"]
        var = lambda n: r[n].get(self.obj.metric + "Sd", 0.0) ** 2 / iters
        out = []
        for names in groups.values():
            names.sort(key=lambda n: -self.obj.score(r[n]))
            last = names[:n_keep][-1]
            floor = self.obj.score(r[last])
            out += [n for i, n in enumerate(names)
                    if i < n_keep or self.obj.score(r[n]) >= floor - (var(n) + var(last)) ** 0.5]
        return out

    # --- climb -------------------------------------------------------------------

    def cands_for(self, s, g, vec, n_armor):
        best = self.best_suffix_by_id(s, vec)
        ranked = [c for _, c in sorted(best.values(), key=lambda t: -t[0])]
        scr, rest = self.screen.get(s), self.unscreened.get(s, [])
        if scr is None and PAIRED.get(s) in self.screen:
            # The pair's screen, for the items that fit this slot too.
            fits_here = lambda k: s in self.ctx.cand(k)["slots"]
            scr = {k: o for k, o in self.screen[PAIRED[s]].items() if fits_here(k)}
            rest = [k for k in self.unscreened.get(PAIRED[s], []) if fits_here(k)]
        if scr:
            keys = sorted(scr, key=lambda k: -self.obj.score(scr[k]))
            if self.ctx.mixed and s == 14 and g.items[14]:
                worn = _two_hand(g.items[14][0])     # the other kind goes in as a pair (hand_swaps)
                keys, rest = ([k for k in ks if _two_hand(k[0]) == worn] for ks in (keys, rest))
            out = [self.ctx.cand(k) for k in keys[: self.b["screen_top"]] + rest]
        else:
            out = ranked[:n_armor]
            if self.low_vec:
                low = sorted(self.best_suffix_by_id(s, self.low_vec).values(), key=lambda t: -t[0])
                out += [c for _, c in low[:n_armor] if c not in out]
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

    def hand_swaps(self, g, vec):
        """The sets that change g's hands to the other kind: the best two-handers
        with no off hand, or the best one-handers with the best off-hand items."""
        if not self.ctx.mixed or not g.items[14]:
            return []
        to_two = not _two_hand(g.items[14][0])
        bare = g.copy()
        bare.items[14] = bare.items[15] = None

        def best(s, n, two=None):
            scr = self.screen.get(s) or {}
            keys = sorted(scr, key=lambda k: -self.obj.score(scr[k])) if scr else [
                (c["id"], c["suffix"]) for _, c in
                sorted(self.best_suffix_by_id(s, vec).values(), key=lambda t: -t[0])]
            return [k for k in keys if two is None or _two_hand(k[0]) == two][:n]

        out = []
        for mh in best(14, self.b["screen_top"] if to_two else 3, to_two):
            for oh in [None] if to_two else best(15, 3):
                t = bare.with_slot(14, mh)
                t.items[15] = oh
                if self.ctx.limits.over([it[0] for it in t.items if it]) is None:
                    out.append(self.ctx.other_hands(t))
        return out

    def climb(self, g, vec, label, passes, iters, seed=SEED_CLIMB):
        g = g.copy()
        cur = self.obj.score(self.sim({"b": g}, iters, seed)["b"])
        for p in range(passes):
            improved = False
            order = list(range(len(SLOTS)))
            random.Random(p).shuffle(order)
            for s in order:
                named = {f"{k[0]}|{k[1]}": g.with_slot(s, k)
                         for k in self.cands_for(s, g, vec, self.b["armor_cands"])}
                if s == 14:
                    named.update((f"hands{i}", t) for i, t in enumerate(self.hand_swaps(g, vec)))
                if not named:
                    continue
                r = self.sim(named, iters, seed)
                best, bests = None, cur
                for n, t in named.items():
                    sc = self.obj.score(r[n])
                    if sc > bests + abs(cur) * IMPROVE:
                        best, bests = t, sc
                if best:
                    new = db().name(best.items[s][0])
                    if s == 14 and best.items[15] != g.items[15]:
                        new += f", off hand {best.item_label(15)}"
                    self.log(f"  [{label}] p{p} {SLOTS[s]}: {g.item_label(s)} -> "
                             f"{new}  {cur:.2f} -> {bests:.2f}")
                    g = self.ctx.fit_ench(best.copy())
                    cur, improved = bests, True
            if not improved:
                break
        return g, cur

    # --- finish ------------------------------------------------------------------

    def finish(self, g, vec, label, others=()):
        """g after the best changes of one or two slots, taken one at a time until
        none is clearly ahead, then the best pair of set pieces that switches on
        a bonus. others: more sets whose items are tried in g. A set that an
        earlier finish of this finish_best went through ends as that one did."""
        self._short, path = {}, []
        for _ in range(FINISH_ROUNDS):
            if self._finished is not None:
                at = either_way(g)
                if at in self._finished:
                    self.log(f"  [{label}] finish: a set already finished")
                    g = self._finished[at]
                    break
                path.append(at)
            moves = self.best_moves(g, vec, others)
            moves += self.move_pairs(moves)
            why = "finish"
            won = self.best_ahead(g, {str(i): t for i, (_, t) in enumerate(moves)}) if moves else None
            if not won:
                moves, why = self.best_bonus_moves(g, vec), "finish, set bonus"
                won = (self.best_ahead(g, {str(i): t for i, (_, t) in enumerate(moves)},
                                       min(BONUS_TARGET, self.b["finish_target"])) if moves else None)
            if not won:
                break
            move, gain = moves[int(won[0])], won[1]
            self.log(f"  [{label}] {why}: {self.move_label(g, move)}  {gain:+.2f}")
            g = self.ctx.fit_ench(move[1].copy())
        for at in path:
            self._finished.setdefault(at, g)
        return g

    def shortlist(self, kind, moves):
        """The finish_keep best of the moves by a sim of a quarter of finish_iters.
        After the first round of a set, only the moves kept the round before and
        those not tried yet are looked at. All of them when finish_keep is 0."""
        keep = self.b["finish_keep"]
        if not keep:
            return moves

        def key(m):
            return tuple((s, m[1].items[s]) for s in sorted(m[0]))
        tried, kept = self._short.get(kind, (set(), set()))
        moves = [m for m in moves if key(m) in kept or key(m) not in tried]
        tried = tried | {key(m) for m in moves}
        if len(moves) > keep:
            r = self.sim({str(i): t for i, (_, t) in enumerate(moves)}, self.b["finish_iters"] // 4, SEED_FINISH)
            order = sorted(range(len(moves)), key=lambda i: -self.obj.score(r[str(i)]))
            moves = [moves[i] for i in sorted(order[:keep])]
        self._short[kind] = tried, {key(m) for m in moves}
        return moves

    def moves(self, g, vec, others=()):
        """Every single swap worth a short sim, as ({changed slots}, set)."""
        out = []
        for s in range(len(SLOTS)):
            keys = self.cands_for(s, g, vec, 2 * self.b["armor_cands"])
            for o in others:
                k = o.items[s]
                if not k or k == g.items[s] or k in keys or not self.ctx.fits(g.items, s, k[0]):
                    continue
                if s == 14 and g.items[14] and _two_hand(k[0]) != _two_hand(g.items[14][0]):
                    continue                            # the other kind goes in as a pair (hand_swaps)
                keys.append(k)
            out += [({s}, g.with_slot(s, k)) for k in keys]
        return out + [({14, 15}, t) for t in self.hand_swaps(g, vec)]

    def best_moves(self, g, vec, others=()):
        """The best finish_moves swaps by a short sim, few of one slot. A swap that
        sims exactly as g or as another of its slot has the same stats: left out."""
        moves = self.shortlist("swap", self.moves(g, vec, others))
        r = self.sim({"b": g, **{str(i): t for i, (_, t) in enumerate(moves)}},
                     self.b["finish_iters"], SEED_FINISH)
        score = {i: self.obj.score(r[str(i)]) for i in range(len(moves))}
        base, out, seen, per = self.obj.score(r["b"]), [], set(), {}
        for i in sorted(score, key=lambda i: -score[i]):
            slot = min(moves[i][0])
            if (r[str(i)]["Err"] or score[i] == base or (slot, score[i]) in seen
                    or per.get(slot, 0) >= FINISH_PER_SLOT):
                continue
            seen.add((slot, score[i]))
            per[slot] = per.get(slot, 0) + 1
            out.append(moves[i])
        return out[: self.b["finish_moves"]]

    def move_pairs(self, moves):
        """Every two of the moves that change different slots and fit together."""
        out = []
        for (sa, a), (sb, b) in combinations(moves, 2):
            if sa & sb:
                continue
            t = a.copy()
            for s in sb:
                t.items[s] = b.items[s]
                t.ench.pop(s, None)
                if s in b.ench:
                    t.ench[s] = b.ench[s]
            if self.ctx.limits.over([it[0] for it in t.items if it]) is None:
                out.append((sa | sb, t))
        return out

    def set_bonuses(self, vec):
        """{set id: (piece counts with a bonus, {slot: [key]})} of the sets with two
        or more allowed pieces. The counts are the sim's own, from the stats of
        the pieces worn alone; a slot has its best piece by EP, a ring, trinket
        or weapon slot its best two."""
        if self._bonuses is not None:
            return self._bonuses
        paired = {*PAIRED, *PAIRED.values()}
        pieces = {}
        for s in range(len(SLOTS)):
            for _, c in sorted(self.best_suffix_by_id(s, vec).values(), key=lambda t: -t[0]):
                if c.get("setId"):
                    keys = pieces.setdefault(c["setId"], {}).setdefault(s, [])
                    if len(keys) < (2 if s in paired else 1):
                        keys.append((c["id"], c["suffix"]))
        worn = {}
        for sid, by_slot in pieces.items():
            g, ids = Gear(), set()
            for s, keys in by_slot.items():
                k = next((k for k in keys if k[0] not in ids), None)
                if k:
                    g.items[s] = k
                    ids.add(k[0])
            if len(ids) > 1:
                worn[str(sid)] = g
        r = self.sim(worn, 1, SEED_FINISH, statsOnly=True) if worn else {}
        counts = {sid: {int(n) for t in r[sid].get("Sets") or [] for n in re.findall(r"\((\d+)pc\)$", t)}
                  for sid in worn}
        self._bonuses = {int(sid): (n, pieces[int(sid)]) for sid, n in counts.items() if n}
        return self._bonuses

    def bonus_moves(self, g, vec):
        """Every two pieces of one set that together switch on a bonus neither does
        alone, as ({changed slots}, set)."""
        out = []
        for sid, (counts, by_slot) in self.set_bonuses(vec).items():
            worn = {s: it[0] for s, it in enumerate(g.items) if it and self.ctx.cand(it).get("setId") == sid}
            if len(set(worn.values())) + 2 not in counts:
                continue
            for sa, sb in combinations([s for s in by_slot if s not in worn], 2):
                for a, b in product(by_slot[sa], by_slot[sb]):
                    if a[0] == b[0] or {a[0], b[0]} & set(worn.values()):
                        continue
                    t = g.with_slot(sa, a).with_slot(sb, b)
                    if (self.ctx.limits.over([it[0] for it in t.items if it])
                            or (t.items[14] and t.items[15] and _two_hand(t.items[14][0]))):
                        continue
                    out.append(({sa, sb}, self.ctx.fit_ench(t) if {sa, sb} & {14, 15} else t))
        return out

    def best_bonus_moves(self, g, vec):
        """The best finish_moves of the bonus_moves by a short sim, of three times
        as many by one of a quarter the length."""
        moves, n = self.bonus_moves(g, vec), self.b["finish_moves"]
        if len(moves) > self.b["finish_keep"]:
            moves = self.shortlist("bonus", moves)
        for iters, keep in ((self.b["finish_iters"] // 4, 3 * n), (self.b["finish_iters"], n)):
            if len(moves) > keep:
                r = self.sim({str(i): t for i, (_, t) in enumerate(moves)}, iters, SEED_FINISH)
                good = [i for i in range(len(moves)) if not r[str(i)]["Err"]]
                good.sort(key=lambda i: -self.obj.score(r[str(i)]))
                moves = [moves[i] for i in good[:keep]]
        return moves

    def move_label(self, g, move):
        return ", ".join(f"{SLOTS[s]} {g.item_label(s)} -> {move[1].item_label(s)}" for s in sorted(move[0]))

    def best_ahead(self, g, sets, target=None):
        """(name, gain) of the best of sets when it beats g, or None. DPS and TPS:
        on the Batch ranking to target (the budget's finish_target), ahead by
        IMPROVE and 2 paired standard errors. DTPS and TMI with finish_keep: on
        the ranking to FINISH_TARGETS, ahead by IMPROVE and 1 standard error.
        Without it, and for a health floor, which the ranking does not score: by
        score at a fixed count, raised as the square of a finer target."""
        m = self.obj.metric
        target = target or self.b["finish_target"]
        lower = m in LOWER_BETTER
        if lower and (self.obj.min_hp or not self.b["finish_keep"]):
            iters = round(self.b["finish_fixed"] * (self.b["finish_target"] / target) ** 2)
            r = self.sim({"b": g, **sets}, iters, SEED_FINISH)
            base = self.obj.score(r["b"])
            name = max(sets, key=lambda n: self.obj.score(r[n]))
            gain = self.obj.score(r[name]) - base
            return (name, gain) if gain > abs(base) * IMPROVE else None
        if lower:
            target = FINISH_TARGETS[m]
        r = self.ctx.bulk(g.job("b"), [t.job(n) for n, t in sets.items()], m, rank_to_baseline=False,
                          top_results=1, target=target, seed=SEED_FINISH)
        sign = -1 if lower else 1
        rows = [(sign * x["Metrics"][m]["Diff"], x["Metrics"][m]["DiffSe"], x["Name"]) for x in r["Rows"]]
        if not rows:
            return None
        gain, se, name = max(rows)
        least = max((1 if lower else 2) * se, r["Baseline"]["Metrics"][m]["Mean"] * IMPROVE)
        return (name, gain) if gain > least else None

    def finish_best(self, results, vec):
        """results with the best finish_seeds distinct climbed sets finished."""
        self._finished = {} if self.b["finish_keep"] else None
        sets = {}
        for n, (g, sc) in sorted(results.items(), key=lambda t: -t[1][1]):
            sets.setdefault(g.key(), (n, g, sc))
        for n, g, sc in list(sets.values())[: self.b["finish_seeds"]]:
            done = self.finish(g, vec, n, [o for o, _ in results.values() if o.key() != g.key()])
            results = {k: (done, v[1]) if v[0].key() == g.key() else v for k, v in results.items()}
        return results

    # --- enchants ------------------------------------------------------------------

    def ench_pass(self, g, rounds=2):
        opts = self.ctx.ench_options(g)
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
                    self.log(f"  enchant {SLOTS[s]}: {db().enchant_name(ench[s], s, g.items[s][0])} -> "
                             f"{db().enchant_name(best, s, g.items[s][0])}")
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

    def worn_ep(self, g, s, vec):
        c = self.ctx.cand(g.items[s]) if g.items[s] else {}
        return W.ep(c, vec) if c.get("st") else 0

    def excluded_above(self, g, vec, limit=15):
        """Items the rules excluded that outrank the chosen item by EP, per slot."""
        rows = []
        seen = set()
        for s in range(len(SLOTS)):
            if not g.items[s]:
                continue
            chosen = self.worn_ep(g, s, vec)
            off = self.worn_ep(g, 15, vec) if s == 14 else 0
            per = []
            for c in self.ctx.pool:
                if s not in c["slots"] or c["id"] in seen:
                    continue
                why = self.ctx.reason(c, self.toggles)
                if why is None or why == "random suffix":
                    continue
                # A two-hander replaces the worn pair, so it has to beat both.
                gain = W.ep(c, vec) - chosen - (off if _two_hand(c["id"]) else 0)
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
        stats = self.ctx.sd["weights"]["stats"]

        def weigh(stats, bonus=None):
            # Below a cap the weight only picks candidates, so a third of the precision does.
            return W.for_ep(wgear, self.ctx.base, self.ctx.race, stats, m, self.ctx.sd["weights"]["unit"],
                            target=b["weight_target"] * (3 if bonus else 1), iterations=b["weight_iters"],
                            talents=self.ctx.talents, seed=SEED_WEIGHTS,
                            extra={"bonus": bonus} if bonus else None)

        r = weigh(stats)
        self.W = r["w"]
        self.log(f"weights: {r['seconds']:g} s, {min(r['samples'].values())}-"
                 f"{max(r['samples'].values())} paired iterations per stat")
        vec = W.ep_vector(self.W, self.obj.metric)
        low, raised = W.below_caps(r, stats, m, weigh)
        if low:
            self.low_vec = W.ep_vector(low, m)
            self.log(f"weights: {', '.join(raised)} worth more below that gear's cap; unscreened slots "
                     "also try the best items by EP there")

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

        self.progress("finish")
        self.log(f"finish: up to {b['finish_seeds']} of the climbed sets, one and two swaps at a time, then pairs of set pieces")
        climbed = results
        results = self.finish_best(results, vec)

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
            "seeds": {n: round(sc, 3) for n, (_, sc) in climbed.items()}, "best_seed": best_name,
            "seed_ranking": ranking, "ranking": rinfo,
            "excluded": self.excluded_above(g, vec),
            "elapsed_s": round(time.time() - t0, 1),
        }
