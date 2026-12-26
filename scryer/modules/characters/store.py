"""Character profiles from addon saved data. Standard library only.

Two addons' SavedVariables are read, from every account under
<client>/WTF/Account/<account>/SavedVariables/:

- ScryerSnapshot.lua, written by the ScryerSnapshot addon that ships in
  addon/ScryerSnapshot next to this file. It saves only when the user types
  /snapshot in game:

      ScryerSnapshotDB = { v = 1, chars = { [guid] = snapshot } }

  A snapshot holds what the game gives: item strings for equipped slots
  (inventory slots 1-19), bags and bank tabs, talent ranks by TraitDefinition
  ID, profession skill lines, the race and class file names. This module
  interprets them: item strings into id, enchant, gems and random suffix;
  talent ranks into the sim's positional talent string, from the talent trees
  of the sim checkout (the trees folder the caller passes to Store); the spec
  from points per tree; the
  race into the sim's race name. Each part (gear, bags, bank, talents,
  professions, money) carries its own time.

- WowSimsExporter.lua (github.com/wowsims/exporter):
  WSEDB.profiles[<profile>].savedCharacters, each an export as a JSON string
  (gear as the sim's 17 slots, talent string, spec, race, professions).

The store keeps one profile per character under <data_root>/characters/,
keyed by GUID, made of sections (SECTIONS). A save replaces a section only
when it is at least as new as the stored one, so the newest source wins part
by part. A history line is kept each time gear, talents, professions, level,
spec or race change.

This file imports nothing from Scryer: the characters module (__init__.py
next to this file) and the sim module call it with the paths they resolved.

Known limits of the sources:
- WoW writes SavedVariables on logout or /reload, not when an addon saves.
- The bank can be read only while a banker window is open; a bank section
  is as old as the last /snapshot made at the bank.
- The exporter saves only max-level characters, at most 20, and keys its entry
  by UnitName("player") .. "-" .. GetRealmName(). On Forever that is the first
  name and an empty realm (measured: "Dr-"), so characters sharing a first
  name replace each other in its file. Each survives here if a sync ran while
  it was in the file.
- A Forever GUID can change (EllesmereUI's source says its realm part can be
  dropped; source-read, NOT MEASURED here). A GUID the store has not seen
  takes over the profile with the same full name and class whose level is not
  above the new one (see Store._resolve_key).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

EXPORTER = "WowSimsExporter"
SAVED_FILE = f"{EXPORTER}.lua"
SAVED_VAR = "WSEDB"
SNAPSHOT = "ScryerSnapshot"
SNAPSHOT_FILE = f"{SNAPSHOT}.lua"
SNAPSHOT_VAR = "ScryerSnapshotDB"
SNAPSHOT_SCHEMA = 1
SCHEMA = 2

MODULE_DIR = Path(__file__).resolve().parent
ADDON_DIR = MODULE_DIR / "addon" / SNAPSHOT
# Inside a wowsims/forever checkout: the talent trees, one <class>.json each.
# Each talent's definitionId is the client's TraitDefinition ID.
TREES_IN_CHECKOUT = ("ui", "sim", "talents", "trees")

# The sim's proto ItemSlot order (the exporter's gear order too).
SLOTS = ("head", "neck", "shoulder", "back", "chest", "wrist", "hands", "waist",
         "legs", "feet", "finger1", "finger2", "trinket1", "trinket2",
         "main_hand", "off_hand", "ranged")
# The inventory slot ID of each SLOTS entry.
INV_SLOTS = (1, 2, 3, 15, 5, 9, 10, 6, 7, 8, 11, 12, 13, 14, 16, 17, 18)

# The fields each section owns. A save replaces all of a section's fields.
SECTIONS = {
    "identity": ("guid", "name", "realm", "class", "race", "level", "flavor", "build"),
    "gear": ("gear",),
    "talents": ("talents", "spec", "talent_ranks", "glyphs"),
    "professions": ("professions",),
    "bags": ("bags",),
    "bank": ("bank",),
    "money": ("money",),
}

# SkillLine IDs of the primary professions, with the names the sim uses.
PROFESSIONS = {164: "Blacksmithing", 165: "Leatherworking", 171: "Alchemy", 182: "Herbalism",
               186: "Mining", 197: "Tailoring", 202: "Engineering", 333: "Enchanting",
               393: "Skinning", 755: "Jewelcrafting", 773: "Inscription"}

# Spec per talent tree, the exporter's Forever rules (Flavors/Forever/Flavor.lua).
SPEC_BY_TREE = {
    "shaman": ("elemental", "enhancement", "restoration"),
    "hunter": ("beast_mastery", "marksman", "survival"),
    "druid": ("balance", "feral", "restoration"),
    "warlock": ("affliction", "demonology", "destruction"),
    "rogue": ("assassination", "combat", "subtlety"),
    "mage": ("arcane", "fire", "frost"),
    "warrior": ("arms", "fury", "protection"),
    "paladin": ("holy", "protection", "retribution"),
    "priest": ("holy_disc", "holy_disc", "shadow"),
}
THICK_HIDE, SHREDDING_ATTACKS = 134403, 134406  # TraitDefinition IDs (feral bear test)

SIM_SITE = "https://www.wowsims.com/forever/"


class LuaError(ValueError):
    pass


class CharacterError(ValueError):
    pass


# --- SavedVariables parser ------------------------------------------------------
#
# SavedVariables files are Lua assignments of table constructors. This parser
# reads that subset as data and never executes anything.

_ESC = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
        "v": "\v", "\\": "\\", '"': '"', "'": "'", "\n": "\n"}
_NUM = re.compile(r"-?(0[xX][0-9a-fA-F]+|(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?)")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class _Parser:
    def __init__(self, text: str):
        self.s = text
        self.i = 0

    def error(self, msg: str):
        line = self.s.count("\n", 0, self.i) + 1
        raise LuaError(f"line {line}: {msg}")

    def ws(self):
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n﻿":
                self.i += 1
            elif s.startswith("--", self.i):
                m = re.match(r"--\[(=*)\[", s[self.i:])
                if m:
                    end = s.find("]" + m.group(1) + "]", self.i + m.end())
                    self.i = n if end < 0 else end + len(m.group(1)) + 2
                else:
                    end = s.find("\n", self.i)
                    self.i = n if end < 0 else end + 1
            else:
                break

    def peek(self) -> str:
        self.ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def expect(self, c: str):
        if self.peek() != c:
            self.error(f"expected {c!r}, found {self.s[self.i:self.i + 12]!r}")
        self.i += 1

    def assignments(self) -> dict:
        out = {}
        while self.peek():
            m = _NAME.match(self.s, self.i)
            if not m:
                self.error("expected a variable name")
            self.i = m.end()
            self.expect("=")
            out[m.group(0)] = self.value()
            if self.peek() == ";":
                self.i += 1
        return out

    def value(self):
        c = self.peek()
        if c == "{":
            return self.table()
        if c in "\"'":
            return self.string()
        if c == "[" and re.match(r"\[=*\[", self.s[self.i:]):
            return self.long_string()
        for word, val in (("true", True), ("false", False), ("nil", None)):
            if self.s.startswith(word, self.i) and not _NAME.match(self.s, self.i + len(word)):
                self.i += len(word)
                return val
        m = _NUM.match(self.s, self.i)
        if m:
            self.i = m.end()
            t = m.group(0)
            if "x" in t.lower():
                return int(t, 16)
            return float(t) if any(ch in t for ch in ".eE") else int(t)
        for word, val in (("-nan", float("nan")), ("nan", float("nan")),
                          ("inf", float("inf")), ("-inf", float("-inf"))):
            if self.s.startswith(word, self.i):
                self.i += len(word)
                return val
        self.error(f"unexpected {self.s[self.i:self.i + 12]!r}")

    def string(self) -> str:
        q = self.s[self.i]
        self.i += 1
        out = []
        s = self.s
        while True:
            if self.i >= len(s):
                self.error("unterminated string")
            c = s[self.i]
            if c == q:
                self.i += 1
                return "".join(out)
            if c == "\n":
                self.error("newline in string")
            if c != "\\":
                out.append(c)
                self.i += 1
                continue
            self.i += 1
            e = s[self.i] if self.i < len(s) else ""
            if e in _ESC:
                out.append(_ESC[e])
                self.i += 1
            elif e == "\r":
                out.append("\n")
                self.i += 2 if s.startswith("\r\n", self.i) else 1
            elif e.isdigit():
                m = re.match(r"\d{1,3}", s[self.i:])
                out.append(chr(int(m.group(0))))
                self.i += m.end()
            elif e == "x":
                out.append(chr(int(s[self.i + 1:self.i + 3], 16)))
                self.i += 3
            elif e == "z":
                self.i += 1
                while self.i < len(s) and s[self.i] in " \t\r\n":
                    self.i += 1
            elif e == "u":
                m = re.match(r"u\{([0-9a-fA-F]+)\}", s[self.i:])
                if not m:
                    self.error("bad \\u escape")
                out.append(chr(int(m.group(1), 16)))
                self.i += m.end()
            else:
                self.error(f"bad escape \\{e}")

    def long_string(self) -> str:
        m = re.match(r"\[(=*)\[\n?", self.s[self.i:])
        close = "]" + m.group(1) + "]"
        start = self.i + m.end()
        end = self.s.find(close, start)
        if end < 0:
            self.error("unterminated long string")
        self.i = end + len(close)
        return self.s[start:end]

    def table(self):
        self.expect("{")
        arr, obj = [], {}
        while True:
            c = self.peek()
            if c == "}":
                self.i += 1
                break
            if c == "[" and not re.match(r"\[=*\[", self.s[self.i:]):
                self.i += 1
                k = self.value()
                self.expect("]")
                self.expect("=")
                obj[k] = self.value()
            else:
                m = _NAME.match(self.s, self.i)
                after = self.s[m.end():].lstrip(" \t\r\n") if m else ""
                if m and m.group(0) not in ("true", "false", "nil") and after.startswith("=") \
                        and not after.startswith("=="):
                    self.i = m.end()
                    self.expect("=")
                    obj[m.group(0)] = self.value()
                else:
                    arr.append(self.value())
            c = self.peek()
            if c in ",;":
                self.i += 1
            elif c != "}":
                self.error(f"expected ',' or '}}', found {self.s[self.i:self.i + 12]!r}")
        if not obj:
            return arr
        for n, v in enumerate(arr, 1):
            obj[n] = v
        if all(isinstance(k, int) for k in obj) and sorted(obj) == list(range(1, len(obj) + 1)):
            return [obj[k] for k in range(1, len(obj) + 1)]
        return obj


def parse_saved_variables(text: str) -> dict:
    """{variable: value} for a SavedVariables file. Tables become lists when
    their keys are exactly 1..n, dicts otherwise."""
    return _Parser(text).assignments()


def lua_pairs(x) -> list[tuple]:
    """(key, value) pairs of a parsed Lua table, a list counted from 1; nil values left out."""
    if isinstance(x, list):
        return [(i, v) for i, v in enumerate(x, 1) if v is not None]
    if isinstance(x, dict):
        return [(k, v) for k, v in x.items() if v is not None]
    return []


# --- small helpers --------------------------------------------------------------


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")
    return s or "unnamed"


def name_key(name: str, realm: str) -> str:
    return slug(f"{name}-{realm}" if realm else name)


def key_for(name: str, realm: str, guid: str = "") -> str:
    """The store key: the GUID when there is one, else name and realm."""
    return slug(guid) if guid else name_key(name, realm)


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _when(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else ""


def money_text(copper) -> str:
    c = _int(copper)
    return f"{c // 10000}g {c // 100 % 100}s {c % 100}c"


# --- interpreting game values ---------------------------------------------------


def parse_item(s) -> dict | None:
    """{id, enchant, random_suffix, gems?, link} from an item string
    ("item:id:enchant:gem1:gem2:gem3:gem4:suffix:..."); None for anything else
    (battle pets, keystones, empty)."""
    if not isinstance(s, str) or not s.startswith("item:"):
        return None
    f = s.split(":")

    def n(i):
        return _int(f[i]) if i < len(f) else 0

    iid = n(1)
    if not iid:
        return None
    out = {"id": iid, "enchant": n(2), "random_suffix": n(7)}
    gems = [n(i) for i in range(3, 7)]
    if any(gems):
        out["gems"] = gems
    out["link"] = s
    return out


def item_bonuses(it: dict) -> list[int]:
    """An item's ItemBonusList IDs: its `bonuses`, else those of its item string,
    whose field 13 counts them and which follow it. This client keeps a random
    suffix there, and field 7 (random_suffix) stays 0. A bonus need not be a suffix."""
    if it.get("bonuses"):
        return [_int(b) for b in it["bonuses"]]
    f = str(it.get("link") or "").split(":")
    n = _int(f[13]) if len(f) > 13 else 0
    return [_int(x) for x in f[14:14 + max(n, 0)] if _int(x)]


_trees: dict[tuple[str, str], list[list[int]] | None] = {}


def sim_trees(cls: str, trees_dir: Path | None) -> list[list[int]] | None:
    """The sim's trees for a class: TraitDefinition IDs in the sim's talent
    order, from <trees_dir>/<class>.json. None when the file is not there."""
    cls = (cls or "").lower()
    if trees_dir is None:
        return None
    key = (str(trees_dir), cls)
    if key not in _trees:
        try:
            data = json.loads((Path(trees_dir) / f"{cls}.json").read_text(encoding="utf-8"))
            _trees[key] = [[_int(t.get("definitionId")) for t in tree.get("talents") or []]
                           for tree in data]
        except (OSError, ValueError, AttributeError):
            _trees[key] = None
    return _trees[key]


def talent_string(cls: str, ranks: dict[int, int],
                  trees_dir: Path | None) -> tuple[str | None, int]:
    """(the sim's talent string, points in ranks that no sim talent holds).
    None when the sim's trees are not there. Trailing zeroes of each tree and
    trailing dashes are trimmed, as the sim writes it."""
    trees = sim_trees(cls, trees_dir)
    if trees is None:
        return None, 0
    placed, parts = 0, []
    for tree in trees:
        digits = []
        for d in tree:
            r = ranks.get(d, 0) if d else 0
            placed += r
            digits.append(str(min(r, 9)))
        parts.append("".join(digits).rstrip("0"))
    return "-".join(parts).rstrip("-"), sum(ranks.values()) - placed


def talent_points(talents: str) -> list[int]:
    trees = (talents or "").split("-")
    pts = [sum(int(c) for c in t if c.isdigit()) for t in trees]
    return (pts + [0, 0, 0])[:max(3, len(pts))]


def spec_for(cls: str, talents: str, ranks: dict[int, int] | None = None) -> str:
    """The sim spec name for a talent string: the tree with the most points
    (the first one on a tie), feral_bear for a feral druid with Thick Hide and
    without Shredding Attacks."""
    names = SPEC_BY_TREE.get((cls or "").lower())
    if not names:
        return ""
    pts = talent_points(talents)[:3]
    i = max(range(3), key=lambda k: (pts[k], -k))
    if cls == "druid" and i == 1 and ranks is not None \
            and ranks.get(THICK_HIDE, 0) > 0 and ranks.get(SHREDDING_ATTACKS, 0) == 0:
        return "feral_bear"
    return names[i]


def race_for_sim(race_file, localized="", faction="") -> str:
    """The sim's race name from the game's race file name ("Scourge" -> "Undead"),
    the exporter's rules (ExportStructures/Character.lua)."""
    race_file = str(race_file or "")
    names = f"{race_file} {localized or ''}".lower()
    if "skyborne" in names:
        compact = re.sub(r"[\s_\-]", "", names)
        if "highorder" in compact:
            return "HighOrderSkyborne"
        if "windshaper" in compact:
            return "WindshaperSkyborne"
        if faction == "Horde":
            return "WindshaperSkyborne"
        if faction == "Alliance":
            return "HighOrderSkyborne"
    if race_file == "Pandaren":
        return f"Pandaren ({(faction or '?')[:1]})"
    return race_file.replace("Scourge", "Undead")


# --- the saved data files -------------------------------------------------------


def saved_files(client: Path | None) -> list[Path]:
    """Every account's ScryerSnapshot.lua and WowSimsExporter.lua, each with its .bak."""
    if not client:
        return []
    out = []
    accounts = Path(client) / "WTF" / "Account"
    if not accounts.is_dir():
        return []
    for acct in sorted(p for p in accounts.iterdir() if p.is_dir()):
        sv = acct / "SavedVariables"
        for name in (SNAPSHOT_FILE, SNAPSHOT_FILE + ".bak", SAVED_FILE, SAVED_FILE + ".bak"):
            if (sv / name).is_file():
                out.append(sv / name)
    return out


def _read_var(path: Path, var: str):
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        return parse_saved_variables(text).get(var), None
    except (OSError, LuaError) as exc:
        return None, f"{path.name}: cannot read: {exc}"


def read_saved(path: Path) -> tuple[list[dict], list[str]]:
    """The exporter's file: (entries, warnings). Each entry: {entry_name, timestamp, profile, data}."""
    db, err = _read_var(path, SAVED_VAR)
    if err:
        return [], [err]
    if not isinstance(db, dict):
        return [], [f"{path.name}: no {SAVED_VAR} table"]
    entries, warns = [], []
    profiles = db.get("profiles") or {}
    for prof_name, prof in (profiles.items() if isinstance(profiles, dict) else []):
        saved = prof.get("savedCharacters") if isinstance(prof, dict) else None
        for e in saved if isinstance(saved, list) else []:
            if not isinstance(e, dict) or not isinstance(e.get("data"), str):
                continue
            try:
                data = json.loads(e["data"])
            except ValueError as exc:
                warns.append(f"{path.name}: entry {e.get('name')!r} holds invalid JSON ({exc})")
                continue
            entries.append({"entry_name": e.get("name"), "timestamp": e.get("timestamp"),
                            "profile": prof_name, "data": data})
    return entries, warns


def read_snapshots(path: Path) -> tuple[list[dict], list[str]]:
    """The snapshot addon's file: (snapshots, warnings)."""
    db, err = _read_var(path, SNAPSHOT_VAR)
    if err:
        return [], [err]
    if not isinstance(db, dict):
        return [], [f"{path.name}: no {SNAPSHOT_VAR} table"]
    warns = []
    if _int(db.get("v")) > SNAPSHOT_SCHEMA:
        warns.append(f"{path.name}: snapshot schema {db.get('v')} is newer than this module reads "
                     f"({SNAPSHOT_SCHEMA}); update the characters module")
    out = []
    for guid, snap in lua_pairs(db.get("chars")):
        if isinstance(snap, dict):
            snap = dict(snap)
            snap.setdefault("guid", guid)
            out.append(snap)
    return out, warns


# --- updates: what one save says about a character -------------------------------
#
# An update is a partial profile: the fields of the sections it carries, and
# sections = {section: {saved_at, origin}}. Store.put merges it.


def _sections(names, saved_at: int, origin: str) -> dict:
    return {s: {"saved_at": saved_at, "origin": origin} for s in names}


def _gear_from_export(raw) -> list:
    items = (raw or {}).get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return [None] * len(SLOTS)
    out = []
    for i, slot in enumerate(SLOTS):
        it = items[i] if i < len(items) else None
        if not isinstance(it, dict) or not _int(it.get("id")):
            out.append(None)
            continue
        out.append({"slot": slot, "id": _int(it["id"]), "enchant": _int(it.get("enchant")),
                    "random_suffix": _int(it.get("random_suffix"))})
    return out


def bag_items(raw) -> list[dict]:
    """Items of a pasted bag export."""
    items = (raw or {}).get("items") if isinstance(raw, dict) else raw
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and _int(it.get("id")):
            out.append({"id": _int(it["id"]), "enchant": _int(it.get("enchant")),
                        "random_suffix": _int(it.get("random_suffix"))})
    return out


def is_character_export(d) -> bool:
    return isinstance(d, dict) and isinstance(d.get("class"), str) and bool(d.get("class"))


def is_bag_export(d) -> bool:
    return isinstance(d, dict) and isinstance(d.get("items"), list) and not is_character_export(d)


def profile_from_export(d: dict, *, saved_at: int | None, origin: str) -> dict:
    """An update from one exporter export: identity, gear, talents, professions."""
    if not is_character_export(d):
        raise CharacterError("not a WowSimsExporter character export (no class)")
    name = str(d.get("name") or "").strip()
    realm = str(d.get("realm") or "").strip()
    if not name:
        raise CharacterError("the export has no character name")
    saved_at = _int(saved_at) or int(time.time())
    guid = str(d.get("id") or "")
    u = {
        "key": key_for(name, realm, guid),
        "guid": guid, "name": name, "realm": realm,
        "class": str(d.get("class")).lower(), "race": str(d.get("race") or ""),
        "level": _int(d.get("level")), "flavor": str(d.get("flavor") or ""),
        "talents": str(d.get("talents") or ""), "spec": str(d.get("spec") or ""),
        "professions": [{"name": str(p.get("name")), "level": _int(p.get("level"))}
                        for p in d.get("professions") or [] if isinstance(p, dict) and p.get("name")],
        "gear": _gear_from_export(d.get("gear")),
        "exporter_version": str(d.get("version") or ""),
        "sections": _sections(("identity", "gear", "talents", "professions"), saved_at, origin),
    }
    if isinstance(d.get("glyphs"), (list, dict)) and d.get("glyphs"):
        u["glyphs"] = d["glyphs"]
    return u


def _containers(raw) -> dict:
    """{items, containers, other} from a snapshot's container list."""
    items, conts, other = [], [], 0
    for _, c in lua_pairs(raw):
        if not isinstance(c, dict):
            continue
        bag = _int(c.get("bag"))
        counts = dict(lua_pairs(c.get("counts")))
        used = 0
        for slot, s in lua_pairs(c.get("items")):
            it = parse_item(s)
            if it:
                items.append({**it, "count": _int(counts.get(slot), 1) or 1, "bag": bag,
                              "slot": _int(slot)})
                used += 1
            elif isinstance(s, str):
                other += 1
        conts.append({"bag": bag, "size": _int(c.get("size")), "used": used})
    return {"items": items, "containers": conts, "other": other}


def profile_from_snapshot(snap: dict, *, origin: str,
                          trees_dir: Path | None = None) -> tuple[dict, list[str]]:
    """(update, notes) from one ScryerSnapshot entry. trees_dir: the sim
    checkout's talent trees, for the talent string."""
    guid = str(snap.get("guid") or "")
    first, surname = str(snap.get("first") or "").strip(), str(snap.get("surname") or "").strip()
    name = f"{first} {surname}".strip()
    if not guid or not name:
        raise CharacterError("the snapshot has no GUID or name")
    cls = str(snap.get("class") or "").lower()
    realm = str(snap.get("realm") or "")
    t0 = _int(snap.get("time"))
    notes = []
    u = {"key": key_for(name, realm, guid), "guid": guid, "name": name, "realm": realm,
         "class": cls, "race": race_for_sim(snap.get("race"), snap.get("raceName"), snap.get("faction")),
         "level": _int(snap.get("level")), "flavor": "forever", "build": str(snap.get("build") or ""),
         "sections": _sections(("identity",), t0, origin)}

    def part(section, field="time"):
        v = snap.get(section)
        if not isinstance(v, dict):
            return None
        u["sections"][section if section != "equipped" else "gear"] = {
            "saved_at": _int(v.get(field)) or t0, "origin": origin}
        return v

    eq = part("equipped")
    if eq is not None:
        items = dict(lua_pairs(eq.get("items")))
        gear = []
        for slot, inv in zip(SLOTS, INV_SLOTS):
            it = parse_item(items.get(inv))
            gear.append({"slot": slot, **it} if it else None)
        u["gear"] = gear

    tl = part("talents")
    if tl is not None:
        ranks = {_int(k): _int(v) for k, v in lua_pairs(tl.get("ranks")) if _int(k) and _int(v)}
        s, unplaced = talent_string(cls, ranks, trees_dir)
        if s is None:
            notes.append(f"{name}: no sim talent trees for {cls} at {trees_dir} (build the sim: "
                         f"scryer sim build); talent string left empty")
        elif unplaced:
            notes.append(f"{name}: {unplaced} talent points are on talents the sim's trees do not "
                         f"hold (sim checkout older than the client?)")
        u["talents"] = s or ""
        u["talent_ranks"] = {str(k): v for k, v in sorted(ranks.items())}
        u["spec"] = spec_for(cls, s or "", ranks)

    pr = part("professions")
    if pr is not None:
        profs = []
        for _, p in lua_pairs(pr.get("list")):
            if isinstance(p, dict) and _int(p.get("skillLine")):
                sl = _int(p["skillLine"])
                profs.append({"name": PROFESSIONS.get(sl, str(p.get("name") or sl)),
                              "level": _int(p.get("level")), "max": _int(p.get("max")),
                              "skill_line": sl})
        u["professions"] = profs

    mo = part("money")
    if mo is not None:
        u["money"] = _int(mo.get("copper"))
    for section in ("bags", "bank"):
        v = part(section)
        if v is not None:
            u[section] = _containers(v.get("containers"))
    return u, notes


# --- profiles -------------------------------------------------------------------


def _gear_sig(gear) -> list:
    return [(g["id"], g.get("enchant", 0), g.get("random_suffix", 0), *item_bonuses(g)) if g else None
            for g in gear or []]


def content_hash(p: dict) -> str:
    """Hash of the build: gear (id, enchant, suffix), talents, primary professions,
    level, spec, race. Bags, bank and money are left out."""
    profs = sorted((x.get("name"), x.get("level")) for x in p.get("professions") or []
                   if x.get("name") in PROFESSIONS.values())
    keep = {"gear": _gear_sig(p.get("gear")), "talents": p.get("talents"), "professions": profs,
            "level": p.get("level"), "spec": p.get("spec"), "race": p.get("race"),
            "glyphs": p.get("glyphs")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:16]


def merge(old: dict | None, u: dict, key: str) -> tuple[dict, list[str], list[str]]:
    """(profile, sections applied, sections skipped as older than the stored ones)."""
    new = json.loads(json.dumps(old)) if old else {}
    new["schema"], new["key"] = SCHEMA, key
    secs = new.setdefault("sections", {})
    applied, older = [], []
    for sec, meta in (u.get("sections") or {}).items():
        fields = SECTIONS.get(sec)
        if not fields:
            continue
        cur, t = secs.get(sec), _int(meta.get("saved_at"))
        if cur and _int(cur.get("saved_at")) > t:
            older.append(sec)
            continue
        if cur and _int(cur.get("saved_at")) == t and all(new.get(f) == u.get(f) for f in fields):
            continue
        for f in fields:
            if f in u:
                new[f] = u[f]
            else:
                new.pop(f, None)
        secs[sec] = {"saved_at": t, "origin": str(meta.get("origin") or "")}
        applied.append(sec)
    if "exporter_version" in u and "identity" in applied:
        new["exporter_version"] = u["exporter_version"]
    if secs:
        newest = max(secs.values(), key=lambda s: s["saved_at"])
        new["saved_at"], new["origin"] = newest["saved_at"], newest["origin"]
        new["saved_at_text"] = _when(newest["saved_at"])
    return new, applied, older


def section_text(p: dict, section: str) -> str | None:
    s = (p.get("sections") or {}).get(section)
    return _when(s["saved_at"]) if s else None


def owned_items(p: dict) -> list[dict]:
    """Bag and bank items, each with where = 'bags' or 'bank'."""
    out = []
    for where in ("bags", "bank"):
        for it in (p.get(where) or {}).get("items") or []:
            out.append({**it, "where": where})
    return out


def sim_page(p: dict) -> str:
    """The sim site's page for the character's class (the exporter's spec pages)."""
    pages = {("druid", "balance"): "druid/balance", ("druid", "feral_bear"): "druid/feralbear",
             ("druid", "feral"): "druid/feralcat", ("druid", "restoration"): "druid/restoration",
             ("paladin", "holy"): "paladin/holy", ("paladin", "protection"): "paladin/protection",
             ("paladin", "retribution"): "paladin/retribution", ("priest", "shadow"): "priest/dps",
             ("priest", "holy_disc"): "priest/healer", ("shaman", "elemental"): "shaman/elemental",
             ("shaman", "enhancement"): "shaman/enhancement",
             ("shaman", "restoration"): "shaman/restoration",
             ("warrior", "protection"): "warrior/protection"}
    page = pages.get((p.get("class"), p.get("spec")))
    if not page and p.get("class") in ("hunter", "mage", "rogue", "warlock", "warrior"):
        page = f"{p['class']}/dps"
    return SIM_SITE + (page or "")


# --- the store ------------------------------------------------------------------


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class Store:
    """<data_root>/characters/: <key>.json per character (key = the GUID,
    slugged), <key>.history.jsonl, and _sync.json (the source files' size and
    mtime at the last sync). trees_dir: the sim checkout's talent trees, for
    the talent strings of ScryerSnapshot saves; None leaves them empty."""

    def __init__(self, root: Path, trees_dir: Path | None = None):
        self.root = Path(root)
        self.trees_dir = Path(trees_dir) if trees_dir else None
        self._migrated = False

    # -- files

    def path(self, key: str) -> Path:
        return self.root / f"{key}.json"

    def hist_path(self, key: str) -> Path:
        return self.root / f"{key}.history.jsonl"

    def load(self, key: str) -> dict | None:
        try:
            return json.loads(self.path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return [f for f in sorted(self.root.glob("*.json")) if not f.name.startswith("_")]

    def all(self) -> list[dict]:
        self.migrate()
        out = []
        for f in self._files():
            p = self.load(f.stem)
            if p and p.get("schema") == SCHEMA:
                out.append(p)
        out.sort(key=lambda p: -_int(p.get("saved_at")))
        return out

    def history(self, key: str) -> list[dict]:
        out = []
        try:
            for line in self.hist_path(key).read_text(encoding="utf-8").splitlines():
                if line.strip():
                    out.append(json.loads(line))
        except (OSError, ValueError):
            pass
        return out

    def _append_history(self, p: dict) -> None:
        rec = {"saved_at": p.get("saved_at"), "saved_at_text": p.get("saved_at_text"),
               "hash": content_hash(p), "origin": p.get("origin"),
               **{k: p.get(k) for k in ("level", "spec", "race", "talents", "professions")},
               "gear": [{**{k: g[k] for k in ("slot", "id", "enchant", "random_suffix")},
                         **({"bonuses": b} if (b := item_bonuses(g)) else {})} if g else None
                        for g in p.get("gear") or []]}
        f = self.hist_path(p["key"])
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _move(self, old_key: str, new_key: str) -> None:
        """Move a profile's history under another key (appended to any there) and
        delete the old profile file."""
        oh, nh = self.hist_path(old_key), self.hist_path(new_key)
        if oh.is_file():
            nh.parent.mkdir(parents=True, exist_ok=True)
            with nh.open("a", encoding="utf-8") as fh:
                fh.write(oh.read_text(encoding="utf-8"))
            oh.unlink()
        if old_key != new_key:
            self.path(old_key).unlink(missing_ok=True)

    # -- schema 1 (keyed by name and realm, one saved_at) to schema 2

    def migrate(self) -> list[str]:
        """Re-key schema 1 profiles by GUID and give them sections. Returns 'old -> new' lines."""
        if self._migrated:
            return []
        self._migrated = True
        moved = []
        for f in self._files():
            p = self.load(f.stem)
            if not p or p.get("schema") != 1:
                continue
            t, origin = _int(p.get("saved_at")), p.get("origin") or "schema 1"
            u = {k: v for k, v in p.items() if k not in ("schema", "key", "saved_at", "saved_at_text",
                                                        "origin")}
            u["sections"] = _sections(("identity", "gear", "talents", "professions"), t, origin)
            bags = p.get("bags")
            if isinstance(bags, dict):
                u["bags"] = {"items": bags.get("items") or [], "containers": [], "other": 0}
                u["sections"]["bags"] = {"saved_at": _int(bags.get("imported_at")), "origin": "import"}
            old_key = f.stem
            new_key = key_for(p.get("name", ""), p.get("realm", ""), p.get("guid", ""))
            new, _, _ = merge(self.load(new_key) if new_key != old_key else None, u, new_key)
            _write_json(self.path(new_key), new)
            self._move(old_key, new_key)
            moved.append(f"{old_key} -> {new_key}")
        return moved

    # -- put

    def _resolve_key(self, u: dict) -> tuple[str, dict | None]:
        """(key, profile to take over). A GUID the store has not seen takes over
        the profile with the same full name and class whose level is not above
        the update's: the same character after a GUID change, or one stored by
        name before it had a GUID. A GUID a profile already took over maps to it."""
        guid = u.get("guid") or ""
        key = key_for(u.get("name", ""), u.get("realm", ""), guid)
        if not guid or self.path(key).exists():
            return key, None
        allp = self.all()
        for p in allp:
            if guid in (p.get("previous_guids") or []):
                return p["key"], None
        cands = [p for p in allp
                 if p.get("guid") != guid and p.get("name") == u.get("name")
                 and p.get("class") == u.get("class")
                 and _int(p.get("level")) <= _int(u.get("level"))]
        if not cands:
            return key, None
        return key, max(cands, key=lambda p: _int(p.get("saved_at")))

    def put(self, u: dict, key: str | None = None) -> str:
        """Merge an update. 'added', 'updated', 'unchanged' or 'older' (every
        section it carries is older than the stored one)."""
        self.migrate()
        taken = None
        if key is None:
            key, taken = self._resolve_key(u)
        old = self.load(key)
        if taken is not None:
            old = taken
        new, applied, older = merge(old, u, key)
        if taken is not None:
            prev = new.setdefault("previous_guids", [])
            if taken.get("guid") and taken["guid"] not in prev:
                prev.append(taken["guid"])
            self._move(taken["key"], key)
        if not applied:
            if taken is not None:
                _write_json(self.path(key), new)
                return "updated"
            return "older" if older else "unchanged"
        if old is None or content_hash(old) != content_hash(new):
            self._append_history(new)
        _write_json(self.path(key), new)
        return "updated" if old else "added"

    # -- sync

    def sync(self, client: Path | None, force: bool = False) -> dict:
        """Merge the addons' saved data into the store. Files unchanged since the
        last sync are skipped unless force."""
        moved = self.migrate()
        files = saved_files(client)
        state_path = self.root / "_sync.json"
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        seen = state.get("files", {})
        rep = {"client": str(client) if client else None, "files": [str(f) for f in files],
               "added": [], "updated": [], "unchanged": 0, "skipped_files": 0, "warnings": [],
               "notes": [f"re-keyed by GUID: {m}" for m in moved]}
        if client and not files:
            rep["warnings"].append(
                f"no {SNAPSHOT_FILE} or {SAVED_FILE} under {Path(client) / 'WTF' / 'Account'}: run "
                f"`scryer characters addon install`, restart the game, type /snapshot on each "
                f"character, then /reload or log out")
        new_state = {}
        for f in files:
            st = f.stat()
            sig = [st.st_size, st.st_mtime_ns]
            new_state[str(f)] = sig
            if not force and seen.get(str(f)) == sig:
                rep["skipped_files"] += 1
                continue
            origin = f"{'snapshot' if f.name.startswith(SNAPSHOT) else 'saved'}:" \
                     f"{f.parent.parent.name}/{f.name}"
            updates = []
            if f.name.startswith(SNAPSHOT):
                snaps, warns = read_snapshots(f)
                rep["warnings"] += warns
                for snap in snaps:
                    try:
                        u, notes = profile_from_snapshot(snap, origin=origin,
                                                         trees_dir=self.trees_dir)
                    except CharacterError as exc:
                        rep["warnings"].append(f"{f.name}: {snap.get('guid')!r}: {exc}")
                        continue
                    rep["notes"] += notes
                    updates.append(u)
            else:
                entries, warns = read_saved(f)
                rep["warnings"] += warns
                for e in entries:
                    try:
                        updates.append(profile_from_export(e["data"], saved_at=e["timestamp"],
                                                           origin=origin))
                    except CharacterError as exc:
                        rep["warnings"].append(f"{f.name}: entry {e['entry_name']!r}: {exc}")
            for u in updates:
                res = self.put(u)
                key = self._key_of(u)
                if res in ("added", "updated"):
                    rep[res].append(key)
                else:
                    rep["unchanged"] += 1
        self.root.mkdir(parents=True, exist_ok=True)
        _write_json(state_path, {"files": new_state, "synced_at": int(time.time())})
        rep["added"] = sorted(set(rep["added"]))
        rep["updated"] = sorted(set(rep["updated"]) - set(rep["added"]))
        rep["notes"] = sorted(set(rep["notes"]))
        return rep

    def _key_of(self, u: dict) -> str:
        key = key_for(u.get("name", ""), u.get("realm", ""), u.get("guid", ""))
        if self.path(key).exists():
            return key
        for p in self.all():
            if u.get("guid") in (p.get("previous_guids") or []):
                return p["key"]
        return key

    # -- lookup

    def find(self, query: str) -> dict:
        """One profile by key, GUID (current or earlier), name, 'name-realm', or a unique name substring."""
        q = (query or "").strip()
        allp = self.all()
        if not allp:
            raise CharacterError("no character profiles yet: run `scryer characters addon install`, "
                                 "then in game type /snapshot on each character and /reload; or "
                                 "paste a WowSimsExporter export with character_import")
        if not q:
            if len(allp) == 1:
                return allp[0]
            raise CharacterError("name a character: " + ", ".join(label(p) for p in allp))
        ql, qs = q.lower(), slug(q)
        for test in (lambda p: p["key"] == qs,
                     lambda p: p.get("guid") == q or q in (p.get("previous_guids") or []),
                     lambda p: p["name"].lower() == ql,
                     lambda p: name_key(p["name"], p["realm"]) == qs):
            hits = [p for p in allp if test(p)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                raise CharacterError(f"{q!r} matches several: " + ", ".join(label(p) for p in hits))
        hits = [p for p in allp if ql in p["name"].lower() or qs in name_key(p["name"], p["realm"])]
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise CharacterError(f"{q!r} matches several: " + ", ".join(label(p) for p in hits))
        raise CharacterError(f"no character matches {q!r}; known: " + ", ".join(label(p) for p in allp))

    # -- import

    def import_text(self, text: str, character: str = "") -> tuple[dict, str, str]:
        """(profile, kind, result) for a pasted export: a character export
        (kind 'character') or a bag export (kind 'bags', stored on `character`)."""
        try:
            d = json.loads(text)
        except ValueError as exc:
            raise CharacterError(f"not JSON: {exc}") from exc
        now = int(time.time())
        if is_character_export(d):
            u = profile_from_export(d, saved_at=now, origin="import")
            res = self.put(u)
            return self.load(self._key_of(u)), "character", res
        if is_bag_export(d):
            p = self.find(character)
            u = {"bags": {"items": bag_items(d), "containers": [], "other": 0},
                 "sections": {"bags": {"saved_at": now, "origin": "import"}}}
            res = self.put(u, key=p["key"])
            return self.load(p["key"]), "bags", res
        raise CharacterError("not a WowSimsExporter export: expected a character export (with "
                             "class) or a bag export (with items)")


def label(p: dict) -> str:
    where = f"{p['realm']}, " if p.get("realm") else ""
    return (f"{p['name']} ({where}{p.get('level')} {p.get('spec') or ''} {p.get('class')}, "
            f"{p['key']})").replace("  ", " ")
