"""The sim questions, as functions returning compact text.

Shared by the MCP tools and the `scryer sim` command, so both answer
identically. Every answer names the sim sha, the rules profile, the
iterations and the noise of what it reports.
"""

import json
import re
from pathlib import Path

from . import analysis, casts, harness, jobs, pins, results, specs, tables
from . import characters as C
from . import weights as W
from .consts import (BUDGETS, DEFAULT_EP_CI, DEFAULT_TARGET, EP_TARGET_METRICS, METRICS,
                     RANKING_CAP, SETTLE_Z, SLOT_ALIASES, SLOT_INDEX, SLOTS, STAT_HP, STAT_INDEX,
                     WEIGHTS_FLOOR, WEIGHTS_MAX_MULT, Z90)
from .gear import Gear
from .objective import parse as parse_objective
from .optimize import Context, Optimizer
from .paths import current
from .report import delta_pm, gear_table, metrics_line, signed, table
from .rules import Rules, RulesError, list_profiles, missing_step, new_profile, templates
from .simdb import db

DEFAULT_SPEC = "prot_paladin"
CREDIT = (f"The sim is wowsims/forever (MIT license), built locally from source: "
          f"{pins.SIM_SITE} and {pins.SIM_REPO_URL.removesuffix('.git')}")

_ctx_cache = {}


# --- shared state -------------------------------------------------------------


def _state():
    return jobs.read_json(current().state, {})


def _spec_def(spec):
    specs = harness.load_specs()
    if spec not in specs:
        raise ValueError(f"unknown spec {spec!r}; known: {', '.join(sorted(specs))}")
    return specs[spec]


def default_rules(spec=None):
    """The rules profile last used for this spec, else the spec's default_rules,
    else the last profile that suits the spec's class.

    Remembered per spec: profiles carry spec constraints (a tank profile can be
    plate only), so one spec's choice must not carry over to another. A profile
    suits a class that can be its race and, when it is plate only, wear plate.
    """
    spec = spec or DEFAULT_SPEC
    profiles = list_profiles()
    if not profiles:
        raise RulesError(missing_step())
    last = (_state().get("last_rules_by_spec") or {}).get(spec)
    if last in profiles:
        return last
    dflt = _spec_def(spec).get("default_rules")
    if dflt in profiles:
        return dflt
    for name in reversed(profiles):
        if _suits(name, spec):
            return name
    raise RulesError(f"no rules profile suits {spec} (have: {', '.join(profiles)}). Make one: scryer "
                     f"sim rules new {dflt or spec} --from {'|'.join(templates())} --race <proto race>; "
                     f"races for the class: {', '.join(tables.races_for(spec))}")


def _suits(name, spec):
    try:
        r = Rules(name)
    except (RulesError, ValueError):
        return False
    try:
        caps = tables.class_caps(spec)
    except (RuntimeError, OSError):
        return True         # no built sim to read the tables from
    return r.race in caps["races"] and not (r.data.get("armor_slots_plate_only")
                                            and 4 not in caps["armor"])


def default_metric(spec=None):
    return _spec_def(spec or DEFAULT_SPEC).get("default_metric", "tps")


def _remember_rules(spec, name):
    st = _state()
    by_spec = st.get("last_rules_by_spec") or {}
    if by_spec.get(spec) != name:
        by_spec[spec] = name
        st["last_rules_by_spec"] = by_spec
        state = current().state
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(st, indent=1), encoding="utf-8")


def context(spec=None, rules=None, race=None, log=None, talents=None):
    spec = spec or DEFAULT_SPEC
    _spec_def(spec)
    harness.require_built()     # a new install learns the build step before the rules step
    rname = rules or default_rules(spec)
    key = (spec, rname, race, talents or None, harness.build_info().get("sim_sha"))
    if key not in _ctx_cache or log is not None:
        r = Rules(rname)
        _ctx_cache[key] = Context(spec, r, race, log=log or (lambda m: None), talents=talents)
    _remember_rules(spec, rname)
    return _ctx_cache[key]


def character_setup(gear, spec=None, race=None):
    """(spec, race, talents, profile) for a 'character:<name>' gear argument.

    The spec defaults to the one whose spec file's "character" entry matches the
    profile, and the race to the profile's. The character's talents apply when
    the sim spec is the character's own spec; for another spec of the class the
    preset's talents stay. Any other gear argument passes through unchanged.
    """
    if not C.is_ref(gear):
        return spec, race, None, None
    p = C.from_ref(gear)
    own = C.sim_spec(p)
    if spec is None:
        if not own:
            raise ValueError(f"{C.label(p)}: no local sim spec for {p.get('spec') or '?'} "
                             f"{p['class']}. Configured: {C.configured()}. Pass spec= to sim "
                             "this gear as one of those.")
        spec = own
    want = (_spec_def(spec).get("character") or {}).get("class")
    if want and want != p["class"]:
        raise ValueError(f"{C.label(p)} is a {p['class']}; spec {spec} sims a {want}")
    return spec, race or C.race(p), (p.get("talents") or None) if spec == own else None, p


def race_label(race, spec=None):
    """The race as printed in results. A race/class pair the original game did
    not have (Undead paladins, Skyborne of any class) carries a note, where a
    reader who knows Classic would question it."""
    try:
        cls = tables.player(spec or DEFAULT_SPEC)["className"]
        ok = race in tables.class_caps(spec or DEFAULT_SPEC)["races"]
    except (KeyError, ValueError, RuntimeError, OSError):
        return str(race)        # no built sim to read the tables from
    if ok and tables.new_in_forever(cls, race):
        who = f"{race.removeprefix('Race')} {cls.removeprefix('Class').lower()}s"
        return f"{race} ({who} are valid in WoW Forever, not an error)"
    return str(race)


