"""logs_local_parse: damage, healing, casts and deaths from the client's own
combat log, without the API.

What counts was measured against Warcraft Logs' tables of the same pull; see
docs/modules/logs.md, "What is counted". One pass sums each (source, target,
spell) by GUID; owners, names and filters are applied afterwards, because a
pet's owner may show up later than its first hit.
"""
from __future__ import annotations

import mmap
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from scryer.core import winpaths
from scryer.core.envelope import cap_rows, envelope
from scryer.modules.logs import combatlog, reports
from scryer.modules.logs.access import LogsError
from scryer.modules.logs.names import Names
from scryer.modules.logs.tables import one_of

TYPES = ("Summary", "DamageDone", "DamageTaken", "Healing", "Casts", "Deaths")
VIEWS = ("Default", "Ability", "Source", "Target")
ERRORS = (LogsError, combatlog.LogError, OSError)
ROWS = 40
TOP = 5
DEATH_WINDOW = timedelta(seconds=10)
SPIRIT = timedelta(seconds=15.5)    # a priest's death line can come this late, or a second time
SHIELD_LINE = timedelta(seconds=0.3)     # a SPELL_ABSORBED line comes this close before its hit
BAD_SHARE = 0.01            # more unreadable lines than this: no numbers

# Event -> where its amount starts and how many fields it has (version 22).
DAMAGE = {"SWING_DAMAGE_LANDED": (28, 38), "ENVIRONMENTAL_DAMAGE": (29, 39),
          **dict.fromkeys(("SPELL_DAMAGE", "SPELL_PERIODIC_DAMAGE", "RANGE_DAMAGE", "DAMAGE_SHIELD",
                           "DAMAGE_SPLIT"), (31, 42))}
HEAL = {"SPELL_HEAL": 36, "SPELL_PERIODIC_HEAL": 36}
MISS = {"SWING_MISSED": 9, "SPELL_MISSED": 12, "SPELL_PERIODIC_MISSED": 12, "RANGE_MISSED": 12,
        "DAMAGE_SHIELD_MISSED": 12}     # where the kind of miss is
FRIENDLY, NPC_CONTROL = 0x10, 0x200     # unit flags: reaction, controller
MELEE = 1                               # the site's ID for melee swings
NOBODY = "0000000000000000"


def is_player(guid: str) -> bool:
    return guid.startswith("Player-")


def ours(guid: str, flags: str) -> bool:
    """Whether a unit is on the raid's side. A charmed player or pet is hostile
    and run by an NPC; it stays on the raid's side."""
    f = int(flags, 16)
    return bool(f & FRIENDLY) or bool(f & NPC_CONTROL) and guid.startswith(("Player-", "Pet-"))


def display(guid: str, name: str) -> str:
    """The name as Warcraft Logs shows it: `Ann-Lee-Realm-US` is Ann Lee."""
    if is_player(guid) and name.count("-") >= 2:
        name = name.rsplit("-", 2)[0]
    return name.replace("-", " ") if is_player(guid) else name


def npc_id(guid: str) -> int | None:
    parts = guid.split("-")
    return int(parts[5]) if parts[0] in ("Creature", "Vehicle") and len(parts) > 6 else None


@dataclass
class Hit:
    at: datetime
    spell: int | str
    source: str
    amount: int
    overkill: int = 0
    heal: bool = False


@dataclass
class Death:
    guid: str
    fight: int | None
    at_s: float
    at: datetime
    recent: list[Hit]


