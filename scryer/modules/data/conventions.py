"""The query rules: scryer/modules/data/references/query-rules.md.

One source per topic: data_schema conventions= and data_query's inline rules
both read that file. Its sections are addressed by id:

    prefixes        ## The three prefixes
    join:<name>     ### <Name> under ## Join paths (spells, items, lighting, ...)
    rule<N>         ### <N>. ... under ## Rules
    before          ## Before answering

Each rule there was derived from a measurement where ignoring it produced a
confident wrong answer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parent / "references" / "query-rules.md"

_cache: dict[str, tuple[float, dict]] = {}


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    text: str


def _sections(text: str) -> dict[str, Section]:
    out: dict[str, Section] = {}
    h2 = None
    cur_id, cur_title, buf = None, None, []

    def flush():
        if cur_id:
            body = "\n".join(buf).strip().rstrip("-").strip()
            out[cur_id] = Section(cur_id, cur_title, body)

    for line in text.splitlines():
        if line.startswith("## "):
            flush()
            h2 = line[3:].strip()
            cur_id, cur_title, buf = None, None, []
            low = h2.lower()
            if "prefix" in low:
                cur_id, cur_title = "prefixes", h2
            elif low.startswith("before"):
                cur_id, cur_title = "before", h2
            continue
        if line.startswith("### ") and h2:
            flush()
            title = line[4:].strip()
            buf = []
            m = re.match(r"(\d+)\.\s*(.*)", title)
            if h2.lower() == "rules" and m:
                cur_id, cur_title = f"rule{m.group(1)}", m.group(2)
            elif h2.lower().startswith("join"):
                cur_id, cur_title = "join:" + title.split(",")[0].strip().lower(), title
            else:
                cur_id, cur_title = None, None
            continue
        if cur_id:
            buf.append(line)
    flush()
    return out


def load(path: Path) -> dict[str, Section]:
    path = Path(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    hit = _cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    secs = _sections(path.read_text(encoding="utf-8"))
    _cache[str(path)] = (mtime, secs)
    return secs


def rules_text(path: Path) -> str | None:
    """The whole ## Rules section, verbatim."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    start = text.find("\n## Rules")
    if start < 0:
        return None
    end = text.find("\n## ", start + 1)
    return text[start:end if end > 0 else len(text)].strip()