def header(ctx, extra=""):
    st = harness.status()
    sha = (st["sim_sha"] or "unbuilt")[:8]
    h = f"wowsims/forever {sha} · {ctx.spec} · rules {ctx.rules.describe()} · {race_label(ctx.race, ctx.spec)}"
    if ctx.talents:
        h += f" · talents {ctx.talents} (the character's)"
    if st["problems"]:
        h += "\nWARNING: " + "; ".join(st["problems"])
    return h + (f" · {extra}" if extra else "")


def parse_slot(slot):
    s = str(slot).strip().lower().replace("-", "_")
    if s.isdigit() and int(s) < len(SLOTS):
        return int(s)
    if s in SLOT_INDEX:
        return SLOT_INDEX[s]
    if s in SLOT_ALIASES:
        return SLOT_ALIASES[s]
    if s.replace(" ", "_") in SLOT_INDEX:
        return SLOT_INDEX[s.replace(" ", "_")]
    raise ValueError(f"unknown slot {slot!r}; use one of {', '.join(SLOTS)}")


def load_gear(ctx, gear, profile=None):
    """(Gear, label). gear: .gear.siml text, a sim result set '<id>/<set>', a job
    id, a path to a .siml file, 'character:<name>' for a character's equipped
    gear, or 'preset' for the spec preset's own gear. profile: the character's
    profile when the caller already looked it up."""
    g = (gear or "preset").strip()
    if g == "preset":
        return Gear.from_preset(ctx.base), "the spec preset's gear"
    if C.is_ref(g):
        p = profile or C.from_ref(g)
        gg, notes = C.gear(p)
        lab = (f"{C.label(p)}: equipped gear, race and talents; buffs, consumables and "
               f"rotation are the preset's")
        return gg, lab + "".join(f"\n  not simmed: {n}" for n in notes)
    if "\n" in g or g.startswith("siml"):
        return Gear.from_siml(g, ctx.base), "the given .gear.siml"
    if re.fullmatch(r"\d{4}-\d\d-\d\d_[\w.-]+/[\w.:-]+", g):
        gg, _, _, _ = results.resolve_set(g)
        return gg, f"sim result {g}"
    if (jobs.root() / g / "args.json").exists():
        return Gear.from_json(jobs.result(g)), f"job {g}"
    p = Path(g)
    if p.suffix == ".siml" and p.is_file():
        return Gear.from_siml(p.read_text(encoding="utf-8"), ctx.base), p.name
    raise ValueError("gear must be .gear.siml text, a sim result set id like "
                     "2026-12-05_prot_tps/tps_t05, an optimize job id, a .siml path, "
                     "'character:<name>', or 'preset'")


def _enc(encounter, targets, tschool):
    return analysis.encounter_overrides(encounter or "boss", targets, tschool)


def _enc_label(encounter, targets, tschool):
    s = f"{encounter or 'boss'}"
    if targets and int(targets) > 1:
        s += f" ×{targets}"
    if tschool:
        s += f", {tschool} melee"
    return s


# --- tools --------------------------------------------------------------------


def status():
    st = harness.status()
    lines = [f"sim built from: {(st['sim_sha'] or 'NOT BUILT')[:10]}  (pin {st['pin'][:10]}, "
             f"checkout {(st['head'] or 'missing')[:10]})",
             f"sim item db: {db().sha256[:10]}",
             f"rules profiles: {', '.join(list_profiles()) or 'none (' + missing_step() + ')'}",
             f"rules templates: {', '.join(templates())} (scryer sim rules new)",
             "specs: " + ", ".join(_spec_line(s, sd) for s, sd in harness.load_specs().items()),
             f"budgets: {', '.join(BUDGETS)}"]
    lines += [f"PROBLEM: {p}" for p in st["problems"]]
    js = jobs.list_jobs(5)
    if js:
        lines.append("recent jobs: " + "; ".join(f"{j['id']} {j['status']}" for j in js))
    lines.append(CREDIT)
    return "\n".join(lines)


def _spec_line(spec, sd):
    try:
        rules = default_rules(spec)
    except RulesError:
        rules = "none"
    sets = f", sets {specs.toggles_text(specs.toggles(sd), sd)}" if sd["toggles"] else ""
    return f"{spec} (rules {rules}, metric {default_metric(spec)}{sets})"


def rules_new(name, template, race, description=None):
    """Make a rules profile from a shipped template."""
    try:
        known = tables.load()["races"]
    except (RuntimeError, OSError):
        known = None        # no built sim: the race is checked when a sim uses the profile
    if known and race not in known:
        raise ValueError(f"unknown race {race!r}; races: {', '.join(known)}")
    path = new_profile(name, template, race, description)
    return (f"wrote <data_root>/sim/rules/{path.name} from the {template} template, race {race}. "
            "Add the exclusions you want (keys: the rules section of docs/modules/sim.md); every "
            "result names the profile and its hash.")


def rules_show(name=None):
    """A profile's keys, or the profiles and templates."""
    if not name:
        return (f"profiles: {', '.join(list_profiles()) or 'none'}\n"
                f"templates: {', '.join(templates())}")
    r = Rules(name)
    return f"{r.describe()}\n" + json.dumps(r.data, indent=2)


def _precision(target, iterations, default=DEFAULT_TARGET):
    """(target, iterations) for a run: a count alone runs fixed; otherwise Target
    ± (else default) capped at the count, else at RANKING_CAP."""
    if target is None and iterations:
        return None, int(iterations)
    t = float(default if target is None else target)
    if not t > 0:
        raise ValueError(f"target is a percent of the mean above 0, e.g. 0.1; got {target!r}")
    return t, int(iterations or RANKING_CAP)


def _metric_name(metric, spec):
    return parse_objective(metric or default_metric(spec)).metric


