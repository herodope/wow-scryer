"""The knowledge base: data_root/kb.sqlite.

One row per verified fact:

    id            integer, stable; the handle for supersedes and retire
    claim         the fact, one or two sentences
    topic         short free-text tag (lower case), '' when none
    source        where it was verified: a tool and its arguments, file:line,
                  or an in-game test
    build         the client build it was verified on (1.60.1.71139)
    evidence      measured | source-read
    recorded      UTC time of the record, ISO 8601
    superseded_by id of the fact that replaces it, else NULL
    retired       the reason the user retired it, else NULL

A fact is current while superseded_by and retired are both NULL. Facts are
never deleted: a newer fact supersedes an old one (kb_record supersedes=),
and the user retires a wrong one from the CLI (scryer kb retire).

Search is SQLite FTS5 over claim, topic and source. Readers open the file
read-only and never create it; the first record creates it. Every call opens
and closes its own connection.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

FILE = "kb.sqlite"
SCHEMA_VERSION = 1
EVIDENCE = ("measured", "source-read")
MAX_CLAIM = 600
MAX_SOURCE = 300
MAX_TOPIC = 40
BUSY_TIMEOUT = 10.0
BUILD_RE = re.compile(r"^\d+\.\d+\.\d+\.\d+$")
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9 _./-]*$")
# Sources that name no verification.
NOT_A_SOURCE = frozenset(("", "memory", "from memory", "none", "n/a", "na", "unknown", "?",
                          "general knowledge", "common knowledge", "i think"))
# Words related() ignores; search() keeps every word it is given.
STOPWORDS = frozenset(("the", "and", "are", "for", "not", "but", "can", "has", "have", "its", "with",
                       "from", "that", "this", "when", "then", "than", "into", "only", "also",
                       "does", "was", "were", "will", "you", "your", "all", "any", "each"))
MEMORY_RE =re.compile(r"\b(memory|recall|remember(ed)?)\b", re.I)

COLUMNS = ("id", "claim", "topic", "source", "build", "evidence", "recorded",
           "superseded_by", "retired")

SCHEMA = """
CREATE TABLE fact (
    id            INTEGER PRIMARY KEY,
    claim         TEXT NOT NULL,
    topic         TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL,
    build         TEXT NOT NULL,
    evidence      TEXT NOT NULL CHECK (evidence IN ('measured', 'source-read')),
    recorded      TEXT NOT NULL,
    superseded_by INTEGER REFERENCES fact(id),
    retired       TEXT
);
CREATE INDEX fact_topic ON fact(topic);
CREATE VIRTUAL TABLE fact_fts USING fts5(claim, topic, source, content='fact',
                                         content_rowid='id', tokenize='unicode61');
CREATE TRIGGER fact_ai AFTER INSERT ON fact BEGIN
    INSERT INTO fact_fts(rowid, claim, topic, source) VALUES (new.id, new.claim, new.topic, new.source);
END;
CREATE TRIGGER fact_ad AFTER DELETE ON fact BEGIN
    INSERT INTO fact_fts(fact_fts, rowid, claim, topic, source)
    VALUES ('delete', old.id, old.claim, old.topic, old.source);
END;
CREATE TRIGGER fact_au AFTER UPDATE OF claim, topic, source ON fact BEGIN
    INSERT INTO fact_fts(fact_fts, rowid, claim, topic, source)
    VALUES ('delete', old.id, old.claim, old.topic, old.source);
    INSERT INTO fact_fts(rowid, claim, topic, source) VALUES (new.id, new.claim, new.topic, new.source);
