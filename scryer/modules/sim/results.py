"""Saved sim results: data_root/sim/results/<YYYY-MM-DD>_<topic>/.

A sim result is previous data, never ground truth. Each one records what it
was simmed on, and reads as STALE when any of it no longer matches:
  - sim_sha          the wowsims/forever commit (bin/build_info.json)
  - db_json_sha256   the sim's item database
  - rules_sha256     the rules profile's canonical-JSON hash, per set

Layout:
  meta.json     ids, hashes, budget, race, encounter, status "sim result", and
                one summary entry per set (objective, toggles, metrics, rules);
                sets saved before set toggles hold a bare t05 bool instead
  result.json   full per-set results: gear, enchants, eval, final stats
  summary.md    slot tables and metrics, for reading
  gear/<set>.gear.siml
  extra/        anything else the run produced

A set is referenced as "<result id>/<set name>", e.g. 2026-12-05_prot_tps/tps_t05.
"""

import itertools
import json
import re
import shutil
from datetime import date

from . import harness, specs
from .consts import SLOT_LABELS, SLOTS, STAT_ARMOR, STAT_DEF, STAT_HP
from .gear import Gear
from .optimize import Limits
from .paths import current
from .rules import Rules, RulesError
from .simdb import db

class ResultError(ValueError):
    pass


def root():
    return current().results


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1) + "\n", encoding="utf-8")


def ids():
    if not root().is_dir():
        return []
    return sorted((p.name for p in root().iterdir() if (p / "meta.json").exists()), reverse=True)


def load(fid):
    d = root() / fid
    if not (d / "meta.json").exists():
        raise ResultError(f"no sim result {fid!r}; known: {', '.join(ids()) or 'none'}")
    return _read(d / "meta.json"), _read(d / "result.json")


def _rules_hash(name):
    try:
        return Rules(name).sha256
    except RulesError:
        return None


def staleness(meta, set_meta=None):
    """Reasons this result (or one of its sets) no longer matches the current sim."""
    st = harness.status()
    out = []
    if st["sim_sha"] and meta.get("sim_sha") and not st["sim_sha"].startswith(meta["sim_sha"][:8]):
        out.append(f"sim {meta['sim_sha'][:8]} -> now {st['sim_sha'][:8]}")
    if meta.get("db_json_sha256") and meta["db_json_sha256"] != db().sha256:
        out.append("sim item database changed")
    rname = (set_meta or {}).get("rules") or meta.get("rules_profile")
    rsha = (set_meta or {}).get("rules_sha256") or meta.get("rules_sha256")
    cur = _rules_hash(rname) if rname else None
    if rname and cur is None:
        out.append(f"rules profile {rname!r} no longer exists")
    elif rsha and cur != rsha:
        out.append(f"rules profile {rname!r} changed")
    return out


def list_results(contains=""):
    rows = []
    for fid in ids():
        if contains and contains.lower() not in fid.lower():
            continue
        meta, _ = load(fid)
        sets = meta.get("sets", {})
        stale_sets = {n: staleness(meta, s) for n, s in sets.items()}
        rows.append({"id": fid, "date": meta.get("date"), "topic": meta.get("topic"),
                     "spec": meta.get("spec"), "rules": meta.get("rules_profile"),
                     "sim_sha": (meta.get("sim_sha") or "")[:8], "sets": list(sets),
                     "stale": sorted({r for v in stale_sets.values() for r in v})})
    return rows


def resolve_set(ref):
    """'<result id>/<set>' -> (Gear, set_meta, meta, set_result)."""
    if "/" not in ref:
        raise ResultError(f"a set reference is <result id>/<set name>; got {ref!r}")
    fid, name = ref.split("/", 1)
    meta, res = load(fid)
    if name not in res.get("sets", {}):
        raise ResultError(f"{fid} has no set {name!r}; sets: {', '.join(res.get('sets', {}))}")
    r = res["sets"][name]
    return Gear.from_json(r), meta["sets"].get(name, {}), meta, r


def find_counterpart(spec, rules_name, objective, toggles):
    """Newest non-stale set with this spec, rules, objective and set toggles."""
    for fid in ids():
        meta, res = load(fid)
        if meta.get("spec") != spec:
            continue
        for name, sm in meta.get("sets", {}).items():
            if (sm.get("objective") == objective and specs.toggles_of(sm) == toggles
                    and (sm.get("rules") or meta.get("rules_profile")) == rules_name
                    and not staleness(meta, sm)):
                return f"{fid}/{name}", Gear.from_json(res["sets"][name])
    return None, None


