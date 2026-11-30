"""code_rules: return only the reference sections that match a topic.

    sections(profile) -> [Section]
    match(topic, profile, limit) -> [Section]
    contents(profile) -> {doc: [heading]}

Sources, in this order:
    code-style      references/code-style.md    rules for every addon
    secret-values   references/secret-values.md the secret-value and taint model
    addon-basics    references/addon-basics.md  layout, .toc, events, SavedVariables
    libraries       references/libraries.md     the common embedded libraries and their use
    house           <profile>/rules.md          the user's house rules (own addons only)

A section is a `##` or `###` heading with the text under it. Matching scores
heading words above body words; a topic that names a doc ("code-style",
"house") returns that doc's sections.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from scryer.modules.api import paths

DOCS = (("code-style", "code-style.md"), ("secret-values", "secret-values.md"),
        ("addon-basics", "addon-basics.md"), ("libraries", "libraries.md"))
RE_HEADING = re.compile(r"^(#{2,3})\s+(.*)$")
RE_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]+")
STOP = {"the", "and", "for", "with", "how", "what", "when", "does", "can", "use", "not", "are",
        "from", "into", "this", "that", "addon", "addons", "rule", "rules", "code", "about", "should"}


@dataclass
class Section:
    doc: str
    heading: str
    body: str
    path: str

    @property
    def text(self) -> str:
        return f"## {self.heading}\n{self.body.strip()}\n"


def _split(doc: str, path: Path) -> list[Section]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out, heading, body = [], None, []
    for line in text.splitlines():
        m = RE_HEADING.match(line)
        if m:
            if heading is not None:
                out.append(Section(doc, heading, "\n".join(body), str(path)))
            heading, body = m.group(2).strip(), []
        elif heading is not None:
            body.append(line)
    if heading is not None:
        out.append(Section(doc, heading, "\n".join(body), str(path)))
    return [s for s in out if s.heading.lower() != "contents"]


def sections(profile=None, references: Path = paths.REFERENCES) -> list[Section]:
    out = []
    for doc, name in DOCS:
        out += _split(doc, Path(references) / name)
    if profile is not None and getattr(profile, "rules_md", None):
        out += _split("house", profile.rules_md)
    return out


def _words(s: str) -> list[str]:
    return [w.lower() for w in RE_WORD.findall(s)]


def match(topic: str, profile=None, limit: int = 3, references: Path = paths.REFERENCES) -> list[Section]:
    secs = sections(profile, references)
    t = topic.strip().lower()
    by_doc = [s for s in secs if s.doc == t]
    if by_doc:
        return by_doc
    terms = [w for w in _words(t) if w not in STOP] or _words(t)
    if not terms:
        return []
    scored = []
    for i, s in enumerate(secs):
        head, body = _words(s.heading), _words(s.body)
        score = 0
        for w in terms:
            stem = w[:-1] if len(w) > 4 and w.endswith("s") else w
            score += 5 * sum(h.startswith(stem) for h in head)
            score += min(sum(b.startswith(stem) for b in body), 5)
        if t and t in s.heading.lower():
            score += 20
        if score:
            scored.append((-score, i, s))
    scored.sort()
    return [s for _, _, s in scored[:limit]]


def contents(profile=None, references: Path = paths.REFERENCES) -> dict:
    out: dict = {}
    for s in sections(profile, references):
        out.setdefault(s.doc, []).append(s.heading)
    return out