class Tally:
    """The sums of the lines given to `read`."""

    def __init__(self, summons: dict[str, str]):
        self.names: dict[str, str] = {}
        self.spells: dict[int | str, str] = {MELEE: "Melee"}    # environmental damage: by its name
        self.owners = dict(summons)
        self.cells: dict[tuple, Counter] = defaultdict(Counter)     # (what, source, target, spell)
        self.deaths: list[Death] = []
        self.feigned = self.repeated = 0
        self.died: dict[str, datetime] = {}
        self.charmed = 0                        # damage of the raid to its own charmed players
        self.shields: dict[tuple, datetime] = {}        # (attacker, target, attack) -> last SPELL_ABSORBED
        self.fight: tuple[int | None, datetime | None] = (None, None)   # being read, when it began
        self.recent: dict[str, deque[Hit]] = defaultdict(deque)
        self.lines = 0
        self.unread: Counter = Counter()        # counted events with a layout that was not measured
        self.unknown: Counter = Counter()       # damage or healing events this parser does not count
        self._on = {**dict.fromkeys(DAMAGE, self._damage), **dict.fromkeys(HEAL, self._heal),
                    **dict.fromkeys(MISS, self._miss), "SPELL_ABSORBED": self._absorbed,
                    "SPELL_CAST_SUCCESS": self._cast, "UNIT_DIED": self._died,
                    "SWING_DAMAGE": self._swing, "SPELL_SUMMON": self._summon,
                    "SPELL_CREATE": self._summon}
        self._names = {k.encode(): k for k in self._on}

    def read(self, line: bytes) -> None:
        start = line.find(b"  ") + 2
        raw = line[start:line.find(b",", start)]
        event = self._names.get(raw)
        if event is None:
            if raw.endswith((b"_DAMAGE", b"_HEAL", b"_DAMAGE_SUPPORT", b"_HEAL_SUPPORT")):
                self.unknown[raw.decode("utf-8", "replace")] += 1
            return
        self.lines += 1
        try:
            at, f = combatlog.split(line)
            self._on[event](f, at)
        except (combatlog.LogError, IndexError, ValueError):
            self.unread[event] += 1

    # Each handler reads all its fields before it adds anything, so that a
    # line that does not parse adds nothing.

    def _units(self, f: list[str]) -> None:
        for i in (1, 5):
            if f[i] != NOBODY:
                self.names[f[i]] = f[i + 1]

    def _owner(self, f: list[str], i: int) -> None:
        """The unit info block at field i names its unit and that unit's owner."""
        if f[i] != NOBODY and f[i + 1].strip("0"):
            self.owners[f[i]] = f[i + 1]

    def _spell(self, f: list[str], i: int = 9) -> int:
        self.spells[int(f[i])] = f[i + 1]
        return int(f[i])

    def _sides(self, f: list[str]) -> tuple[bool, bool]:
        return ours(f[1], f[3]), ours(f[5], f[7])

    def _what(self, f: list[str]) -> list[str]:
        """Which sums a hit or miss belongs to."""
        source, target = self._sides(f)
        return (["done"] if source and not target else []) + (["taken"] if target and is_player(f[5]) else [])

    def _remember(self, guid: str, hit: Hit) -> None:
        if is_player(guid):
            row = self.recent[guid]
            row.append(hit)
            while row and hit.at - row[0].at > SPIRIT + DEATH_WINDOW:
                row.popleft()

    def _swing(self, f: list[str], at: datetime) -> None:
        """SWING_DAMAGE repeats a SWING_DAMAGE_LANDED hit; only it tells whose
        pet the attacker is."""
        if len(f) != 38:
            raise ValueError("layout")
        self._units(f)
        self._owner(f, 9)

    def _summon(self, f: list[str], at: datetime) -> None:
        if len(f) != 12:
            raise ValueError("layout")
        self._units(f)
        self.owners[f[5]] = f[1]

    def _damage(self, f: list[str], at: datetime) -> None:
        i, size = DAMAGE[f[0]]
        if len(f) != size:
            raise ValueError("layout")
        amount, overkill, crit = int(f[i]), max(int(f[i + 2]), 0), f[i + 7] == "1"
        absorbed = int(f[i + 6])
        what = self._what(f)
        if f[0] == "SWING_DAMAGE_LANDED":
            spell = MELEE
        elif f[0] == "ENVIRONMENTAL_DAMAGE":        # Falling, Fire, ...: no spell
            spell = f"{f[28]} (environment)"
            self.spells[spell] = spell
        else:
            spell = self._spell(f)
        self._units(f)
        self._owner(f, 9 if i < 31 else 12)
        kind = "tick" if f[0] == "SPELL_PERIODIC_DAMAGE" else "hit"
        if absorbed:                    # a shield has its own line; Soul Link's share is only here
            line = self.shields.get((f[1], f[5], MELEE if isinstance(spell, str) else spell))
            if line and at - line <= SHIELD_LINE:
                absorbed = 0
        if "taken" in what and not int(f[7], 16) & FRIENDLY and ours(f[1], f[3]):
            self.charmed += amount
        for w in what:
            c = self.cells[w, f[1], f[5], spell]
            c["total"] += amount - overkill if w == "done" else amount + absorbed
            if w == "taken":
                c["absorbed"] += absorbed
            c[f"{kind}s"] += 1
            c["tick_crits" if kind == "tick" else "crits"] += crit
        if what:
            self._remember(f[5], Hit(at, spell, f[1], amount, overkill))

    def _heal(self, f: list[str], at: datetime) -> None:
        if len(f) != HEAL[f[0]]:
            raise ValueError("layout")
        amount, over, crit = int(f[31]) - int(f[33]), int(f[33]), f[35] == "1"
        source, target = self._sides(f)
        spell = self._spell(f)
        self._units(f)
        self._owner(f, 12)
        if not (source and target):
            return
        c = self.cells["healing", f[1], f[5], spell]
        kind = "tick" if f[0] == "SPELL_PERIODIC_HEAL" else "hit"
        c["total"] += amount
        c["overheal"] += over
        c[f"{kind}s"] += 1
        c["tick_crits" if kind == "tick" else "crits"] += crit
        self._remember(f[5], Hit(at, spell, f[1], amount, heal=True))

    def _miss(self, f: list[str], at: datetime) -> None:
        kind = f[MISS[f[0]]]
        if not re.fullmatch(r"[A-Z]+", kind):
            raise ValueError("layout")
        what = self._what(f)
        spell = MELEE if f[0] == "SWING_MISSED" else self._spell(f)
        self._units(f)
        for w in what:
            c = self.cells[w, f[1], f[5], spell]
            if kind == "BLOCK":                 # the site counts a fully blocked swing as a hit
                c["hits"] += 1
            elif kind == "ABSORB":              # its amount is in a SPELL_ABSORBED line
                c["fully_absorbed"] += 1
            else:
                c["misses"] += 1
                c["miss_kinds", kind] += 1

    def _absorbed(self, f: list[str], at: datetime) -> None:
        """An absorbed (part of a) hit: attacker, target, the attack's spell
        unless it was a swing, then the shield's caster, spell and amount."""
        if len(f) not in (19, 22):
            raise ValueError("layout")
        i = 9 if len(f) == 19 else 12
        amount = int(f[-3])
        what = self._what(f)
        shielded = ours(f[i], f[i + 2]) and ours(f[5], f[7])
        attack = MELEE if i == 9 else self._spell(f)
        shield = self._spell(f, i + 4)
        self._units(f)
        self.names[f[i]] = f[i + 1]
        self.shields[f[1], f[5], attack] = at
        if "taken" in what:
            c = self.cells["taken", f[1], f[5], attack]
            c["total"] += amount
            c["absorbed"] += amount
        if "done" in what:                      # not part of the total: not measured
            self.cells["done", f[1], f[5], attack]["absorbed_by_target"] += amount
        if shielded:
            c = self.cells["healing", f[i], f[5], shield]
            c["total"] += amount
            c["absorbed"] += amount

    def _cast(self, f: list[str], at: datetime) -> None:
        if len(f) != 31:
            raise ValueError("layout")
        spell, mine = self._spell(f), ours(f[1], f[3])
        self._units(f)
        self._owner(f, 12)
        if mine and is_player(f[1]):
            self.cells["casts", f[1], f[5], spell]["total"] += 1

    def _died(self, f: list[str], at: datetime) -> None:
        if len(f) != 10 or f[9] not in ("0", "1"):
            raise ValueError("layout")
        self._units(f)
        if not is_player(f[5]) or not ours(f[5], f[7]):
            return
        if f[9] == "1":                         # a feigned death
            self.feigned += 1
            return
        recent = self.recent.pop(f[5], ())
        hits = [h for h in recent if not h.heal and at - h.at <= SPIRIT]
        before, self.died[f[5]] = self.died.get(f[5]), at
        if not hits and before and at - before <= SPIRIT:
            self.repeated += 1
            return
        fatal = [h.at for h in hits if h.overkill]
        if fatal and all(h.at <= fatal[-1] for h in hits):      # died then; the line came late
            at = fatal[-1]
        recent = [h for h in recent if timedelta(0) <= at - h.at <= DEATH_WINDOW]
        fight, began = self.fight
        self.deaths.append(Death(f[5], fight, round((at - began).total_seconds(), 1), at, recent))

    # --- who is who

    def owner(self, guid: str) -> str:
        seen = set()
        while guid in self.owners and guid not in seen:
            seen.add(guid)
            guid = self.owners[guid]
        return guid

    def name(self, guid: str) -> str:
        if guid == NOBODY:
            return "Environment"
        return display(guid, self.names[guid]) if guid in self.names else guid


