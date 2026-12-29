"""The client's combat log files: which exist, their format, their encounters.

The client writes Logs\\WoWCombatLog-MMDDYY_HHMMSS.txt. A line is
`<M/D/YYYY> <h:m:s.ms><UTC offset>  <EVENT>,<fields>`. Files are read as a
stream. Measured on version 22 logs: one file can hold several
COMBAT_LOG_VERSION lines, and a few lines are out of time order, so an
encounter is bounded by its byte offsets and never by comparing times.
localparse.py reads the damage, healing, casts and deaths; combatants() reads
what each player wore at the pull.
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

KNOWN_VERSIONS = (22,)
_MARKS = (b"ENCOUNTER_START,", b"ENCOUNTER_END,", b"COMBAT_LOG_VERSION,", b"SPELL_SUMMON,",
          b"SPELL_CREATE,")


class LogError(Exception):
    pass


@dataclass
class Encounter:
    id: int
    name: str
    difficulty: int
    group_size: int
    map_id: int
    started: datetime
    start: int                          # byte offset of the ENCOUNTER_START line
    ended: datetime | None = None       # None: the log has no ENCOUNTER_END for it
    end: int | None = None              # byte offset just after the ENCOUNTER_END line
    kill: bool | None = None
    duration_ms: int | None = None


@dataclass
class Index:
    path: Path
    version: int
    advanced: bool
    build: str                          # three parts, such as 1.60.1: no build number
    project: int
    size: int                           # bytes read, up to the last complete line
    started: datetime                   # of the first line
    ended: datetime                     # of the last complete line
    encounters: list[Encounter] = field(default_factory=list)
    summons: dict[str, str] = field(default_factory=dict)       # summoned or created GUID -> whose
    headers: list[tuple[int, int, bool]] = field(default_factory=list)  # offset, version, advanced
    bad_marks: int = 0                  # encounter lines that did not parse

    @property
    def known(self) -> bool:
        """Whether this log version's field layout was measured."""
        return self.version in KNOWN_VERSIONS

    def readable(self, start: int, end: int) -> bool:
        """Whether every line between two offsets was written in a measured
        layout: each header holds until the next one."""
        before = [h for h in self.headers if h[0] <= start][-1:]
        inside = [h for h in self.headers if start < h[0] < end]
        return all(v in KNOWN_VERSIONS and advanced for _, v, advanced in before + inside)


def files(client: Path) -> list[Path]:
    """The combat logs in the client folder, newest first. By modification
    time: the names' MMDDYY dates do not sort across years."""
    found = (Path(client) / "Logs").glob("WoWCombatLog*.txt")
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


@lru_cache(maxsize=64)
def _day(date: str, offset: str) -> tuple[int, int, int, timezone]:
    month, day, year = map(int, date.split("/"))
    return year, month, day, timezone(timedelta(hours=float(offset)))


def _time(stamp: str) -> datetime:
    try:
        cut = max(stamp.rfind("-"), stamp.rfind("+"))
        date, clock = stamp[:cut].split(" ")
        year, month, day, zone = _day(date, stamp[cut:])
        hour, minute, second = clock.split(":")
        second, _, part = second.partition(".")
        return datetime(year, month, day, int(hour), int(minute), int(second),
                        int(part.ljust(6, "0")[:6]), zone)
    except ValueError:
        raise LogError(f"unreadable timestamp {stamp!r}") from None


def when(line: bytes) -> datetime:
    """One line's time."""
    stamp, sep, _ = line.partition(b"  ")
    if not sep:
        raise LogError("no timestamp")
    return _time(stamp.decode("utf-8", "replace"))


def split(line: bytes) -> tuple[datetime, list[str]]:
    """One line as (time, [event, fields...])."""
    stamp, sep, rest = line.decode("utf-8", "replace").rstrip("\r\n").partition("  ")
    if not sep:
        raise LogError("no timestamp")
    return _time(stamp), next(csv.reader([rest]))