END;
"""


class KbError(Exception):
    """A user-facing refusal: bad input, unknown id, unreadable kb.sqlite."""


@dataclass(frozen=True)
class Fact:
    id: int
    claim: str
    topic: str
    source: str
    build: str
    evidence: str
    recorded: str
    superseded_by: int | None
    retired: str | None

    @property
    def current(self) -> bool:
        return self.superseded_by is None and self.retired is None

    def as_dict(self, history: bool = False) -> dict:
        d = {k: getattr(self, k) for k in COLUMNS if k not in ("superseded_by", "retired")}
        if history or not self.current:
            d["superseded_by"] = self.superseded_by
            d["retired"] = self.retired
        return d


def path(data_root: Path) -> Path:
    return Path(data_root) / FILE


def fts5_available() -> bool:
    try:
        con = sqlite3.connect(":memory:")
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
        finally:
            con.close()
        return True
    except sqlite3.Error:
        return False


def _connect_ro(p: Path) -> sqlite3.Connection | None:
    """A read-only connection, or None when the file does not exist."""
    if not p.is_file():
        return None
    try:
        con = sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT)
        _check_version(con, p)
    except sqlite3.Error as exc:
        raise KbError(f"cannot read {p}: {exc}") from exc
    return con


def _connect_rw(p: Path) -> sqlite3.Connection:
    """A writable connection; creates the file and the schema when missing."""
    p.parent.mkdir(parents=True, exist_ok=True)
    con = None
    try:
        # isolation_level=None: transactions are explicit (BEGIN IMMEDIATE ... COMMIT).
        con = sqlite3.connect(p, timeout=BUSY_TIMEOUT, isolation_level=None)
        con.execute("BEGIN IMMEDIATE")
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 and not con.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'fact'").fetchone():
            # One statement at a time: executescript() would commit the open transaction.
            for stmt in _statements(SCHEMA):
                con.execute(stmt)
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        con.execute("COMMIT")
        _check_version(con, p)
    except sqlite3.Error as exc:
        if con is not None:
            con.close()
        raise KbError(f"cannot open {p} for writing: {exc}") from exc
    return con


def _statements(script: str) -> list[str]:
    """Split SCHEMA into statements; trigger bodies keep their inner ';'."""
    out, buf = [], []
    for line in script.strip().splitlines():
        buf.append(line)
        joined = "\n".join(buf).strip()
        if joined.endswith(";") and sqlite3.complete_statement(joined):
            out.append(joined)
            buf = []
    return out


def _check_version(con: sqlite3.Connection, p: Path) -> None:
    v = con.execute("PRAGMA user_version").fetchone()[0]
    if v != SCHEMA_VERSION:
        con.close()
        raise KbError(f"{p} has schema version {v}; this Scryer reads version {SCHEMA_VERSION}")


def _row(r) -> Fact:
    return Fact(*r)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_claim(s: str) -> str:
    return " ".join(s.split()).casefold().rstrip(".")


def validate(claim: str, source: str, evidence: str, build: str, topic: str) -> tuple[str, str, str, str, str]:
    claim = " ".join((claim or "").split())
    source = " ".join((source or "").split())
    topic = " ".join((topic or "").split()).lower()
    evidence = (evidence or "").strip().lower()
    build = (build or "").strip()
    if not claim:
        raise KbError("claim is empty")
    if len(claim) > MAX_CLAIM:
        raise KbError(f"claim is {len(claim)} characters; keep a fact under {MAX_CLAIM} "
                      "(record two facts instead of one long one)")
    if source.casefold() in NOT_A_SOURCE or len(source) < 3 or MEMORY_RE.search(source):
        raise KbError("source must name how the fact was verified: a tool and its arguments, "
                      "file:line, or an in-game test. A fact from memory is not recorded.")
    if len(source) > MAX_SOURCE:
        raise KbError(f"source is {len(source)} characters; the limit is {MAX_SOURCE}")
    if evidence not in EVIDENCE:
        raise KbError(f"evidence must be one of {', '.join(EVIDENCE)}, not {evidence!r}")
    if not BUILD_RE.match(build):
        raise KbError(f"build must be a client version such as 1.60.1.71139, not {build!r}")
    if topic and (len(topic) > MAX_TOPIC or not TOPIC_RE.match(topic)):
        raise KbError(f"topic must be a short tag (letters, digits, space, _ . / -; at most "
                      f"{MAX_TOPIC}), not {topic!r}")
    return claim, source, evidence, build, topic


def record(data_root: Path, claim: str, source: str, evidence: str, build: str,
           topic: str = "", supersedes: int | None = None) -> tuple[Fact, bool, Fact | None]:
    """Insert a fact. Returns (fact, created, superseded). A current fact with
    the same claim (case and spacing ignored) and build is returned as it is,
    with created False."""
    claim, source, evidence, build, topic = validate(claim, source, evidence, build, topic)
    con = _connect_rw(path(data_root))
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            want = _norm_claim(claim)
            for r in con.execute(f"SELECT {', '.join(COLUMNS)} FROM fact WHERE build = ? "
                                 "AND superseded_by IS NULL AND retired IS NULL", (build,)):
                f = _row(r)
                if _norm_claim(f.claim) == want:
                    con.execute("ROLLBACK")
                    return f, False, None
            old = None
            if supersedes is not None:
                old = _get(con, supersedes)
                if old is None:
                    raise KbError(f"fact {supersedes} does not exist")
                if not old.current:
                    raise KbError(f"fact {supersedes} is not current "
                                  f"({_why_not_current(old)}); supersede the current one")
            cur = con.execute("INSERT INTO fact (claim, topic, source, build, evidence, recorded) "
                              "VALUES (?, ?, ?, ?, ?, ?)",
                              (claim, topic, source, build, evidence, _now()))
            new_id = cur.lastrowid
            if old is not None:
                con.execute("UPDATE fact SET superseded_by = ? WHERE id = ?", (new_id, old.id))
                old = _get(con, old.id)
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        return _get(con, new_id), True, old
    except sqlite3.Error as exc:
        raise KbError(f"cannot write {path(data_root)}: {exc}") from exc
    finally:
        con.close()


def _why_not_current(f: Fact) -> str:
    if f.superseded_by is not None:
        return f"superseded by {f.superseded_by}"
    return f"retired: {f.retired}"


def _get(con, fact_id: int) -> Fact | None:
    r = con.execute(f"SELECT {', '.join(COLUMNS)} FROM fact WHERE id = ?", (fact_id,)).fetchone()
    return _row(r) if r else None


def get(data_root: Path, fact_id: int) -> Fact | None:
    con = _connect_ro(path(data_root))
    if con is None:
        return None
    try:
        return _get(con, fact_id)
    finally:
        con.close()


def retire(data_root: Path, fact_id: int, reason: str) -> Fact:
    reason = " ".join((reason or "").split())
    if not reason:
        raise KbError("give the reason the fact is wrong or no longer applies")
    p = path(data_root)
    if not p.is_file():
        raise KbError(f"{p} does not exist")
    con = _connect_rw(p)
    try:
        f = _get(con, fact_id)
        if f is None:
            raise KbError(f"fact {fact_id} does not exist")
        if f.retired is not None:
            raise KbError(f"fact {fact_id} is already retired: {f.retired}")
        con.execute("UPDATE fact SET retired = ? WHERE id = ?", (reason, fact_id))
        return _get(con, fact_id)
    finally:
        con.close()


def _words(text: str) -> list[str]:
    """Split like the unicode61 tokenizer: anything but a letter or digit
    (underscore included) separates words. The pieces hold no FTS syntax."""
    return [w for w in re.split(r"[\W_]+", text) if w]


def _fts_query(words: list[str], op: str) -> str:
    """Each word as a quoted prefix term, so 'frame' also finds 'frames'."""
    return f" {op} ".join('"' + w + '"*' for w in words)


def search(data_root: Path, query: str = "", topic: str = "", build: str = "",
           history: bool = False, limit: int | None = None) -> tuple[list[Fact], int] | None:
    """(facts, total matches) ranked by relevance, newest first without a
    query; None when kb.sqlite does not exist. All words must match; when
    that finds nothing, any word. history=True includes superseded and
    retired facts."""
    con = _connect_ro(path(data_root))
    if con is None:
        return None
    try:
        where, args = [], []
        if not history:
            where.append("f.superseded_by IS NULL AND f.retired IS NULL")
        if topic.strip():
            where.append("f.topic = ?")
            args.append(" ".join(topic.split()).lower())
        if build.strip():
            where.append("f.build = ?")
            args.append(build.strip())
        cols = ", ".join(f"f.{c}" for c in COLUMNS)
        words = _words(query)
        rows: list = []
        if words:
            for op in ("AND", "OR") if len(words) > 1 else ("AND",):
                sql = (f"SELECT {cols} FROM fact_fts JOIN fact f ON f.id = fact_fts.rowid "
                       f"WHERE fact_fts MATCH ?" + "".join(f" AND {w}" for w in where)
                       + " ORDER BY bm25(fact_fts), f.id DESC")
                rows = con.execute(sql, [_fts_query(words, op)] + args).fetchall()
                if rows:
                    break
        else:
            sql = (f"SELECT {cols} FROM fact f" + (" WHERE " + " AND ".join(where) if where else "")
                   + " ORDER BY f.id DESC")
            rows = con.execute(sql, args).fetchall()
        total = len(rows)
        if limit is not None:
            rows = rows[:limit]
        return [_row(r) for r in rows], total
    except sqlite3.Error as exc:
        raise KbError(f"cannot search {path(data_root)}: {exc}") from exc
    finally:
        con.close()


def related(data_root: Path, fact: Fact, limit: int = 3) -> list[Fact]:
    """Current facts sharing any significant word with `fact`, best first."""
    words = sorted({w.lower() for w in _words(fact.claim) if len(w) > 2} - STOPWORDS)
    if not words:
        return []
    con = _connect_ro(path(data_root))
    if con is None:
        return []
    try:
        cols = ", ".join(f"f.{c}" for c in COLUMNS)
        rows = con.execute(
            f"SELECT {cols} FROM fact_fts JOIN fact f ON f.id = fact_fts.rowid WHERE fact_fts MATCH ? "
            "AND f.id != ? AND f.superseded_by IS NULL AND f.retired IS NULL "
            "ORDER BY bm25(fact_fts) LIMIT ?", (_fts_query(words, "OR"), fact.id, limit)).fetchall()
        return [_row(r) for r in rows]
    except sqlite3.Error as exc:
        raise KbError(f"cannot search {path(data_root)}: {exc}") from exc
    finally:
        con.close()


def stats(data_root: Path) -> dict | None:
    """Counts for doctor and the empty-query listing; None without kb.sqlite."""
    con = _connect_ro(path(data_root))
    if con is None:
        return None
    try:
        current = "superseded_by IS NULL AND retired IS NULL"
        total = con.execute("SELECT count(*) FROM fact").fetchone()[0]
        cur = con.execute(f"SELECT count(*) FROM fact WHERE {current}").fetchone()[0]
        topics = dict(con.execute(f"SELECT topic, count(*) FROM fact WHERE {current} "
                                  "GROUP BY topic ORDER BY count(*) DESC, topic").fetchall())
        builds = dict(con.execute(f"SELECT build, count(*) FROM fact WHERE {current} "
                                  "GROUP BY build").fetchall())
        return {"current": cur, "superseded_or_retired": total - cur, "topics": topics,
                "builds": builds}
    finally:
        con.close()


def all_facts(data_root: Path, history: bool = False) -> list[Fact] | None:
    con = _connect_ro(path(data_root))
    if con is None:
        return None
    try:
        sql = f"SELECT {', '.join(COLUMNS)} FROM fact"
        if not history:
            sql += " WHERE superseded_by IS NULL AND retired IS NULL"
        return [_row(r) for r in con.execute(sql + " ORDER BY topic, id")]
    finally:
        con.close()


def export_markdown(data_root: Path, history: bool = False) -> str:
    """The kb as markdown: current facts grouped by topic; with history,
    superseded and retired facts in a section of their own."""
    facts = all_facts(data_root, history=True)
    if facts is None:
        return f"# Scryer knowledge base\n\nNo facts: {path(data_root).name} does not exist yet.\n"
    cur = [f for f in facts if f.current]
    old = [f for f in facts if not f.current]
    lines = ["# Scryer knowledge base", "",
             f"{len(cur)} current fact(s), exported {_now()} from {FILE}."
             + ("" if history else f" {len(old)} superseded or retired fact(s) not shown "
                                   "(scryer kb export --history)."), ""]

    def item(f: Fact) -> list[str]:
        out = [f"- **#{f.id}** {f.claim}",
               f"  - {f.evidence}, build {f.build}, {f.recorded[:10]}; source: {f.source}"]
        if not f.current:
            out.append(f"  - {_why_not_current(f)}")
        return out

    groups: dict[str, list[Fact]] = {}
    for f in cur:
        groups.setdefault(f.topic, []).append(f)
    for t in sorted(groups, key=lambda t: (t == "", t)):
        lines += [f"## {t or '(no topic)'}", ""]
        for f in groups[t]:
            lines += item(f)
        lines.append("")
    if history and old:
        lines += ["## Superseded and retired", ""]
        for f in old:
            lines += item(f)
        lines.append("")
    return "\n".join(lines)