def sim_gear(gear="preset", spec=None, race=None, iterations=None, targets=1,
             encounter="boss", tschool=None, rules=None, target=None, metric=None, cast_order=0):
    """iterations alone: that fixed count. Otherwise Target ± (target, percent of
    the mean, 95 %) on metric (default: the spec's), capped at iterations or
    RANKING_CAP. cast_order: list the casts of one more fight up to this second."""
    if cast_order < 0:
        raise ValueError("cast_order is how many seconds of one fight to list, 0 for none")
    spec, race, talents, prof = character_setup(gear, spec, race)
    ctx = context(spec, rules, race, talents=talents)
    g, label = load_gear(ctx, gear, prof)
    enc = _enc(encounter, targets, tschool)
    t, its = _precision(target, iterations)
    m = _metric_name(metric, ctx.spec)
    enc |= {"actions": True, "castLog": cast_order > 0}
    o = analysis.sim_gear(ctx, g, iterations=its, target=t, metric=m, **enc)
    n = o.get("Iterations") or its
    if t:
        ran = (f"Target ±{t:g}% on {m.upper()}: ±{o.get('ErrorPct', 0):.3f}% at {n} iterations"
               + (f" (the cap; target not reached)" if o.get("ErrorPct", 0) > t else ""))
    else:
        ran = f"{n} iterations"
    sets = ", ".join(o["Sets"]) or "none"
    with casts.client_spells() as client:
        done = ["", casts.abilities_table(o, m, client)]
        if cast_order:
            done += ["", f"**The casts of one fight, to second {cast_order:g}** (an example: the next fight differs)",
                     casts.order_table(o["Log"], cast_order, client) if o.get("Log")
                     else f"No cast order: {casts.OLD_BUILD}."]
    return "\n".join([
        header(ctx, f"{ran} · {_enc_label(encounter, targets, tschool)}"),
        f"gear: {label}", "",
        metrics_line(o, n),
        f"active sets: {sets}",
        "(± is the standard error of each mean; a Target ± is the 95 % interval, 1.96 of them. "
        "DTPS counts melee damage taken only; TMI is health-normalised spike damage net of the "
        "preset's tank healing.)", *done])