@dataclass
class Combatant:
    """A player at the pull, from its COMBATANT_INFO line."""
    guid: str
    spec_id: int                            # ChrSpecialization: one per class in Forever
    talents: dict[int, int]                 # TraitNodeEntry ID -> rank
    gear: list[dict]                        # inventory slots 1 to 19: id, enchant, temporary, bonuses
    auras: list[int]                        # spell IDs


# A GUID, or a number with leading zeroes: what JSON cannot read as it stands.
_BARE = re.compile(r"(?<![\w-])(?:0\d+|[\w-]*[A-Za-z][\w-]*)")


def combatant(line: bytes) -> Combatant:
    """One COMBATANT_INFO line: nested lists in () and [], without quotes."""
    rest = line.decode("utf-8", "replace").rstrip("\r\n").partition("COMBATANT_INFO,")[2]
    text = _BARE.sub(r'"\g<0>"', rest.replace("(", "[").replace(")", "]"))
    try:
        f = json.loads(f"[{text}]")
        talents, gear, auras = f[25], f[27], f[28]
        if len(f) != 33 or len(gear) != 19 or len(auras) % 3:
            raise ValueError
        return Combatant(str(f[0]), int(f[24]), {int(entry): int(rank) for _, entry, rank in talents}, [
            {"id": int(item), "enchant": int(ench[0]) if ench else 0, "temporary": int(ench[1]) if ench else 0,
             "bonuses": [int(b) for b in bonuses]} for item, _, ench, bonuses, _ in gear],
            [int(a) for a in auras[1::3]])
    except (IndexError, TypeError, ValueError):
        raise LogError("a COMBATANT_INFO line is not in the format Scryer reads") from None


def combatants(path: Path, start: int, end: int) -> dict[str, Combatant]:
    """The players whose COMBATANT_INFO lies between two byte offsets, by GUID."""
    out = {}
    with Path(path).open("rb") as fh:
        fh.seek(start)
        while fh.tell() < end and (line := fh.readline()):
            if line.startswith(b"COMBATANT_INFO,", line.find(b"  ") + 2):
                c = combatant(line)
                out[c.guid] = c
    return out


@dataclass
class AtPull:
    """What the log's own events show of one player's buffs when a fight began."""
    auras: set[int] = field(default_factory=set)    # spell IDs
    summoned: set[int] = field(default_factory=set)  # summon spells players cast just before or in the fight


_AURAS = (b"SPELL_AURA_APPLIED,", b"SPELL_AURA_REFRESH,", b"SPELL_AURA_REMOVED,")


def at_pull(path: Path, start: int, end: int, guid: str, before: float) -> AtPull:
    """The buffs the player `guid` had at byte offset `start`, read from the
    events up to `end`; COMBATANT_INFO leaves most of them out.

    A buff was up when the events before the pull left it on, or when its first
    event after the pull is a refresh or a removal; it was not when that first
    event is its gain. Summons count from `before` seconds before the pull."""
    out, met, me = AtPull(), set(), guid.encode()
    summons: list[tuple[datetime, int]] = []
    pull: datetime | None = None
    with Path(path).open("rb") as fh:
        at = 0
        for line in fh:
            here, at = at, at + len(line)
            if here >= end or not line.endswith(b"\n"):
                break
            if pull is None and here >= start:
                pull = when(line)
            i = line.find(b"  ") + 2
            if line.startswith(b"SPELL_SUMMON,Player-", i):
                time, f = split(line)
                summons.append((time, int(f[9])))
            if me not in line or not line.startswith(_AURAS, i):
                continue
            _, f = split(line)
            if f[5] != guid or "BUFF" not in f[12:]:
                continue
            spell, gained = int(f[9]), f[0] == "SPELL_AURA_APPLIED"
            if pull is None:
                (out.auras.discard if f[0] == "SPELL_AURA_REMOVED" else out.auras.add)(spell)
            elif spell not in met:
                met.add(spell)
                (out.auras.discard if gained else out.auras.add)(spell)
    if pull is not None:
        out.summoned = {s for time, s in summons if (pull - time).total_seconds() <= before}
    return out


