"""The client's combat log files: which exist, their format, their encounters.

The client writes Logs\\WoWCombatLog-MMDDYY_HHMMSS.txt. A line is
`<M/D/YYYY> <h:m:s.ms><UTC offset>  <EVENT>,<fields>`. Files are read as a
stream. Measured on version 22 logs: one file can hold several
COMBAT_LOG_VERSION lines, and a few lines are out of time order, so an
encounter is bounded by its byte offsets and never by comparing times.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

KNOWN_VERSIONS = (22,)
_MARKS = (b"ENCOUNTER_START,", b"ENCOUNTER_END,", b"COMBAT_LOG_VERSION,")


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
    encounters: list[Encounter] = field(default_factory=list)
    bad_marks: int = 0                  # encounter lines that did not parse

    @property
    def known(self) -> bool:
        """Whether this log version's field layout was measured."""
        return self.version in KNOWN_VERSIONS


def files(client: Path) -> list[Path]:
    """The combat logs in the client folder, newest first. By modification
    time: the names' MMDDYY dates do not sort across years."""
    found = (Path(client) / "Logs").glob("WoWCombatLog*.txt")
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def split(line: bytes) -> tuple[datetime, list[str]]:
    """One line as (time, [event, fields...])."""
    stamp, sep, rest = line.decode("utf-8", "replace").rstrip("\r\n").partition("  ")
    if not sep:
        raise LogError("no timestamp")
    try:
        cut = max(stamp.rfind("-"), stamp.rfind("+"))
        zone = timezone(timedelta(hours=float(stamp[cut:])))
        when = datetime.strptime(stamp[:cut], "%m/%d/%Y %H:%M:%S.%f").replace(tzinfo=zone)
    except ValueError:
        raise LogError(f"unreadable timestamp {stamp!r}") from None
    return when, next(csv.reader([rest]))


def _header(path: Path, line: bytes) -> dict[str, str]:
    try:
        _, f = split(line)
    except LogError:
        f = []
    if len(f) < 8 or f[0] != "COMBAT_LOG_VERSION":
        raise LogError(f"{path.name} does not start with a COMBAT_LOG_VERSION line")
    return dict(zip(f[::2], f[1::2]))


def index(path: Path) -> Index:
    """The log's header and encounters, in one pass over the file. A last line
    still being written is left out."""
    path = Path(path)
    with path.open("rb") as fh:
        first = fh.readline()
        h = _header(path, first)
        try:
            out = Index(path, int(h["COMBAT_LOG_VERSION"]), h["ADVANCED_LOG_ENABLED"] == "1",
                        h["BUILD_VERSION"], int(h["PROJECT_ID"]), len(first))
        except (KeyError, ValueError):
            raise LogError(f"{path.name}: unknown COMBAT_LOG_VERSION line layout") from None
        current: Encounter | None = None
        for line in fh:
            if not line.endswith(b"\n"):
                break
            at, out.size = out.size, out.size + len(line)
            if not line.startswith(_MARKS, line.find(b"  ") + 2):
                continue
            try:
                when, f = split(line)
                if f[0] == "ENCOUNTER_START":
                    current = Encounter(int(f[1]), f[2], int(f[3]), int(f[4]), int(f[5]), when, at)
                    out.encounters.append(current)
                elif f[0] == "ENCOUNTER_END":
                    if current is not None and current.id == int(f[1]):
                        kill, ms = f[5] == "1", int(f[6])
                        current.kill, current.duration_ms = kill, ms
                        current.ended, current.end = when, out.size
                    current = None
            except (LogError, IndexError, ValueError):
                out.bad_marks += 1
    return out
