"""Spec configuration: config/specs/<spec>.toml, one file per spec, choices only.

What a class can equip, its races and whether a spec dual wields are the
sim's own tables (tables.py); a spec file holds what the sim cannot know: the
preset, the default metric and rules, which hands the spec fills, the weights'
stats and units, the enchant shortlist, the optimizer's screen and seed sets,
and its set toggles. Keys are documented in config/specs/prot_paladin.toml.

load() returns {spec: dict} with slots as indices:
  label, preset, preset_source, preset_vars {name: value} (variables of the
  rotation file the build sets), character {class, spec, talent {name, tree,
  index}: a point the rotation needs}, default_rules, default_metric,
  pool {phase, max_req_level, min_quality, min_ilvl, main_hand, off_hand,
  weapon_types: the weapon type names the rotation needs, only when limited,
  exclude_items: [item id] the sim overrates for the spec, only when any},
  weights {stats: [stat index], unit: {Metric: stat index}, weapons: [slot index]},
  enchant_options {slot: [effectId]}, screen_slots, close_call_slots,
  seed_sets {name: set id}, climb_set_ids,
  toggles {name: {label, set_id, default, off_seed_sets, on_pieces}}.
"""

import tomllib

from .consts import METRICS, SLOT_INDEX, STAT_INDEX, WEAPON_TYPES, WEIGHT_DELTAS
from .paths import SPECS_DIR

HANDS = {"main_hand": {"one_hand", "two_hand"}, "off_hand": {"shield", "held", "one_hand"}}


class SpecError(ValueError):
    pass


def _slot(name, where):
    if name not in SLOT_INDEX:
        raise SpecError(f"{where}: unknown slot {name!r}; use one of {', '.join(SLOT_INDEX)}")
    return SLOT_INDEX[name]


def _stat(name, where):
    i = STAT_INDEX.get(str(name).lower())
    if i is None:
        raise SpecError(f"{where}: unknown stat {name!r}")
    return i


def parse(key, raw):
    """One spec file's TOML data -> the spec dict."""
    w = f"config/specs/{key}.toml"
    try:
        sd = {k: raw[k] for k in ("label", "preset", "default_metric")}
        pool = raw["pool"]
        for k in ("phase", "max_req_level", "min_quality", "min_ilvl"):
            pool[k]     # noqa: B018 (required)
    except KeyError as exc:
        raise SpecError(f"{w}: missing {exc.args[0]!r}") from None
    if sd["default_metric"].capitalize() not in METRICS:
        raise SpecError(f"{w}: default_metric must be one of {', '.join(m.lower() for m in METRICS)}")
    for hand, kinds in HANDS.items():
        bad = set(pool.get(hand) or []) - kinds
        if bad:
            raise SpecError(f"{w}: pool.{hand} takes {', '.join(sorted(kinds))}; got {', '.join(sorted(bad))}")
    kinds = pool.get("weapon_types")
    if kinds is not None and (not isinstance(kinds, list) or not kinds or set(kinds) - set(WEAPON_TYPES)):
        raise SpecError(f"{w}: pool.weapon_types takes a list of {', '.join(WEAPON_TYPES)}; got {kinds!r}")
    ids = pool.get("exclude_items")
    if ids is not None and (not isinstance(ids, list) or not all(type(i) is int for i in ids)):
        raise SpecError(f"{w}: pool.exclude_items takes a list of item ids; got {ids!r}")
    need = (raw.get("character") or {}).get("talent")
    if need is not None and not (need.get("name") and all(
            isinstance(need.get(k), int) and need[k] > 0 for k in ("tree", "index"))):
        raise SpecError(f"{w}: character.talent takes name, tree and index (both from 1)")
    sd.update(preset_source=raw.get("preset_source"), preset_vars=dict(raw.get("preset_vars") or {}),
              character=raw.get("character") or {},
              default_rules=raw.get("default_rules"),
              pool={**pool, "main_hand": list(pool.get("main_hand") or []),
                    "off_hand": list(pool.get("off_hand") or [])})
    wt = raw.get("weights") or {}
    stats = [_stat(s, w) for s in wt.get("stats") or []] or list(WEIGHT_DELTAS)
    missing = [s for s in stats if s not in WEIGHT_DELTAS]
    if missing:
        raise SpecError(f"{w}: weights.stats has no measuring step for stat index {missing}")
    unit = {}
    for m, s in (wt.get("unit") or {}).items():
        if m.capitalize() not in METRICS:
            raise SpecError(f"{w}: weights.unit: unknown metric {m!r}")
        unit[m.capitalize()] = _stat(s, w)
    weapons = [_slot(s, w) for s in wt.get("weapons") or []]
    if set(weapons) - {14, 15, 16}:
        raise SpecError(f"{w}: weights.weapons takes main_hand, off_hand and ranged")
    sd["weights"] = {"stats": stats, "unit": unit, "weapons": weapons}
    sd["enchant_options"] = {_slot(s, w): [int(e) for e in v]
                             for s, v in (raw.get("enchants") or {}).items()}
    opt = raw.get("optimizer") or {}
    sd["screen_slots"] = [_slot(s, w) for s in opt.get("screen_slots") or []]
    sd["close_call_slots"] = [_slot(s, w) for s in opt.get("close_call_slots") or []]
    sd["seed_sets"] = {n: int(v) for n, v in (opt.get("seed_sets") or {}).items()}
    sd["climb_set_ids"] = [int(v) for v in opt.get("climb_set_ids") or []]
    toggles = {}
    for name, t in (raw.get("toggles") or {}).items():
        if "set_id" not in t:
            raise SpecError(f"{w}: toggles.{name} needs set_id")
        if t.get("default", "on") not in ("on", "off"):
            raise SpecError(f"{w}: toggles.{name}.default is on or off")
        toggles[name] = {"label": t.get("label", name), "set_id": int(t["set_id"]),
                         "default": t.get("default", "on") == "on",
                         "off_seed_sets": {n: int(v) for n, v in (t.get("off_seed_sets") or {}).items()},
                         "on_pieces": {k: list(v) for k, v in (t.get("on_pieces") or {}).items()}}
    sd["toggles"] = toggles
    return sd