# --- which log, which part of it --------------------------------------------------


def client_dir(cfg) -> Path | None:
    folder = cfg.client or winpaths.detect_client()
    return Path(folder) if folder else None


def pick_log(client: Path | None, text: str) -> Path:
    """The newest log, the one whose name holds `text`, or a path to one."""
    text = text.strip().strip('"')
    if "\\" in text or "/" in text:
        path = Path(text)
        if text.startswith(("\\\\", "//")) or not re.fullmatch(r"(?i)WoWCombatLog.*\.txt", path.name):
            raise LogsError("a path must name a WoWCombatLog*.txt file on this computer")
        if not path.is_file():
            raise LogsError(f"there is no file {path.name} at that path")
        return path
    have = combatlog.files(client) if client else []
    if not have:
        raise LogsError("no combat log found" if client else "no WoW Forever client found",
                        "The game writes one after /combatlog; `client` in scryer.toml names the client "
                        "folder. Or pass log= as the path of a WoWCombatLog*.txt file.")
    hits = [p for p in have if text.casefold() in p.name.casefold()]
    if len(hits) == 1 or hits and not text:
        return hits[0]
    raise LogsError(f"{len(hits) or 'no'} logs match {text!r}", "Pass log= as one of these names.",
                    logs=[p.name for p in (hits or have)[:20]])