@dataclass(frozen=True)
class Cast:
    at_s: float                             # from the pull; before it negative
    spell: int
    name: str


def casts(path: Path, start: int, end: int, guid: str, before: float) -> list[Cast]:
    """The spells the player `guid` finished casting between two byte offsets, and
    up to `before` seconds before the first, in order. A log also holds casts the
    game makes by itself, such as a trinket's proc."""
    found: list[tuple[datetime, int, str]] = []
    pull: datetime | None = None
    me = b"SPELL_CAST_SUCCESS," + guid.encode() + b","
    with Path(path).open("rb") as fh:
        at = 0
        for line in fh:
            here, at = at, at + len(line)
            if here >= end or not line.endswith(b"\n"):
                break
            if pull is None and here >= start:
                pull = when(line)
            if line.startswith(me, line.find(b"  ") + 2):
                time, f = split(line)
                found.append((time, int(f[9]), f[10]))
    if pull is None:
        return []
    timed = (Cast(round((time - pull).total_seconds(), 2), spell, name) for time, spell, name in found)
    return [c for c in timed if c.at_s >= -before]


def _layout(fields: list[str]) -> tuple[int, bool]:
    """A COMBAT_LOG_VERSION line's version and whether advanced logging is on."""
    h = dict(zip(fields[::2], fields[1::2]))
    return int(h["COMBAT_LOG_VERSION"]), h["ADVANCED_LOG_ENABLED"] == "1"


def _header(path: Path, line: bytes) -> tuple[datetime, list[str]]:
    try:
        at, f = split(line)
    except LogError:
        f = []
    if len(f) < 8 or f[0] != "COMBAT_LOG_VERSION":
        raise LogError(f"{path.name} does not start with a COMBAT_LOG_VERSION line")
    return at, f


def index(path: Path) -> Index:
    """The log's header, encounters and who summoned what, in one pass over the
    file. A last line still being written is left out."""
    path = Path(path)
    with path.open("rb") as fh:
        first = fh.readline()
        begun, f = _header(path, first)
        try:
            h = dict(zip(f[::2], f[1::2]))
            out = Index(path, *_layout(f), h["BUILD_VERSION"], int(h["PROJECT_ID"]), len(first),
                        begun, begun)
        except (KeyError, ValueError):
            raise LogError(f"{path.name}: unknown COMBAT_LOG_VERSION line layout") from None
        out.headers.append((0, out.version, out.advanced))
        current: Encounter | None = None
        last = first
        for line in fh:
            if not line.endswith(b"\n"):
                break
            at, out.size, last = out.size, out.size + len(line), line
            if not line.startswith(_MARKS, line.find(b"  ") + 2):
                continue
            try:
                time, f = split(line)
                if f[0] in ("SPELL_SUMMON", "SPELL_CREATE"):
                    out.summons[f[5]] = f[1]
                elif f[0] == "COMBAT_LOG_VERSION":
                    try:
                        out.headers.append((at, *_layout(f)))
                    except (KeyError, ValueError):
                        out.headers.append((at, 0, False))      # an unknown layout from here on
                elif f[0] == "ENCOUNTER_START":
                    current = Encounter(int(f[1]), f[2], int(f[3]), int(f[4]), int(f[5]), time, at)
                    out.encounters.append(current)
                elif f[0] == "ENCOUNTER_END":
                    if current is not None and current.id == int(f[1]):
                        kill, ms = f[5] == "1", int(f[6])
                        current.kill, current.duration_ms = kill, ms
                        current.ended, current.end = time, out.size
                    current = None
            except (LogError, IndexError, ValueError):
                out.bad_marks += 1
        try:
            out.ended = when(last)
        except LogError:
            pass
    return out