_specs = None


def load():
    global _specs
    if _specs is None:
        out = {}
        for path in sorted(SPECS_DIR.glob("*.toml")):
            with path.open("rb") as f:
                out[path.stem] = parse(path.stem, tomllib.load(f))
        _specs = out
    return _specs


# --- set toggles ----------------------------------------------------------------


def toggles(sd, given=None):
    """{name: bool} for every toggle of the spec: the spec's defaults, then `given`.

    given: None, a dict {name: "on"|"off"|bool}, or text "t05=on,other=off".
    """
    from .objective import parse_bool
    out = {n: t["default"] for n, t in sd["toggles"].items()}
    if given in (None, "", {}):
        return out
    if isinstance(given, str):
        pairs = {}
        for part in given.split(","):
            if not part.strip():
                continue
            name, sep, val = part.partition("=")
            if not sep:
                raise ValueError(f"sets: write name=on or name=off; got {part.strip()!r}")
            pairs[name.strip()] = val.strip()
        given = pairs
    for name, val in dict(given).items():
        if name not in out:
            known = ", ".join(out) or "none"
            raise ValueError(f"unknown set toggle {name!r} for {sd['label']}; toggles: {known}")
        out[name] = parse_bool(val, name)
    return out


def off_sets(sd, tog):
    """{set id: label} of the toggles that are off."""
    return {t["set_id"]: t["label"] for n, t in sd["toggles"].items() if not tog.get(n, t["default"])}


def toggles_text(tog, sd=None):
    """'T0.5 on' style text for the toggles, labels from the spec when given."""
    labels = {n: t["label"] for n, t in (sd or {}).get("toggles", {}).items()}
    return ", ".join(f"{labels.get(n, n)} {'on' if v else 'off'}" for n, v in tog.items()) or "no set toggles"


def toggles_suffix(tog):
    """A set name suffix: 't05' when on, 'not05' when off, joined by '_'."""
    return "_".join(n if v else f"no{n}" for n, v in tog.items())


def toggles_of(record):
    """The toggles a job's args, an optimize result or a saved set records.

    Records from before set toggles hold a bare "t05" bool.
    """
    tog = record.get("toggles")
    if tog is not None:
        return dict(tog)
    if record.get("t05") is not None:
        return {"t05": bool(record["t05"])}
    return {}