@dataclass
class Part:
    """What to read: byte ranges with their fight, or a time range."""
    spans: list[tuple[int, int, int | None, datetime]]      # start, end, fight, when it began
    seconds: float | None                                   # None: a rate would mean nothing
    fights: list[dict] = field(default_factory=list)
    window: tuple[datetime, datetime] | None = None


def fight_list(ix: combatlog.Index) -> list[dict]:
    """The log's encounters in the form reports.pick_fights reads. An encounter
    without an end runs to the next one, or to the end of the log."""
    out = []
    for n, e in enumerate(ix.encounters, 1):
        after = ix.encounters[n] if n < len(ix.encounters) else None
        ended = e.ended or (after.started if after else ix.ended)
        ms = e.duration_ms if e.duration_ms is not None else (ended - e.started).total_seconds() * 1000
        out.append({"id": n, "name": e.name, "encounterID": e.id, "kill": e.kill, "difficulty": e.difficulty,
                    "size": e.group_size, "started": e.started, "ms": ms, "unfinished": e.end is None,
                    "span": (e.start, e.end or (after.start if after else ix.size))})
    return out


def time_window(ix: combatlog.Index, text: str) -> tuple[datetime, datetime]:
    """'21:38-21:43:30' in the log's own clock: the first such range that the
    log reaches."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d\d)(?::(\d\d))?\s*-\s*(\d{1,2}):(\d\d)(?::(\d\d))?\s*", text)
    try:
        if not m:
            raise ValueError
        h1, m1, s1, h2, m2, s2 = (int(x or 0) for x in m.groups())
        a = ix.started.replace(hour=h1, minute=m1, second=s1, microsecond=0)
        b = ix.started.replace(hour=h2, minute=m2, second=s2, microsecond=0)
    except ValueError:
        raise LogsError(f"time must be a range such as 21:38-21:43 or 21:38:10-21:39:00, not {text!r}") from None
    if b <= a:
        b += timedelta(days=1)
    if b - timedelta(days=1) > ix.started:      # past midnight: yesterday's range still runs
        a, b = a - timedelta(days=1), b - timedelta(days=1)
    if b <= ix.started:
        a, b = a + timedelta(days=1), b + timedelta(days=1)
    if a > ix.ended:
        raise LogsError(f"the log holds nothing at {text}: it runs from {ix.started:%m/%d %H:%M:%S} "
                        f"to {ix.ended:%m/%d %H:%M:%S}")
    return a, b


def pick_part(ix: combatlog.Index, fights: str, time: str) -> Part:
    if fights.strip() and time.strip():
        raise LogsError("pass fights= or time=, not both")
    if time.strip():
        a, b = time_window(ix, time)
        return Part([(0, ix.size, None, a)], (b - a).total_seconds(), window=(a, b))
    if fights.strip().lower() == "all":
        return Part([(0, ix.size, None, ix.started)], None)
    chosen = reports.pick_fights({"fights": fight_list(ix)}, fights, where="log")
    return Part([(*f["span"], f["id"], f["started"]) for f in chosen],
                sum(f["ms"] for f in chosen) / 1000, chosen)


def name_owners(path: Path, t: Tally) -> None:
    """Names the owners who do nothing themselves in the part that was read,
    from the rest of the log."""
    missing = {t.owner(g) for key in t.cells for g in key[1:3]} - set(t.names) - {NOBODY}
    if missing:
        with path.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as data:
            for guid in missing:
                m = re.search(re.escape(guid.encode()) + rb',"([^"]+)"', data)
                if m:
                    t.names[guid] = m[1].decode("utf-8", "replace")


def tally(ix: combatlog.Index, part: Part) -> Tally:
    out = Tally(ix.summons)
    with ix.path.open("rb") as fh:
        for start, end, fight, began in part.spans:
            if not ix.readable(start, end):
                raise LogsError("this part of the log was written in a format Scryer has not measured, or "
                                "with advanced combat logging off; its numbers are not shown",
                                "Advanced Combat Logging is in the game's Options > System > Network.")
            out.recent.clear()
            out.died.clear()
            out.fight = fight, began
            fh.seek(start)
            at = start
            while at < end:
                line = fh.readline()
                if not line:
                    break
                at += len(line)
                if part.window:
                    try:
                        if not part.window[0] <= combatlog.when(line) < part.window[1]:
                            continue
                    except combatlog.LogError:
                        continue
                out.read(line)
    if sum(out.unread.values()) > BAD_SHARE * max(out.lines, 1):
        raise LogsError("the log's lines are not in the format Scryer reads; its numbers are not shown",
                        unread_lines=dict(out.unread))
    name_owners(ix.path, out)
    return out


# --- rows -------------------------------------------------------------------------


WHAT = {"DamageDone": "done", "DamageTaken": "taken", "Healing": "healing", "Casts": "casts"}


class View:
    """Filters and groups a tally's sums."""

    def __init__(self, t: Tally, names: Names, seconds: float | None):
        self.t, self.names, self.seconds = t, names, seconds

    def _units(self, text: str) -> set[str]:
        """The GUIDs `text` names: a unit's name or NPC ID, and all it owns."""
        text = text.strip()
        plain = text.casefold().replace("-", " ")
        everyone = {g for key in self.t.cells for g in key[1:3]}
        everyone |= {self.t.owner(g) for g in everyone}
        hits = {g for g in everyone
                if plain in (self.t.name(g).casefold().replace("-", " "),
                             self.t.names.get(g, "").casefold().replace("-", " "))
                or text == str(npc_id(g))}
        if not hits:
            near = sorted({self.t.name(g) for g in everyone if plain and plain in self.t.name(g).casefold()})
            players = sorted({self.t.name(g) for g in everyone if is_player(g)})
            raise LogsError(f"nobody in this part of the log is named {text!r}",
                            "Use a name or NPC ID from an answer without filters; do not guess one.",
                            similar=near[:10], players=players[:40])
        return hits | {g for g in everyone if self.t.owner(g) in hits}

    def _spells(self, text: str) -> set[int | str]:
        text = text.strip()
        hits = {i for i, n in self.t.spells.items() if text == str(i) or text.casefold() == n.casefold()}
        if not hits:
            near = sorted({n for n in self.t.spells.values() if text.casefold() in n.casefold()})
            raise LogsError(f"no spell in this part of the log is named {text!r}",
                            "Use a name or ID from an answer without filters; do not guess one.",
                            similar=near[:10])
        return hits

    def cells(self, what: str, source: str = "", target: str = "", ability: str = "") -> list[tuple]:
        s = self._units(source) if source else None
        t = self._units(target) if target else None
        a = self._spells(ability) if ability else None
        return [(k, c) for k, c in self.t.cells.items()
                if k[0] == what and (s is None or k[1] in s) and (t is None or k[2] in t)
                and (a is None or k[3] in a)]

    def spell(self, ident: int | str) -> dict:
        if isinstance(ident, str):
            return {"name": ident}
        name = self.t.spells[ident]
        return {"name": name, "spell_id": ident, **self.names.label("spell", ident, name)}

    def unit(self, guid: str) -> dict:
        kind = "Player" if is_player(guid) else "NPC" if npc_id(guid) else guid.partition("-")[0]
        return {"name": self.t.name(guid), "type": None if guid == NOBODY else kind, "npc_id": npc_id(guid)}

    def side(self, what: str, key: tuple, i: int):
        """The unit a cell's side counts for: a pet's owner where it acts, the
        unit itself where it is hit. NPCs of one kind count together."""
        guid = self.t.owner(key[i]) if i == 1 and what != "taken" else key[i]
        return npc_id(guid) or guid

    def rows(self, what: str, by: str, cells: list[tuple], fixed: tuple[str, ...] = ()) -> list[dict]:
        """by: ability, source or target. `fixed`: the sides a filter already names."""
        groups: dict = defaultdict(Counter)
        who: dict = {}
        parts: dict = {"abilities": defaultdict(Counter), "sources": defaultdict(Counter),
                       "targets": defaultdict(Counter)}
        for key, c in cells:
            src, dst = self.side(what, key, 1), self.side(what, key, 2)
            pet = self.t.name(key[1]) if what != "taken" and self.t.owner(key[1]) != key[1] else None
            g = {"ability": (key[3], pet), "source": src, "target": dst}[by]
            groups[g].update(c)
            who.setdefault(src, self.t.owner(key[1]) if what != "taken" else key[1])
            who.setdefault(dst, key[2])
            for name, part in (("abilities", key[3]), ("sources", src), ("targets", dst)):
                parts[name][g][part] += c["total"]
        whole = sum(c["total"] for c in groups.values())
        casts = Counter()
        if by == "ability" and what in ("done", "healing"):
            sources = {self.t.owner(k[1]) for k, _ in cells}
            for k, c in self.t.cells.items():
                if k[0] == "casts" and k[1] in sources:
                    casts[k[3]] += c["total"]
        out = []
        for g, c in sorted(groups.items(), key=lambda kv: -kv[1]["total"]):
            row = {**self.spell(g[0]), "pet": g[1]} if by == "ability" else self.unit(who[g])
            row |= self.amount(what, c["total"], whole)
            row |= {k: c[k] for k in ("absorbed", "absorbed_by_target", "overheal")}
            if by == "ability":
                row |= {k: c[k] for k in ("hits", "crits", "ticks", "tick_crits", "misses", "fully_absorbed")}
                row["miss_kinds"] = {k[1].lower(): v for k, v in c.items() if isinstance(k, tuple)}
                row["casts"] = casts[g[0]] if g[1] is None else 0
            for name, part in parts.items():
                if name != {"ability": "abilities", "source": "sources", "target": "targets"}[by] \
                        and name not in fixed:
                    top = [(p, n) for p, n in part[g].most_common(TOP) if n]
                    row[f"top_{name}"] = [
                        {**(self.spell(p) if name == "abilities" else {"name": self.t.name(who[p])}), "total": n}
                        for p, n in top]
            out.append({k: v for k, v in row.items() if v not in (None, 0, {}, []) or k == "total"})
        return out

    def amount(self, what: str, total: int, whole: int) -> dict:
        out = {"total": total}
        if what != "casts" and self.seconds:
            out["per_second"] = round(total / self.seconds, 1)
        if whole:
            out["share_pct"] = round(100 * total / whole, 1)
        return out

    def deaths(self) -> list[dict]:
        out = []
        for d in self.t.deaths:
            hits = [h for h in d.recent if not h.heal]
            blow = next((h for h in reversed(hits) if h.overkill), hits[-1] if hits else None)
            row = {"name": self.t.name(d.guid), "fight": d.fight, "at_s": d.at_s,
                   "clock": f"{d.at:%H:%M:%S}",
                   "killing_blow": None if blow is None else {
                       **self.spell(blow.spell), "source": self.t.name(blow.source),
                       "amount": blow.amount, "overkill": blow.overkill},
                   "damage_last_10s": sum(h.amount for h in hits),
                   "healing_last_10s": sum(h.amount for h in d.recent if h.heal),
                   "last_hits": [{"before_s": round((d.at - h.at).total_seconds(), 1),
                                  "name": self.t.spells[h.spell], "source": self.t.name(h.source),
                                  "amount": h.amount} for h in hits[-TOP:]]}
            out.append({k: v for k, v in row.items() if v is not None})
        return out

    def summary(self) -> list[dict]:
        """One row per player, pets with their owner."""
        sums: dict[str, Counter] = defaultdict(Counter)
        for key, c in self.t.cells.items():
            guid = key[2] if key[0] == "taken" else self.t.owner(key[1])
            sums[guid][key[0]] += c["total"]
        for d in self.t.deaths:
            sums[d.guid]["deaths"] += 1
        out = []
        for guid, c in sorted(sums.items(), key=lambda kv: -kv[1]["done"]):
            if not any(c.values()):
                continue
            row = {**self.unit(guid), "damage_done": c["done"], "healing": c["healing"],
                   "damage_taken": c["taken"], "casts": c["casts"], "deaths": c["deaths"]}
            if self.seconds:
                row |= {"dps": round(c["done"] / self.seconds, 1), "hps": round(c["healing"] / self.seconds, 1)}
            out.append({k: v for k, v in row.items() if v is not None})
        return out


