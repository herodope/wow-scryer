"""Exclusion-rule profiles: data_root/sim/rules/<name>.json.

A profile says which items a player will accept. The optimizer only proposes
allowed items, and every result names its profile and the profile's hash, so
a finding made under one set of rules is never quoted under another.

Keys (all optional except faction and race):
  faction                    horde | alliance. Enemy-faction quest, vendor and
                             rep sources do not count as a way to get an item.
  race                       proto.Race for sims under this profile, e.g.
                             RaceUndead; it must be one the spec's class can be.
  armor_slots_plate_only     armor slots need armorType 4.
  exclude_raid_zones         drop sources in these zone ids do not count.
  exclude_drop_difficulties  drop sources of these difficulties do not count.
  exclude_rep_factions       rep sources of these factions do not count.
  exclude_limit_categories   items in these limit categories are excluded.
  limit_quantity             {category id: count}: how many items of that limit
                             category the player may wear at once, where it
                             depends on the character (708 Artisan's Tier: one
                             after its quest, two at Honored). Unlisted
                             categories use the item database's count.
  exclude_name_patterns      items whose name contains any are excluded.
  exclude_enemy_patterns     same, for enemy-faction PvP and rep names
                             (factionRestriction is often unset in db.json);
                             the templates hold a list per faction. A leading ^
                             matches the start of the name only.
                             exclude_alliance_patterns is read the same way.
  exclude_premier_epic_pvp   {name_prefix, min_ilvl}.
  exclude_epic_bg_rep        epics from BG vendors / sources / name prefixes.
  exclude_darkspear_epics    {rep_faction, min_quality}.
  exclude_world_boe_epics    epics that are world drops, or have no source and
                             an id below max_unsourced_id (classic BoE ids).
  exclude_quest_ids          items rewarded by these quests are excluded
                             (class quest rewards are not class-restricted).
  exclude_item_ids           explicit blocklist.
  exclude_epic_crafts        crafted sources of epics do not count.
  exclude_random_suffix      random-suffix variants are excluded.
  allow_unknown_source       an item with no sources at all is allowed.

An item is allowed when at least one of its sources counts (or it has none and
allow_unknown_source is set) and no item-level exclusion matches.

Templates ship in config/rules/ (horde.json, alliance.json); `scryer sim rules
new` copies one into data_root/sim/rules/ with the race filled in.
"""

import hashlib
import json
import re

from .consts import ARMOR_SLOTS
from .paths import RULES_TEMPLATES_DIR, current, rel
from .simdb import FACTION_CODE, db

ENEMY_KEYS = ("exclude_enemy_patterns", "exclude_alliance_patterns")


class RulesError(ValueError):
    pass


def list_profiles():
    return sorted(p.stem for p in current().rules.glob("*.json"))


def templates():
    return sorted(p.stem for p in RULES_TEMPLATES_DIR.glob("*.json"))


def missing_step():
    """What to tell the user when no rules profile exists."""
    return (f"No rules profiles in {rel(current().rules)}. Make one from a template: scryer sim "
            f"rules new <name> --from {'|'.join(templates())} --race <proto race, e.g. RaceUndead>; "
            "then add the exclusions you want (keys: the rules section of docs/modules/sim.md).")


def new_profile(name, template, race, description=None):
    """Write data_root/sim/rules/<name>.json from a shipped template. Returns its path."""
    if not re.fullmatch(r"[\w.-]+", name or ""):
        raise RulesError(f"a profile name is letters, digits, _ . -; got {name!r}")
    src = RULES_TEMPLATES_DIR / f"{template}.json"
    if not src.is_file():
        raise RulesError(f"no template {template!r}; templates: {', '.join(templates())}")
    dst = current().rules / f"{name}.json"
    if dst.exists():
        raise RulesError(f"{rel(dst)} exists; pick another name or edit it")
    data = json.loads(src.read_text(encoding="utf-8"))
    data = {"description": description or data.get("description", ""), "faction": data["faction"],
            "race": race, **{k: v for k, v in data.items() if k not in ("description", "faction")}}
    Rules(name, data)       # validates
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return dst


def profile_sha256(data):
    canon = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