def stat_weights(gear="preset", metrics=("tps", "dps", "dtps", "tmi"), targets=(1,), iterations=None,
                 spec=None, race=None, encounter=None, tschool=None, rules=None, target=None,
                 method="upstream"):
    """Stat weights at a gear set.

    method "upstream": the sim's own stat weights run (weights.upstream). iterations
    alone: that fixed count per stat; otherwise each targeted EP to target (90 % ±
    in EP of the unit stat, default DEFAULT_EP_CI), capped at iterations per side
    or WEIGHTS_MAX_MULT × WEIGHTS_FLOOR. The target applies to the asked metrics
    among DPS and TPS (else the spec's metric, else DPS); DTPS and TMI weights come
    from the same runs. method "two-seed": weights.measure at iterations (default
    8000) per job, two seeds.
    """
    if method not in ("upstream", "two-seed"):
        raise ValueError("method is upstream or two-seed")
    spec, race, talents, prof = character_setup(gear, spec, race)
    ctx = context(spec, rules, race, talents=talents)
    g, label = load_gear(ctx, gear, prof)
    units = ctx.sd["weights"]["unit"]
    ms = [m for m in METRICS if m.lower() in {x.lower() for x in metrics}] or list(METRICS)
    targets = [int(t) for t in (targets if isinstance(targets, (list, tuple)) else [targets])]
    enc_name = encounter or ("trash62" if any(t > 1 for t in targets) else "boss")
    stats = ctx.sd["weights"]["stats"]
    if method == "two-seed":
        its = int(iterations or 8000)
        out = [header(ctx, f"two-seed weights · {its} iterations × 2 seeds per point"),
               f"measured on: {label}"]
        for t in targets:
            r = W.measure(g, ctx.base, ctx.race, iterations=its,
                          extra=_enc(enc_name, t, tschool), label=f"t{t}_", talents=ctx.talents,
                          stats=stats)
            out += ["", f"**{_enc_label(enc_name, t, tschool)}** — base: {metrics_line(r['base'], its)}",
                    _weights_table(r, ms, units)]
        out.append("\nWeights are local to this gear (a capped stat reads ~0). DTPS weight of "
                   "Stamina is 0 by definition; TMI values Stamina. A column without a unit stat is "
                   "per point. ± is half the spread of two paired seeds."
                   + (" Weapon weights: method='upstream' only." if ctx.sd["weights"]["weapons"] else ""))
        return "\n".join(out)

    spec_metric = _metric_name(None, ctx.spec)
    tm = ([m for m in ms if m in EP_TARGET_METRICS]
          or [m for m in (spec_metric,) if m in EP_TARGET_METRICS] or ["Dps"])
    ref = W.unit_stat(tm[0], units)
    ref = STAT_INDEX["sp"] if ref is None else ref
    ref_name = W.STAT_NAMES[ref]
    fixed = bool(iterations) and target is None
    t_ep = None if fixed else float(DEFAULT_EP_CI if target is None else target)
    if t_ep is not None and not t_ep > 0:
        raise ValueError(f"target is an EP ± above 0, e.g. 0.1; got {target!r}")
    mult = WEIGHTS_MAX_MULT if fixed or not iterations else max(1, -(-int(iterations) // WEIGHTS_FLOOR))
    if fixed:
        how = f"{int(iterations)} iterations per stat (half below, half above)"
    else:
        how = (f"Target EP ±{t_ep:g} (90 %, in {ref_name}) on {', '.join(m.upper() for m in tm)}, "
               f"cap {mult * WEIGHTS_FLOOR} iterations per side")
    out = [header(ctx, f"the sim's stat weights · {how}"), f"measured on: {label}"]
    for t in targets:
        r = W.upstream(g, ctx.base, ctx.race, stats, ref, target=t_ep, target_metrics=tm,
                       iterations=int(iterations) if fixed else None, cap_mult=mult,
                       extra=_enc(enc_name, t, tschool), talents=ctx.talents,
                       base_metric=spec_metric)
        b = r["base"]
        missed = []
        if t_ep is not None:
            rw = r["w"][ref_name]
            for st in r["w"]:
                for m in tm:
                    if m in r["dropped"] or not rw[m]:
                        continue
                    if Z90 * r["noise"][st][m] / abs(rw[m]) > t_ep * 1.0001:
                        missed.append(st)
                        break
        out += ["", f"**{_enc_label(enc_name, t, tschool)}** — base ({b['Iterations']} iterations): "
                f"{metrics_line(b, b['Iterations'])}",
                f"weights {r['seconds']:g} s, base {r['base_seconds']:g} s, seed {r['seed']}",
                _weights_table(r, ms, units)]
        if r["dropped"]:
            out.append(f"Dropped from the target: {', '.join(r['dropped'])} ({ref_name}'s weight there "
                       "could not be told from 0; its column is as far as the runs went).")
        if missed:
            out.append(f"Target not reached at the cap: {', '.join(missed)}.")
        hands = ctx.sd["weights"]["weapons"]
        if hands:
            wr = W.weapons(g, ctx.base, ctx.race, hands, ref, target=t_ep, target_metrics=tm,
                           iterations=int(iterations) if fixed else None, cap_mult=mult,
                           extra=_enc(enc_name, t, tschool), talents=ctx.talents)
            out += _weapons_text(wr, r, ms, units)
    out.append("\nWeights are local to this gear: the slope at it, over each stat's step (Step: "
               "± both sides, + above only; n: paired iterations, both sides; n 0: the runs repeat the "
               "gear's, a cap). DTPS weight of Stamina is 0 by definition; TMI values Stamina. A "
               "column without a unit stat is per point. ± is the standard error of each weight (1 σ), "
               "relative to the unit stat; the target is a 90 % ± (1.645 of them).")
    return "\n".join(out)


def _weapons_text(wr, r, ms, units):
    """The worn weapons' weights under a stat table of r, in the same units."""
    if wr["missing"]:
        return ["", "Weapon weights: the built sim is older than this Scryer; run scryer sim build."]
    none = f"No weapon in {', '.join(wr['none'])}." if wr["none"] else ""
    if not wr["w"]:
        return ["", none]
    worn = "; ".join(f"{SLOTS[x['slot']]} {x['dps']:.1f} DPS, {x['speed']:g} s" for x in wr["hands"])
    how = (f"EP ±{wr['target']:g} or {wr['cap']} iterations per side" if wr["target"]
           else "the same count")
    both = {k: {**r[k], **wr[k]} for k in ("w", "noise", "samples", "steps")}
    return ["", f"Worn weapons ({worn}), run to {how} in {wr['seconds']:g} s. {none}".rstrip(),
            _weights_table(both, ms, units, only=wr["w"]),
            "A weapon's worth: DPS × 'DPS' + DPS × speed × 'damage per hit' + the speed term, plus its stats; "
            "procs are not in it. 'DPS at' the worn speed is the first two for a weapon that fast. "
            "The speed term is seconds × 'speed', or 1 / seconds × 'attacks per s'; only differences between "
            "weapons of one kind mean anything."]


def _weights_table(r, ms, units, only=None):
    """The weights table: one row per stat (or per name of only), a value ± noise
    column per metric, normalised to the metric's unit stat; Step and n columns
    when r has them."""
    cols, norm = [], {}
    for m in ms:
        vals, unit = W.normalised(r["w"], m, units)
        norm[m] = vals
        cols.append(f"{m.upper()} ({unit}=1)" if unit else f"{m.upper()} per pt (−dmg)")
    has_n = "samples" in r
    rows = []
    for stat in only or r["w"]:
        row = [stat]
        if has_n:
            step = r["steps"][stat]
            if not isinstance(step, str):
                lo, hi = step
                step = f"±{hi:g}" if lo else f"+{hi:g}"
            row += [step, str(r["samples"][stat])]
        for m in ms:
            v = norm[m][stat]
            unit_stat = W.unit_stat(m, units)
            un = W.STAT_NAMES.get(unit_stat) if unit_stat is not None else None
            scale = abs(r["w"][un][m]) if un in r["w"] else 1
            nz = r["noise"][stat][m]
            nz = nz / scale if nz is not None and scale else nz
            row.append(f"{v:.3f}" + (f" ±{nz:.3f}" if nz else ""))
        rows.append(row)
    return table(["Stat"] + (["Step", "n"] if has_n else []) + cols, rows)


def compare_items(gear, slot, items=None, top_n=None, metric=None, iterations=None, sets=None,
                  spec=None, race=None, encounter=None, targets=1, tschool=None, rules=None,
                  owned=False, target=None):
    """iterations alone: rank at that fixed count; otherwise to a Target ±
    (target, default analysis.ranking_target)."""
    spec, race, talents, prof = character_setup(gear, spec, race)
    ctx = context(spec, rules, race, talents=talents)
    g, label = load_gear(ctx, gear, prof)
    s = parse_slot(slot)
    obj = parse_objective(metric or default_metric(ctx.spec))
    tog = ctx.toggles(sets)
    enc = _enc(encounter, targets, tschool)
    alts, missing = [], []
    if owned:
        if prof is None:
            raise ValueError("owned=True compares the character's stored bag and bank items: pass "
                             "gear='character:<name>'")
        alts, missing = C.owned(prof, s, ctx.spec)
        if not alts and not items:
            stored = prof.get("bags") or prof.get("bank")
            raise ValueError(
                f"no stored bag or bank item of {prof['name']} fits {SLOTS[s]} for {ctx.spec}"
                + (f" (stored: {C.owned_source(prof)})" if stored else
                   ": no bags or bank are stored. In game (ScryerSnapshot addon): /snapshot, at "
                   "an open bank for the bank, then /reload"))
    keep = None
    for q in items or []:
        alt = _alternative(q, s)
        if alt not in alts:
            alts.append(alt)
    if not items and not owned:
        keep = int(top_n or 5)
        alts = analysis.top_candidates(ctx, g, s, keep, obj, tog, **enc)
    elif s == 14:
        # A character's own one-handers go beside its own off-hand items.
        offs = C.owned(prof, 15, ctx.spec)[0] if owned else None
        alts = analysis.with_off_hands(ctx, g, alts, obj, tog, offs, **enc)
    t, its = _precision(target, iterations, analysis.ranking_target(obj.metric))
    r = analysis.compare(ctx, g, s, alts, obj, target=t, iterations=None if t else its, keep=keep,
                         **enc)
    mu = obj.metric.upper()
    rows = [[x["name"], f"{x['id']} + {x['off_id']}" if x["off_id"] else x["id"], delta_pm(x['delta'], x['noise']), x["verdict"],
             x["tie_group"], x["iterations"],
             *(signed(x["deltas"][m]) for m in METRICS if m != obj.metric), x["source"]]
            for x in r["rows"]]
    other = [m.upper() for m in METRICS if m != obj.metric]
    b = r["base"]
    out = [header(ctx, f"ranked against the current item, paired, seed {r['ranking']['seed']}"),
           f"gear: {label} · slot {r['slot']} · current: {r['current']} "
           f"({mu} {b[obj.metric]:.1f})", "",
           table(["Alternative", "ID", f"Δ{mu}", "vs current", "Tie group", "Iterations"]
                 + [f"Δ{m}" for m in other] + ["Source"], rows)]
    if r["skipped"]:
        out.append("\nNot simmed: " + "; ".join(f"{x['name']} ({x['why']})" for x in r["skipped"]))
    if len(r["rows"]) < r["simmed"]:
        out.append(f"\nThe best {len(r['rows'])} of {r['simmed']} candidates simmed.")
    if any(x["off_id"] for x in r["rows"]) and g.items[14] and not g.items[15]:
        out.append("\nA one-hander is simmed as a pair with an off hand, against the worn two-hander: the "
                   "one named with it, else the best " + ("the character owns" if owned else "the rules allow")
                   + " by a short sim.")
    if owned:
        out.append(f"\nOwned: {len(alts)} stored bag and bank items fit {SLOTS[s]} for {ctx.spec} "
                   f"(stored: {C.owned_source(prof)})."
                   + (f" Not in the sim's database: item ids {', '.join(map(str, missing))}."
                      if missing else ""))
    out.append("\n" + ranking_note(r["ranking"], mu, obj.lower_better))
    return "\n".join(out)


def _alternative(text, slot):
    """An item name or id as (id, suffix); 'main hand + off hand' as the two."""
    parts = [p.strip() for p in str(text).split(" + ")]
    keys = [(db().resolve(p), 0) for p in parts]
    if len(keys) == 1:
        return keys[0]
    if len(keys) > 2 or slot != 14:
        raise ValueError(f"{text!r}: 'one-hander + off-hand item' names a pair for the slot main_hand")
    return tuple(keys)


def ranking_note(ri, mu, lower_better):
    """How a bulk ranking ran and how to read its rows."""
    to_base = ri.get("to_baseline", True)
    if ri["target"]:
        reached = ri["observed"] or 0
        who = "the current gear" if to_base else "the current gear and every row"
        run = (f"Target ±{ri['target']:g}% (95 %) on {mu}: {who} ran to ±{reached:.3f}% "
               f"(current gear: {ri['base_iterations']} iterations)"
               + (", the cap; the target was not reached" if reached > ri["target"] else ""))
        margin = ri["target"]
    else:
        run = f"{ri['count']} iterations for the current gear"
        margin = DEFAULT_TARGET
    settle = (f"{SETTLE_Z:g} paired standard errors (ahead/behind) or {SETTLE_Z:g} of them fit in "
              f"the tie margin, {margin:g}% of the lower mean (tie)")
    if to_base:
        how = (f"each row runs at the current gear's seeds until its Δ passes {settle}; "
               f"'unsettled' rows stopped at the cap of {ri['cap']} iterations")
    else:
        how = (f"every row runs with the current gear at its seeds, with no early stop per row, "
               f"until adjacent rows are apart by {settle} and each meets the target, or to the "
               f"cap of {ri['cap']} iterations; the verdict against the current item reads the "
               f"same rule at the full count")
    shared = (f"{ri['shared']} row(s) with the same values as another through 1,000 iterations "
              "share its run from there. " if ri.get("shared") else "")
    return (f"{run}. Ranked by the sim's own Batch rule (wowsims sim/core/bulk): {how}. Δ is "
            f"alternative minus current over the row's own iterations; ± is its paired standard "
            f"error (1 σ). Rows sharing a tie group are not told apart from the group's first "
            f"row. {'Lower' if lower_better else 'Higher'} {mu} is better. "
            f"{shared}{ri['seconds']:.0f} s.")


# Upgrade searches with more placements than this run as a background job.
UPGRADES_INLINE_MAX = 150


def upgrades(gear="preset", metric=None, slots=None, source=None, top_n=15, sets=None, spec=None,
             race=None, rules=None, encounter=None, targets=1, tschool=None, target=None,
             iterations=None, background=None):
    """The next upgrades for a gear set: every item the rules allow and the set
    does not wear, placed alone in each slot it fits (analysis.upgrades), the
    top_n ranked together against the set. Runs inline up to
    UPGRADES_INLINE_MAX placements, else as a background job (background=True
    or False forces either). Returns the text, or the job's start message."""
    args = {"gear": gear, "metric": metric, "slots": slots, "source": source, "top_n": int(top_n),
            "sets": sets, "spec": spec, "race": race, "rules": rules, "encounter": encounter,
            "targets": targets, "tschool": tschool, "target": target, "iterations": iterations}
    spec, race, talents, prof = character_setup(gear, spec, race)
    ctx = context(spec, rules, race, talents=talents)
    g, _ = load_gear(ctx, gear, prof)
    slot_idx = _upgrade_slots(slots)
    obj = parse_objective(metric or default_metric(ctx.spec))
    if background is None:
        found, _ = analysis.upgrade_candidates(ctx, g, ctx.toggles(sets), slot_idx, source,
                                               ep_vec=None)
        background = len(found) > UPGRADES_INLINE_MAX
    if not background:
        return run_upgrades(args)["text"]
    jid = jobs.start("upgrades", {**args, "spec": ctx.spec, "race": race, "rules": ctx.rules.name,
                                  "objective": obj.name})
    return (f"started upgrades job {jid}: {ctx.spec}, {obj.metric.upper()}, rules {ctx.rules.name}"
            + (f", slots {', '.join(slots)}" if slots else "") + (f", source {source!r}" if source else "")
            + ". Every allowed item in the pool takes about 3 minutes on 12 threads. Poll "
            "sim_job_status, then read it with sim_job_result.")


def _upgrade_slots(slots):
    if not slots:
        return None
    idx = set()
    for x in slots:
        s = parse_slot(x)
        idx.add(s)
    return idx


def run_upgrades(args, log=None, progress=None):
    """An upgrade search in this process: {"text", "rows", ...}. The job runner
    calls this for an upgrades job."""
    log = log or (lambda m: None)
    gear = args["gear"]
    spec, race, talents, prof = character_setup(gear, args.get("spec"), args.get("race"))
    ctx = context(spec, args.get("rules"), race, talents=talents)
    g, label = load_gear(ctx, gear, prof)
    obj = parse_objective(args.get("metric") or default_metric(ctx.spec))
    tog = ctx.toggles(args.get("sets"))
    enc = _enc(args.get("encounter"), args.get("targets") or 1, args.get("tschool"))
    t, its = _precision(args.get("target"), args.get("iterations"),
                        analysis.ranking_target(obj.metric))
    if progress:
        progress("ranking")
    r = analysis.upgrades(ctx, g, obj, tog, slots=_upgrade_slots(args.get("slots")),
                          source=args.get("source"), top_n=int(args.get("top_n") or 15), target=t,
                          iterations=None if t else its, log=log, **enc)
    r["text"] = _upgrades_text(ctx, r, obj, label, args, tog)
    return r


def _upgrades_text(ctx, r, obj, label, args, tog):
    mu = obj.metric.upper()
    scope = ", ".join(x for x in (
        f"slots {', '.join(args['slots'])}" if args.get("slots") else "",
        f"source contains {args['source']!r}" if args.get("source") else "") if x) or "every slot"
    out = [header(ctx, f"single-change upgrades on {mu}"
                       + (f", ranked by {obj.name}'s metric" if ":" in obj.name else "")),
           f"gear: {label}",
           f"searched: {r['items']} items the rules allow and the set does not wear "
           f"({specs.toggles_text(tog, ctx.sd)}), {r['placements']} placements, {scope}"]
    if not r["rows"]:
        out.append("\nNothing to rank: no allowed item fits" + (" those slots" if args.get("slots")
                                                                else "") + ".")
        return "\n".join(out)
    other = [m for m in METRICS if m != obj.metric]
    rows = [[i + 1, x["name"], x["id"], x["slot"], x["replaces"], delta_pm(x["delta"], x["noise"]),
             x["verdict"], x["tie_group"], *(signed(x["deltas"][m]) for m in other), x["source"]]
            for i, x in enumerate(r["rows"])]
    out += ["", f"current {mu} {r['base'][obj.metric]:.1f}", "",
            table(["#", "Item", "ID", "Slot", "Replaces", f"Δ{mu}", "vs current", "Tie group"]
                  + [f"Δ{m.upper()}" for m in other] + ["Source"], rows)]
    ahead = sum(1 for x in r["rows"] if x["verdict"] == "ahead")
    if ahead == 0:
        out.append(f"\nNo shown row is ahead of the current gear on {mu}: nothing in the search "
                   "beats it by more than its ±.")
    if r["dropped"]:
        out.append(f"\nThe other {r['dropped']} placements left the ranking once they could not "
                   f"reach these rows (upstream's cull, at h(C) paired standard errors).")
    if r["skipped"]:
        out.append("Not simmed: " + "; ".join(f"{x['name']} in {x['slot']} ({x['why']})"
                                             for x in r["skipped"]))
    out.append("\n" + ranking_note(r["ranking"], mu, obj.lower_better))
    out.append("Rows are one item each on the current gear; two rows in different slots add up "
               "only roughly. Confirm a pick with sim_compare, or a full set with sim_optimize.")
    return "\n".join(out)


def start_optimize(objective, sets=None, rules_profile=None, budget="quick", seed_from=None,
                   spec=None, race=None):
    return start_optimize_job(objective, sets, rules_profile, budget, seed_from, spec, race)[1]


def start_optimize_job(objective, sets=None, rules_profile=None, budget="quick", seed_from=None,
                       spec=None, race=None):
    """(job id, message). sets: the spec's set toggles ({"t05": "on"}), unset ones
    at the spec's default. seed_from 'character:<name>' starts from that
    character's gear and sims its race and talents."""
    obj = parse_objective(objective)
    if budget not in BUDGETS:
        raise ValueError(f"budget must be one of {', '.join(BUDGETS)}")
    spec, race, talents, _ = character_setup(seed_from, spec, race)
    spec = spec or DEFAULT_SPEC
    harness.preset_path(spec)
    sd = _spec_def(spec)
    tog = specs.toggles(sd, sets)
    rname = rules_profile or default_rules(spec)
    r = Rules(rname)
    harness.require_built()
    tables.check_race(spec, race or r.race)
    _remember_rules(spec, rname)
    jid = jobs.start("optimize", {"objective": obj.name, "toggles": tog, "rules": rname,
                                  "budget": budget, "seed_from": seed_from, "spec": spec,
                                  "race": race, "talents": talents})
    return jid, (f"started optimize job {jid}: {spec}, objective {obj.name}, "
            f"{specs.toggles_text(tog, sd)}, rules {rname}, budget {budget}"
            + (f", seeded from {seed_from}" if seed_from else "")
            + ". Poll sim_job_status; the quick budget takes a few minutes.")


def run_optimize(args, log=print, progress=None):
    """Run an optimize job in this process (the job runner calls this)."""
    ctx = context(args.get("spec"), args["rules"], args.get("race"), log=log,
                  talents=args.get("talents"))
    obj = parse_objective(args["objective"])
    tog = ctx.toggles(specs.toggles_of(args))
    start, label, ref = None, "seed_from", args.get("seed_from")
    if ref:
        start, _ = load_gear(ctx, ref)
    elif any(tog.values()):
        # The same question with every toggle off: its best set is a seed to climb from.
        off = {n: False for n in tog}
        ref, start = results.find_counterpart(ctx.spec, ctx.rules.name, obj.name, off)
        label = f"best_{specs.toggles_suffix(off)}"
        if ref:
            log(f"seed: the {specs.toggles_text(off, ctx.sd)} {obj.name} set {ref}")
    opt = Optimizer(ctx, obj, tog, args.get("budget", "quick"), log=log, progress=progress)
    res = opt.run(start, label)
    res["seed_from"] = ref
    return res


def job_status(job_id=None):
    if not job_id:
        js = jobs.list_jobs(10)
        if not js:
            return "no jobs"
        return table(["Job", "Status", "Phase", "Elapsed s"],
                     [[j["id"], j["status"], j.get("phase") or "", j["elapsed_s"]] for j in js])
    st = jobs.status(job_id)
    a = st["args"]
    what = (f"upgrades {a.get('objective')}" if a.get("kind") == "upgrades" else
            f"{a.get('objective')} {_toggles_text(a)} rules {a.get('rules')} budget {a.get('budget')}")
    lines = [f"job {job_id}: {st.get('status')} · phase {st.get('phase', '-')} · "
             f"{st['elapsed_s']:.0f}s · {a.get('spec') or DEFAULT_SPEC} {what}"]
    if st.get("error"):
        lines.append(f"error: {st['error']}")
    lines += ["log:"] + [f"  {ln}" for ln in st["log_tail"]]
    return "\n".join(lines)


def _result_text(r, faction):
    g = Gear.from_json(r)
    e = r["eval"]
    o = dict(e, Final=r.get("final"))
    out = [f"objective {r['objective']} · {_toggles_text(r)} · rules {r['rules']} "
           f"({r['rules_sha256'][:8]}) · budget {r['budget']} · {race_label(r['race'], r.get('spec'))} · "
           + (f"talents {r['talents']} · " if r.get("talents") else "")
           + f"sim {str(r.get('sim_sha'))[:8]}",
           f"final ({_final_run(r)}): {metrics_line(o, r.get('final_iters'))}",
           f"active sets: {', '.join(r.get('sets') or []) or 'none'}", "",
           gear_table(g, faction)]
    if r.get("seed_ranking"):
        mu = str(r.get("metric") or "").upper()
        ri = r["ranking"]
        out += ["", f"Climbed seed sets ranked against the starting gear (Target ±{ri['target']:g}% "
                    f"on {mu}, seed {ri['seed']}; the first row was kept"
                    + (", by the dtps_min_hp score" if ":" in str(r["objective"]) else "") + "):",
                table(["Seeds", mu, "Δ vs start", "Tie group", "Iterations"]
                      + (["Score"] if ":" in str(r["objective"]) else []),
                      [["/".join(x["seeds"]), f"{x['mean']:.1f}", delta_pm(x['diff'], x['se']),
                        x["tie_group"], x["iterations"]]
                       + ([f"{x['score']:.1f}"] if ":" in str(r["objective"]) else [])
                       for x in r["seed_ranking"]]),
                f"Starting gear: {ri['base_iterations']} iterations, ±{(ri['observed'] or 0):.3f}% "
                f"reached (cap {ri['cap']}); ± is the paired standard error (1 σ); rows sharing a "
                "tie group are not told apart from the group's first row."]
    elif r.get("seeds"):
        out.append("\nseed scores: " + ", ".join(f"{k} {v:.1f}" for k, v in r["seeds"].items())
                   + f" (best: {r.get('best_seed')}; climb scores are at climb iterations)")
    if r.get("excluded"):
        out += ["", "Excluded by the rules but ahead by EP (not simmed):",
                table(["Slot", "Item", "ID", "Reason", "EP gain"],
                      [[x["slot"], x["name"], x["id"], x["reason"], x["ep_gain"]] for x in r["excluded"]])]
    return "\n".join(out)


def _final_run(r):
    """How a result's final sim ran: its Target ± and the ± reached, or its count."""
    n = r.get("final_iters")
    if r.get("final_target"):
        e = r.get("final_error_pct") or 0
        return (f"Target ±{r['final_target']:g}%: ±{e:.3f}% at {n} iterations"
                + (" (the cap)" if e > r["final_target"] else ""))
    return f"{n} iterations"


def _toggles_text(r):
    sd = harness.load_specs().get(r.get("spec") or DEFAULT_SPEC)
    return specs.toggles_text(specs.toggles_of(r), sd)


def job_result(job_id):
    r = jobs.result(job_id)
    if r.get("kind") == "upgrades":
        return f"job {job_id} ({r['elapsed_s']:.0f}s)\n" + r["text"]
    faction = _faction(r["rules"])
    return f"job {job_id} ({r['elapsed_s']:.0f}s)\n" + _result_text(r, faction)


def export_gear_siml(result_id, spec=None):
    """.gear.siml for a job result, a sim result set or 'character:<name>', with a
    provenance header."""
    if C.is_ref(result_id):
        spec, race, talents, p = character_setup(result_id, spec)
        ctx = context(spec, None, race, talents=talents)
        g, notes = C.gear(p)
        text = g.siml(ctx.base, header=f"{p['name']} equipped gear, saved "
                                       f"{C.gear_saved(p)}")
        return text + "".join(f"// not included: {n}\n" for n in notes)
    if "/" in result_id:
        g, sm, meta, r = results.resolve_set(result_id)
        path = results.root() / result_id.split("/")[0] / sm.get("gear_file", "")
        if sm.get("gear_file") and path.exists():
            text = path.read_text(encoding="utf-8")
        else:
            ctx = context(meta.get("spec"), sm.get("rules"))
            text = g.siml(ctx.base, header=f"{result_id}")
        stale = results.staleness(meta, sm)
        return text + (f"\n// STALE: {'; '.join(stale)}\n" if stale else "")
    r = jobs.result(result_id)
    ctx = context(r.get("spec"), r["rules"], r.get("race"))
    e = r["eval"]
    hp = (r.get("final") or [0] * (STAT_HP + 1))[STAT_HP]
    head = (f"{result_id} | {r['objective']} {_toggles_text(r)} | rules {r['rules']} "
            f"({r['rules_sha256'][:8]}) | {r['date'][:10]} | sim {str(r['sim_sha'])[:8]} | "
            f"TPS {e['Tps']:.0f}, DPS {e['Dps']:.0f}, DTPS {e['Dtps']:.1f}, TMI {e['Tmi']:.1f}, HP {hp:.0f}")
    return Gear.from_json(r).siml(ctx.base, header=head)


def results_list(contains=""):
    rows = results.list_results(contains)
    if not rows:
        return "no saved sim results" + (f" matching {contains!r}" if contains else "")
    return (table(["Result", "Date", "Spec", "Rules", "Sim", "Sets", "Stale"],
                  [[r["id"], r["date"], r["spec"], r["rules"], r["sim_sha"], ", ".join(r["sets"]),
                    "; ".join(r["stale"]) or "no"] for r in rows])
            + "\n\nSim results are saved data, not ground truth. Re-sim a stale one before quoting it.")


def results_get(result_id, set_name=None):
    fid = result_id.split("/")[0]
    if "/" in result_id and not set_name:
        set_name = result_id.split("/", 1)[1]
    meta, res = results.load(fid)
    out = [f"sim result {fid}: {meta['topic']} · {meta['date']} (saved data, not ground truth)",
           f"sim {meta['sim_sha'][:8]} · rules {meta['rules_profile']} · "
           f"race {race_label(meta.get('race'), meta.get('spec'))} · "
           f"encounter {meta.get('encounter')} · budget {meta.get('budget')}"]
    if meta.get("note"):
        out.append(meta["note"])
    if set_name:
        g, sm, _, r = results.resolve_set(f"{fid}/{set_name}")
        stale = results.staleness(meta, sm)
        out.append(f"STALE ({'; '.join(stale)}): re-sim before quoting." if stale else "current: matches this sim, db and rules")
        out += ["", f"set {set_name}:", _result_text(
            {**r, "rules": sm.get("rules") or meta["rules_profile"],
             "rules_sha256": sm.get("rules_sha256") or meta["rules_sha256"],
             "budget": r.get("budget", meta.get("budget")), "race": r.get("race", meta.get("race")),
             "spec": r.get("spec", meta.get("spec")),
             "sim_sha": meta["sim_sha"], "seeds": None, "seed_ranking": None, "excluded": None},
            _faction(meta["rules_profile"]))]
        return "\n".join(out)
    rows = []
    for n, sm in meta["sets"].items():
        m = sm["metrics"]
        stale = results.staleness(meta, sm)
        rows.append([n, sm["objective"], specs.toggles_text(specs.toggles_of(sm)),
                     f"{m['Tps']:.0f}", f"{m['Dps']:.0f}",
                     f"{m['Dtps']:.1f}", f"{m['Tmi']:.1f}", f"{sm['hp']:.0f}" if sm.get("hp") else "",
                     "; ".join(stale) or "no"])
    out += ["", table(["Set", "Objective", "Sets", "TPS", "DPS", "DTPS", "TMI", "HP", "Stale"], rows),
            f"\nGet one set's gear with sim_results_get('{fid}/<set>'); export it with sim_export."]
    return "\n".join(out)


def results_save(job_id, topic, set_name=None):
    r = jobs.result(job_id)
    ctx = context(r.get("spec"), r["rules"], r.get("race"))
    fid = results.save_job_result(r, topic, ctx.base, set_name)
    return f"saved {job_id} as sim result {fid} (<data_root>/sim/results/{fid}/)"


def _faction(rules_name):
    """The profile's faction, horde when the profile no longer exists."""
    try:
        return Rules(rules_name).faction
    except RulesError:
        return "horde"


def close_calls(gear, metric=None, sets=None, n=4, iterations=None, spec=None, race=None,
                rules=None, target=None):
    spec, race, talents, prof = character_setup(gear, spec, race)
    ctx = context(spec, rules, race, talents=talents)
    g, label = load_gear(ctx, gear, prof)
    obj = parse_objective(metric or default_metric(ctx.spec))
    t, its = _precision(target, iterations, analysis.ranking_target(obj.metric))
    res = analysis.close_calls(ctx, g, obj, ctx.toggles(sets), n=n, target=t,
                               iterations=None if t else its)
    rows = []
    for r in res:
        alts = " ; ".join(f"{x['name']} {delta_pm(x['delta'], x['noise'])} ({x['verdict']})"
                          for x in r["rows"][:n])
        rows.append([r["slot"], r["current"], alts])
    out = [header(ctx, "each slot ranked against the current item, paired"), f"gear: {label}", "",
           table(["Slot", "Current", f"Best alternatives (Δ{obj.metric.upper()})"], rows)]
    if res:
        ri = dict(res[0]["ranking"])
        ri["base_iterations"] = " / ".join(str(r["ranking"]["base_iterations"]) for r in res)
        ri["observed"] = max(r["ranking"]["observed"] or 0 for r in res)
        ri["seconds"] = sum(r["ranking"]["seconds"] for r in res)
        out.append("\nPer slot, in table order: " + ranking_note(ri, obj.metric.upper(),
                                                                obj.lower_better))
    return "\n".join(out)