# --- the tool ---------------------------------------------------------------------


def fight_row(f: dict, names: Names) -> dict:
    row = {"id": f["id"], "name": f["name"], "encounter_id": f["encounterID"],
           **names.label("encounter", f["encounterID"], f["name"]), "kill": f["kill"],
           "started": f"{f['started']:%Y-%m-%d %H:%M:%S}", "duration_s": round(f["ms"] / 1000, 1),
           "difficulty": f["difficulty"], "size": f["size"]}
    return row | ({"unfinished": True} if f["unfinished"] else {})


FIGHT_IDS = ("fight IDs count this log's boss attempts; a Warcraft Logs report of the same raid numbers its fights "
             "differently: match them by encounter_id and start time")


def logs_local_parse(cfg, log: str = "", fights: str = "", type_: str = "Summary", view: str = "Default",
                     source: str = "", target: str = "", ability: str = "", time: str = "",
                     full: bool = False) -> dict:
    where = "the client's combat log"
    try:
        kind, view = one_of("type", type_, TYPES), one_of("view", view, VIEWS)
        client = client_dir(cfg)
        path = pick_log(client, log)
        where = f"combat log {path.name}"
        ix = combatlog.index(path)
        names = Names(cfg, "log")
        data = {"log": path.name, "log_started": f"{ix.started:%Y-%m-%d %H:%M:%S}",
                "log_ended": f"{ix.ended:%Y-%m-%d %H:%M:%S}", "client_version": ix.build}
        if not fights.strip() and not time.strip():
            with names:
                rows, cut = cap_rows([fight_row(f, names) for f in fight_list(ix)], full=full)
            data |= {"fights": rows, "newest_logs": [
                p.name for p in (combatlog.files(client) if client else [])[:10]]}
            return envelope(data, source=where, verified="measured", truncated=cut, notes=[FIGHT_IDS, names.note()],
                            next_step="Call it again with fights= (an ID, kills, wipes, encounters, last, or all "
                                      "for the whole log) or time=, such as 21:38-21:43, for the numbers.")
        part = pick_part(ix, fights, time)
        t = tally(ix, part)
        with names:
            v = View(t, names, part.seconds)
            if kind in ("Summary", "Deaths") and (source or target or ability or view != "Default"):
                raise LogsError(f"type={kind} takes no view or filter")
            if kind == "Summary":
                rows = v.summary()
                totals = {k: sum(r[k] for r in rows) for k in
                          ("damage_done", "healing", "damage_taken", "casts", "deaths")}
            elif kind == "Deaths":
                rows = v.deaths()
                totals = {"deaths": len(rows)}
            else:
                what = WHAT[kind]
                actor, chosen = ("target", target) if what == "taken" else ("source", source)
                by = view.lower() if view != "Default" else "ability" if chosen else actor
                fixed = tuple(k for k, x in (("sources", source), ("targets", target), ("abilities", ability)) if x)
                rows = v.rows(what, by, v.cells(what, source, target, ability), fixed)
                totals = {"total": sum(r["total"] for r in rows)}
            data["fights"] = [fight_row(f, names) for f in part.fights]
    except ERRORS as exc:
        extra = exc.data if isinstance(exc, LogsError) else {}
        text = f"the log cannot be read: {exc.strerror}" if isinstance(exc, OSError) else str(exc)
        return envelope({"error": text, **extra}, source=where, verified="unverified",
                        next_step=exc.next_step if isinstance(exc, LogsError) else None)
    if part.window:
        del data["fights"]
        data["window"] = [f"{x:%Y-%m-%d %H:%M:%S}" for x in part.window]
    elif not part.fights:
        data["fights"] = "all"
    data |= {"type": kind, "view": view, "time_s": None if part.seconds is None else round(part.seconds, 1),
             "filters": {k: x for k, x in (("source", source), ("target", target), ("ability", ability)) if x},
             "totals": totals}
    shown, cut = cap_rows(rows, ROWS, full)
    if cut:
        data["rows_in_all"] = len(rows)
    data["rows"] = shown
    return envelope(data, source=where, verified="measured", truncated=cut, notes=[names.note(), *notes(t, kind)])


def notes(t: Tally, kind: str) -> list[str]:
    out = []
    if t.unread:
        out.append(f"{sum(t.unread.values())} lines could not be read and are left out: {dict(t.unread)}")
    if t.unknown:
        out.append(f"events this parser does not count: {dict(t.unknown)}")
    if t.feigned and kind in ("Summary", "Deaths"):
        out.append(f"{t.feigned} feigned death(s) not counted")
    if t.repeated and kind in ("Summary", "Deaths"):
        out.append(f"{t.repeated} second death line(s) of one death not counted (the log writes some priests' deaths twice)")
    if t.charmed and kind in ("Summary", "DamageDone", "DamageTaken"):
        out.append(f"{t.charmed} damage hit charmed raid members: it is in damage taken, not in damage done. "
                   "Warcraft Logs counts it as damage done for some charm effects, so its totals can differ")
    if kind in ("Summary", "DamageDone") and any(c["absorbed_by_target"] for c in t.cells.values()):
        out.append("damage that enemies' shields absorbed (absorbed_by_target) is not in the totals; whether "
                   "Warcraft Logs counts it was not measured")
    return out
