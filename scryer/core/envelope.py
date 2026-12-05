"""The result envelope every tool returns, and the default result caps.

    {"build": ..., "source": ..., "verified": ..., "data": ..., "truncated": true?}

- build: the game build the answer describes, or None when it is not
  build-specific (doctor, module lists).
- source: where the data came from (a file, a database, WTL, a tool).
- verified: the evidence kind, one of EVIDENCE.
- truncated: present, and true, only when a cap cut the result.
- notes / next_step: present only when set. next_step is the action the
  agent must take before continuing (for example after lint).

Caps apply by default; a tool's `full=True` argument lifts them.
"""
from __future__ import annotations

from typing import Any, Iterable, Sequence

# measured: read from data or a live check. source-read: from reading code or
# docs. simulated: computed by a simulation (the sim module), with the noise it
# reports. unverified: none of these; say so in the answer.
EVIDENCE = ("measured", "source-read", "simulated", "unverified")

MAX_ROWS = 100
MAX_FIELD = 300
ELLIPSIS = "…"


def envelope(data: Any, *, source: str, verified: str, build: str | None = None,
             truncated: bool = False, notes: Iterable[str] = (),
             next_step: str | None = None) -> dict:
    if not isinstance(source, str) or not source:
        raise ValueError("source is required")
    if verified not in EVIDENCE:
        raise ValueError(f"verified must be one of {EVIDENCE}, not {verified!r}")
    out: dict = {"build": build, "source": source, "verified": verified, "data": data}
    if truncated:
        out["truncated"] = True
    notes = list(notes)
    if notes:
        out["notes"] = notes
    if next_step:
        out["next_step"] = next_step
    return out


def cap_field(value: Any, limit: int = MAX_FIELD, full: bool = False) -> tuple[Any, bool]:
    """Shorten one string value to `limit` characters. Other types pass through."""
    if full or not isinstance(value, str) or len(value) <= limit:
        return value, False
    return value[: max(limit - 1, 0)] + ELLIPSIS, True


def cap_rows(rows: Sequence, limit: int = MAX_ROWS, full: bool = False) -> tuple[list, bool]:
    """The first `limit` rows, and whether any were dropped."""
    rows = list(rows)
    if full or len(rows) <= limit:
        return rows, False
    return rows[:limit], True


def cap_table(rows: Sequence, *, max_rows: int = MAX_ROWS, max_field: int = MAX_FIELD,
              full: bool = False) -> tuple[list, bool]:
    """Cap row count and every string field of dict or sequence rows."""
    kept, cut = cap_rows(rows, max_rows, full)
    out = []
    for row in kept:
        if isinstance(row, dict):
            new = {}
            for k, v in row.items():
                new[k], c = cap_field(v, max_field, full)
                cut = cut or c
            out.append(new)
        elif isinstance(row, (list, tuple)):
            cells = []
            for v in row:
                v, c = cap_field(v, max_field, full)
                cut = cut or c
                cells.append(v)
            out.append(type(row)(cells) if isinstance(row, tuple) else cells)
        else:
            v, c = cap_field(row, max_field, full)
            cut = cut or c
            out.append(v)
    return out, cut