# --- writing ------------------------------------------------------------------


def _set_meta(r):
    e = r.get("eval", {})
    f = r.get("final") or []
    return {"objective": r.get("objective"), "toggles": specs.toggles_of(r), "rules": r.get("rules"),
            "rules_sha256": r.get("rules_sha256"), "budget": r.get("budget"),
            "metrics": {k: round(e[k], 2) for k in ("Dps", "Tps", "Dtps", "Tmi", "Cod") if k in e},
            "hp": f[STAT_HP] if len(f) > STAT_HP else None,
            "gear_file": f"gear/{r['_set']}.gear.siml"}


def summary_md(meta, res):
    sets = res["sets"]
    names = list(sets)
    faction = Rules(meta["rules_profile"]).faction if _rules_hash(meta["rules_profile"]) else "horde"
    lines = [f"# {meta['topic']}", "",
             f"Saved sim results (**previous data, not ground truth**) from {meta['date']}. "
             f"Sim `{meta['sim_sha'][:8]}`, rules `{meta['rules_profile']}`, race {meta.get('race')}, "
             f"encounter {meta.get('encounter')}, budget {meta.get('budget')}.", ""]
    if meta.get("note"):
        lines += [meta["note"], ""]
    for n in names:
        r = sets[n]
        e, f = r["eval"], r.get("final") or []
        lines.append(f"- **{n}**: TPS {e['Tps']:.0f} · DPS {e['Dps']:.0f} · DTPS {e['Dtps']:.1f} · "
                     f"TMI {e['Tmi']:.1f} · HP {f[STAT_HP]:.0f} · armor {f[STAT_ARMOR]:.0f} · "
                     f"def +{f[STAT_DEF]:.0f}" if len(f) > STAT_HP else f"- **{n}**")
    lines += ["", "| Slot | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    gears = [Gear.from_json(sets[n]) for n in names]
    for s in range(len(SLOTS)):
        cells = []
        for i, g in enumerate(gears):
            if not g.items[s]:
                cells.append("—")
                continue
            if i and g.items[s] == gears[0].items[s] and g.ench.get(s) == gears[0].ench.get(s):
                cells.append("same")
                continue
            en = db().enchant_name(g.ench.get(s), s, g.items[s][0])
            cells.append(f"**{g.item_label(s)}**" + (f" + {en}" if en else "")
                         + f" · {db().sources(g.items[s][0], faction)}")
        lines.append(f"| {SLOT_LABELS[s]} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def new_id(topic, day=None):
    slug = re.sub(r"[^a-z0-9]+", "_", topic.lower()).strip("_")[:40] or "result"
    base = f"{(day or date.today().isoformat())}_{slug}"
    fid, n = base, 2
    while (root() / fid).exists():
        fid, n = f"{base}_{n}", n + 1
    return fid


def write(fid, topic, sets, base, common, note=None, siml_texts=None, extra_files=None):
    """sets: {name: result dict}. common: sim_sha, db hash, rules, race, ..."""
    d = root() / fid
    if d.exists():
        raise ResultError(f"sim result {fid} already exists")
    res = {"sets": {}}
    meta = {"id": fid, "topic": topic, "date": fid[:10], "status": "sim result", **common,
            "note": note, "sets": {}}
    try:
        # The profile as simmed, so a later rules change can be checked against it.
        meta["rules_snapshot"] = Rules(common["rules_profile"]).data
    except (RulesError, KeyError):
        pass
    for name, r in sets.items():
        r = dict(r, _set=name)
        meta["sets"][name] = _set_meta(r)
        r.pop("_set")
        res["sets"][name] = r
        text = (siml_texts or {}).get(name)
        if text is None:
            e = r["eval"]
            text = Gear.from_json(r).siml(base, header=(
                f"{fid}/{name} | rules {r.get('rules')} | sim {str(common.get('sim_sha'))[:8]} | "
                f"{fid[:10]} | TPS {e['Tps']:.0f}, DPS {e['Dps']:.0f}, DTPS {e['Dtps']:.1f}, TMI {e['Tmi']:.1f}"))
        (d / "gear").mkdir(parents=True, exist_ok=True)
        (d / "gear" / f"{name}.gear.siml").write_text(text, encoding="utf-8")
    _write(d / "meta.json", meta)
    _write(d / "result.json", res)
    for dst, src in (extra_files or {}).items():
        (d / "extra").mkdir(exist_ok=True)
        shutil.copyfile(src, d / "extra" / dst)
    (d / "summary.md").write_text(summary_md(meta, res), encoding="utf-8")
    return fid


def save_job_result(result, topic, base, set_name=None):
    """Save one optimize job's result as a new sim result."""
    suffix = specs.toggles_suffix(specs.toggles_of(result))
    name = set_name or "_".join(x for x in (result["objective"].replace(":", "_"), suffix) if x)
    common = {k: result.get(k) for k in ("spec", "sim_sha", "db_json_sha256", "budget", "race", "encounter")}
    common.update(rules_profile=result["rules"], rules_sha256=result["rules_sha256"])
    return write(new_id(topic), topic, {name: result}, base, common)


# --- rules rebase ---------------------------------------------------------------


def rebase_rules(fid, ctx, old_data=None):
    """Re-stamp a sim result with its rules profile's current hash, when that is sound.

    Sound means: the current profile only removes items compared with the one
    the result was simmed under (every pool item it allows, the old one
    allowed too, under every combination of the spec's set toggles), and no
    saved set holds a removed item.
    A set that was best over the old allowed items and is still allowed is
    then still best over the new ones. Anything else raises: re-sim instead.

    old_data is the old profile; by default the result's rules_snapshot.
    """
    meta, res = load(fid)
    rname = meta["rules_profile"]
    old_data = old_data or meta.get("rules_snapshot")
    if old_data is None:
        raise ResultError(f"{fid} has no rules_snapshot; pass the profile it was simmed under")
    old = Rules(rname, old_data)
    new = ctx.rules
    if new.name != rname:
        raise ResultError(f"{fid} uses rules {rname!r}, the context has {new.name!r}")
    stamped = {sm.get("rules_sha256") or meta["rules_sha256"] for sm in meta["sets"].values()}
    if stamped != {old.sha256}:
        raise ResultError(f"the old profile hashes to {old.sha256[:8]}, but {fid} is stamped "
                           f"{', '.join(s[:8] for s in stamped)}")
    if new.sha256 == old.sha256:
        return f"{fid}: rules unchanged, nothing to do"
    sd = ctx.sd
    offs = [specs.off_sets(sd, dict(zip(sd["toggles"], v)))
            for v in itertools.product((True, False), repeat=len(sd["toggles"]))]
    widened = [c["name"] for c in ctx.pool for off in offs
               if new.allowed(c, off) and not old.allowed(c, off)]
    if widened:
        raise ResultError(f"the new {rname} allows items the old one did not "
                           f"(e.g. {', '.join(sorted(set(widened))[:5])}); re-sim instead")
    old_lim, new_lim = Limits(old), Limits(new)
    raised = sorted({db().limcat(c["id"]) for c in ctx.pool if db().limcat(c["id"]) is not None
                     and new_lim.quantity(c["id"]) > old_lim.quantity(c["id"])})
    if raised:
        raise ResultError(f"the new {rname} allows more items of limit categories "
                          f"{', '.join(map(str, raised))}; re-sim instead")
    for name, r in res["sets"].items():
        g = Gear.from_json(r)
        for s, k in enumerate(g.items):
            if k and not new.allowed(ctx.cand(k), specs.off_sets(sd, ctx.toggles(specs.toggles_of(r)))):
                raise ResultError(f"{name}: {db().name(k[0])} ({SLOTS[s]}) is excluded by the "
                                   f"new {rname}; re-sim instead")
        why = new_lim.over([k[0] for k in g.items if k])
        if why:
            raise ResultError(f"{name} wears {why} under the new {rname}; re-sim instead")
    removed = sorted({c["name"] for c in ctx.pool for off in offs
                      if old.allowed(c, off) and not new.allowed(c, off)})
    for name in meta["sets"]:
        meta["sets"][name]["rules_sha256"] = new.sha256
        res["sets"][name]["rules_sha256"] = new.sha256
    meta["rules_sha256"] = new.sha256
    meta["rules_snapshot"] = new.data
    line = (f"Rules {rname} rebased on {date.today().isoformat()} from {old.sha256[:8]} to "
            f"{new.sha256[:8]}: the new profile only removes items "
            f"({', '.join(removed[:6])}{'…' if len(removed) > 6 else ''}), and no set holds one.")
    meta["note"] = f"{meta.get('note') or ''} {line}".strip()
    _write(root() / fid / "meta.json", meta)
    _write(root() / fid / "result.json", res)
    (root() / fid / "summary.md").write_text(summary_md(meta, res), encoding="utf-8")
    return line