class Rules:
    def __init__(self, name, data=None):
        """The profile data_root/sim/rules/<name>.json, or `data` (a snapshot) under that name."""
        if data is None:
            path = current().rules / f"{name}.json"
            if not path.exists():
                known = list_profiles()
                raise RulesError(f"no rules profile {name!r}; known: {', '.join(known)}" if known
                                 else missing_step())
            data = json.loads(path.read_text(encoding="utf-8"))
        self.name = name
        self.data = data
        self.sha256 = profile_sha256(self.data)
        r = self.data
        faction = r.get("faction")
        if faction not in FACTION_CODE:
            raise RulesError(f"{name}: faction must be horde or alliance")
        self.faction = faction
        self.enemy = 3 - FACTION_CODE[faction]
        self.race = r.get("race")
        if not (isinstance(self.race, str) and self.race.startswith("Race")):
            raise RulesError(f"{name}: race is required, a proto race such as RaceUndead or RaceHuman")
        try:
            self.limit_quantity = {int(k): int(v) for k, v in (r.get("limit_quantity") or {}).items()}
        except (TypeError, ValueError, AttributeError):
            raise RulesError(f"{name}: limit_quantity must map limit category ids to counts, "
                             'e.g. {"708": 1}') from None
        if any(v < 1 for v in self.limit_quantity.values()):
            raise RulesError(f"{name}: a limit_quantity count must be 1 or more "
                             "(exclude_limit_categories excludes a category)")
        if all(k in r for k in ENEMY_KEYS):
            raise RulesError(f"{name}: give exclude_enemy_patterns only (exclude_alliance_patterns "
                             "is its older name)")
        pats = next((r[k] for k in ENEMY_KEYS if k in r), None) or []
        self._enemy_rx = re.compile("|".join(
            "^" + re.escape(p[1:]) if p.startswith("^") else re.escape(p) for p in pats)) if pats else None
        self._quest_items = None

    def describe(self):
        return f"{self.name} ({self.sha256[:8]})"

    # --- source level ----------------------------------------------------

    def _source_counts(self, it, src):
        k, v = next(iter(src.items()))
        r = self.data
        if v.get("faction") == self.enemy or v.get("factionId") == self.enemy:
            return False
        if k == "drop":
            if v.get("zoneId") in (r.get("exclude_raid_zones") or []):
                return False
            if v.get("difficulty") in (r.get("exclude_drop_difficulties") or []):
                return False
        if k == "crafted" and r.get("exclude_epic_crafts") and it["quality"] >= 4:
            return False
        if k == "rep" and v.get("repFactionId") in (r.get("exclude_rep_factions") or []):
            return False
        if k == "pvp" and self._enemy_name(it["name"]):
            return False
        return True

    def _enemy_name(self, name):
        return bool(self._enemy_rx and self._enemy_rx.search(name))

    def ok_source(self, it):
        ss = it.get("sources") or []
        if not ss:
            return bool(self.data.get("allow_unknown_source", True))
        return any(self._source_counts(it, s) for s in ss)

    # --- item level ------------------------------------------------------

    def _quest_blocked(self):
        if self._quest_items is None:
            qids = set(self.data.get("exclude_quest_ids") or [])
            self._quest_items = {
                i["id"] for i in db().items.values()
                for s in i.get("sources") or []
                if "quest" in s and s["quest"].get("id") in qids}
        return self._quest_items

    def excluded_reason(self, cand, off=None):
        """Why a pool candidate is not allowed, or None if it is.

        cand is a pool entry: id, name, suffix, slots, q, ilvl, setId, src,
        armorType. off: {set id: label} of the spec's set toggles that are off.
        """
        r = self.data
        it = db().item(cand["id"]) or {}
        name = cand["name"]
        if r.get("exclude_random_suffix") and cand.get("suffix"):
            return "random suffix"
        if cand["id"] in (r.get("exclude_item_ids") or []):
            return "item blocklist"
        if it.get("factionRestriction") == self.enemy:
            return "enemy faction item"
        if self._enemy_name(name):
            return "enemy faction name"
        for p in r.get("exclude_name_patterns") or []:
            if p in name:
                return f"name pattern {p!r}"
        if (it.get("limitCategory") or None) in (r.get("exclude_limit_categories") or []):
            return f"limit category {it.get('limitCategory')}"
        if cand["id"] in self._quest_blocked():
            return "quest blocklist"
        pp = r.get("exclude_premier_epic_pvp")
        if pp and name.startswith(pp.get("name_prefix", "Premier")) and (cand.get("ilvl") or 0) >= pp.get("min_ilvl", 65):
            return "premier epic PvP"
        dk = r.get("exclude_darkspear_epics")
        if dk and cand["q"] >= dk.get("min_quality", 4) and any(
                "rep" in s and s["rep"].get("repFactionId") == dk.get("rep_faction", 2798)
                for s in it.get("sources") or []):
            return "Darkspear epic"
        if cand["q"] >= 4:
            src = cand.get("src") or []
            wb = r.get("exclude_world_boe_epics")
            if wb and ((not src and cand["id"] < wb.get("max_unsourced_id", 200000))
                       or any(s.startswith("drop:World") for s in src)):
                return "world BoE epic"
            bg = r.get("exclude_epic_bg_rep")
            if bg:
                if any(s.startswith("pvp")
                       or any(x in s for x in bg.get("source_substrings") or [])
                       or any(v in s for v in bg.get("vendors") or []) for s in src):
                    return "epic BG/PvP reward"
                if name.startswith(tuple(bg.get("name_prefixes") or ())):
                    return "epic BG rep reward"
        if off and cand.get("setId") in off:
            return f"{off[cand['setId']]} off"
        if r.get("armor_slots_plate_only") and cand["slots"][0] in ARMOR_SLOTS and cand.get("armorType") != 4:
            return "not plate"
        if not self.ok_source(it):
            return "no allowed source"
        return None

    def allowed(self, cand, off=None):
        return self.excluded_reason(cand, off) is None
