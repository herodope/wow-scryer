"""Check that lookup output did not change where it must not.

    regress(old_db, new_db, old_script=None, expect=None, official_only=False) -> (counts, shown)

The new side is Scryer's lookup on new_db. The old side is Scryer's lookup on
old_db, or, with old_script, a standalone wowapi.py run from a temporary copy
next to old_db (its known_globals.txt is copied from the script's ../data/).
Old output is passed through REWRITES first: hint wording that was renamed on
purpose.

Cases: a seeded sample of get lookups (full name, bare name, json) drawn from
old_db, plus fixed type/search/event/ns/systems/stats and named checks. Each
case is one of:
  identical     same output and exit code
  key_order     json output whose Blizzard records are equal once parsed
  appended      old output, then only a supplemental block, same exit code
  global_first  bare name with only namespaced Blizzard matches: the new side
                prints an undocumented global first, then the old output
  known_first   a known_globals name whose only matches differ in case
  supp_changed  Blizzard part identical, the supplemental part differs
  supp_only     old side had no exact Blizzard match; new side answers from
                supplemental data (exit 2)
  source_moved  same output once FrameXML provenance is normalized: the url
                (wow-ui-source commit or client build) and file:line of a
                FrameXML record moved, nothing else did
  expected      output mentions a record the --expect diff lists as changed
                (stats and systems count as expected whenever expect is given)
  changed       anything else: a regression to investigate
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from scryer.modules.api import lookup

FIXED = (
    [["type", t] for t in ["SpellInfo", "Item", "AuraData", "ForbiddenAspect", "SecretAspect", "Color", "Tooltip"]]
    + [["type", t, "--json"] for t in ["SpellInfo", "Item"]]
    + [["search", q] for q in ["aura instance id", "spell cooldown", "frame pool", "secret", "housing",
                               "backdrop", "tooltip line", "mixin"]]
    + [["search", "spell cooldown", "--json"]]
    + [["event", e] for e in ["UNIT_SPELLCAST", "COMBAT_LOG", "UNIT_AURA", "PLAYER_ENTERING_WORLD"]]
    + [["ns", n] for n in ["C_Spell", "C_UnitAuras", "C_Secrets", "FrameScript"]]
    + [["systems", s] for s in ["spell", "housing", ""]]
    + [["stats"]]
    # documented globals, bare names that only exist namespaced, undocumented
    # engine globals, handlers, legacy names, known_globals.txt names
    + [["get", n] for n in ["GetSpellInfo", "UnitAura", "C_Spell.GetSpellInfo", "issecretvalue", "CreateFrame",
                            "SetScript", "OnEvent", "Mixin", "UnitName", "UnitClass", "UnitHealth",
                            "GetRaidRosterInfo", "hooksecurefunc", "CreateFramePool", "PlaySound",
                            "InCombatLockdown", "SendMail", "GetClassInfo", "IsInRaid", "UnitIsUnit",
                            "ENABLE_COLORBLIND_MODE", "strtrim", "wipe", "format", "time"]]
)

# Old wording -> current wording, applied to the old side's output.
REWRITES = (
    ('no match. try:  wowapi.py search "<keywords>"   or  wowapi.py ns <C_Namespace>', lookup.NO_MATCH),
    ('no FrameXML match. try:  wowapi.py search "<keywords>"   or  wowapi.py get <name>', lookup.NO_FX_MATCH),
    ("see data/supplemental/PROVENANCE.txt", "see NOTICES.md"),  # known_globals.txt note
)

COUNT_KEYS = ("identical", "key_order", "appended", "global_first", "known_first", "supp_changed",
              "supp_only", "source_moved", "expected", "changed")

# FrameXML provenance: GitHub URL with a commit, or "client <build> <path>:<line>"
RE_FX_URL = re.compile(r"^(  url: )(?:https://github\.com/Gethe/wow-ui-source/blob/\w+/Interface/AddOns/"
                       r"|client \S+ Interface/AddOns/)(\S+?)(?:#L|:)\d+$", re.M)
RE_FX_FILE = re.compile(r"^(  file: \S+?):\d+$", re.M)
RE_FX_JSON = re.compile(r'("source_(?:url|ref)": ")[^"]*(")')


def _fx_normal(text):
    text = RE_FX_URL.sub(r"\1<framexml>/\2", text)
    text = RE_FX_FILE.sub(r"\1", text)
    return RE_FX_JSON.sub(r"\1<framexml>\2", text)


def _rewrite(text):
    for old, new in REWRITES:
        text = text.replace(old, new)
    return text


def _scryer_side(db):
    def run(case, official_only):
        cmd, rest = case[0], case[1:]
        as_json = "--json" in rest
        q = next((x for x in rest if x != "--json"), "")
        r = lookup.run(cmd, q, db, as_json=as_json, official_only=official_only)
        return r.text, r.rc
    return run


def _script_side(tmp, script, db):
    d = Path(tmp) / "old"
    (d / "scripts").mkdir(parents=True)
    (d / "data").mkdir()
    shutil.copyfile(script, d / "scripts" / "wowapi.py")
    shutil.copyfile(db, d / "data" / "api.db")
    kg = Path(script).resolve().parent.parent / "data" / "known_globals.txt"
    if kg.is_file():
        shutil.copyfile(kg, d / "data" / "known_globals.txt")
    target = d / "scripts" / "wowapi.py"

    def run(case, official_only):
        args = list(case) + (["--official-only"] if official_only else [])
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        env.pop("WOWAPI_DB", None)
        p = subprocess.run([sys.executable, str(target)] + args, capture_output=True, env=env)
        if p.returncode == 2 and b"unrecognized arguments" in p.stderr and official_only:
            return run(case, False)  # a script from before --official-only existed
        return p.stdout.decode("utf-8").replace("\r\n", "\n"), p.returncode
    return run


def expected_names(d: dict) -> set:
    """Full names touched by an apidiff.diff result."""
    names = set()
    for key in ("removed", "added"):
        names.update(k.split(":", 1)[1] for k in d.get(key, []))
        names.update(k.split(":")[-1] for k in d.get(key, []))
    for k, v in d.get("moved", {}).items():
        names.add(k.split(":", 1)[1])
        names.update(v)
        names.update(x.split(":")[-1] for x in v)
    names.update(k.split(":", 1)[1] for k in d.get("changed", {}))
    names.update(k.split(":")[-1] for k in d.get("changed", {}))
    return names


def _is_appended(oo, nn, orc, nrc, is_json):
    if orc != nrc:
        return False
    if is_json:
        try:
            a, b = json.loads(oo), json.loads(nn)
        except ValueError:
            return False
        return b[:len(a)] == a and all(x.get("supplemental") for x in b[len(a):])
    if not nn.startswith(oo):
        return False
    tail = nn[len(oo):]
    return tail.lstrip("\n").startswith("-- supplemental") or tail.startswith("supplemental (unofficial")


def _same_json(a, b):
    try:
        strip = lambda t: [x for x in json.loads(t) if not x.get("supplemental")]  # noqa: E731
        return strip(a) == strip(b)
    except ValueError:
        return False


def _blizzard_part(out, is_json):
    if is_json:
        try:
            return json.dumps([x for x in json.loads(out) if not x.get("supplemental")])
        except ValueError:
            return out
    out = out.split("\n-- supplemental (not in Blizzard docs) --")[0]
    return out.split("supplemental (unofficial, not in Blizzard docs):")[0]  # stats block


def regress(old_db, new_db, *, old_script=None, expect: dict | None = None, official_only=False,
            sample=250, seed=7, show=20, ignore_key_order=False):
    random.seed(seed)
    db = sqlite3.connect(f"file:{Path(old_db).as_posix()}?mode=ro", uri=True)
    fulls = [r[0] for r in db.execute("SELECT full FROM api ORDER BY id")]
    names = sorted({r[0] for r in db.execute("SELECT name FROM api")})
    db.close()
    cases = [["get", f] for f in random.sample(fulls, min(sample, len(fulls)))]
    cases += [["get", n] for n in random.sample(names, min(sample // 2, len(names)))]
    cases += [["get", f, "--json"] for f in random.sample(fulls, min(sample // 6, len(fulls)))]
    cases += FIXED
    touched = expected_names(expect) if expect else set()
    word = re.compile(r"[A-Za-z_][\w.:]*")
    sep = "\n-- Blizzard: same name inside a namespace --\n"
    ksep = "\n-- Blizzard: different names, match only case-insensitively --\n"

    tmp = tempfile.mkdtemp(prefix="scryer_regress_")
    try:
        old_run = _script_side(tmp, old_script, old_db) if old_script else _scryer_side(old_db)
        new_run = _scryer_side(new_db)
        counts = {k: 0 for k in COUNT_KEYS}
        shown = []
        for cs in cases:
            oo, orc = old_run(cs, official_only)
            oo = _rewrite(oo)
            nn, nrc = new_run(cs, official_only)
            js = "--json" in cs
            if oo == nn and orc == nrc:
                k = "identical"
            elif ignore_key_order and js and orc == nrc and _same_json(oo, nn):
                k = "key_order"
            elif _is_appended(oo, nn, orc, nrc, js):
                k = "appended"
            elif orc == nrc and sep in nn and _blizzard_part(nn.split(sep, 1)[1], False) == _blizzard_part(oo, False):
                k = "global_first"
            elif orc == nrc and ksep in nn and nn.split(ksep, 1)[1].lstrip("\n") == oo:
                k = "known_first"
            elif orc == nrc and _blizzard_part(oo, js) == _blizzard_part(nn, js):
                k = "supp_changed"
            elif nrc == 2 and (orc == 1 or oo.startswith("!! NO EXACT MATCH")) and "NOT IN BLIZZARD DOCS" in nn:
                k = "supp_only"
            elif orc == nrc and _fx_normal(oo) == _fx_normal(nn):
                k = "source_moved"
            elif touched and (cs[0] in ("stats", "systems") or touched & (set(word.findall(oo)) | set(word.findall(nn)))):
                k = "expected"
            else:
                k = "changed"
                if len(shown) < show:
                    i = next((j for j, (x, y) in enumerate(zip(oo, nn)) if x != y), min(len(oo), len(nn)))
                    shown.append({"case": cs, "rc": [orc, nrc], "at": i,
                                  "old": oo[max(0, i - 60):i + 100], "new": nn[max(0, i - 60):i + 100]})
            counts[k] += 1
        counts["cases"] = len(cases)
        return counts, shown
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
