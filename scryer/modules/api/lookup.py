"""API index lookups: get, search, ns, event, type, systems, stats, fx.

    run(cmd, query, db, ...) -> Result(text, rc, hit_limit)

rc 0: a Blizzard-documented match. rc 1: nothing found. rc 2: found only in
supplemental (unofficial) data. The text is what `scryer api <cmd>` prints;
the MCP tools return the same text inside the envelope.

Blizzard records come from the `api` table (Blizzard_APIDocumentationGenerated).
Supplemental records (`supp` table) are always labeled with their source.
Names in known_globals.txt are hand-confirmed runtime globals with no record
anywhere else.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from scryer.modules.api import paths

COMMANDS = ("get", "search", "ns", "event", "type", "systems", "stats", "fx")
DEFAULT_LIMIT = 25

SUPP_SEP = "\n-- supplemental (not in Blizzard docs) --"
LEGACY_LABEL = "LEGACY - replaced API, never write it, shown only to explain MOVED hits"
KNOWN_SEP = "\n-- Blizzard: different names, match only case-insensitively --"
NO_MATCH = 'no match. try:  search "<keywords>"   or  ns <C_Namespace>'
NO_FX_MATCH = 'no FrameXML match. try:  search "<keywords>"   or  get <name>'


@dataclass
class Result:
    text: str
    rc: int
    hit_limit: bool = False   # a query returned exactly `limit` rows


class _Exit(Exception):
    def __init__(self, rc: int):
        self.rc = rc


class _Out:
    def __init__(self):
        self.parts: list[str] = []
        self.hit_limit = False

    def __call__(self, *args):
        self.parts.append(" ".join(str(a) for a in args) + "\n")

    def text(self) -> str:
        return "".join(self.parts)


@dataclass
class _Args:
    json: bool
    official_only: bool


def connect(db: Path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def fmt_params(ps, indent="    "):
    out = []
    for p in ps or []:
        t = p.get("Type", "?")
        if p.get("InnerType"):
            t += f"<{p['InnerType']}>"
        bits = [f"{indent}{p.get('Name','?')}: {t}"]
        if p.get("Nilable"):
            bits.append("(nilable)")
        if p.get("Default") is not None:
            bits.append(f"= {p['Default']}")
        for flag in ("NeverSecret", "SecretValue", "ConditionalSecret",
                     "NeverSecretContents", "ConditionalSecretContents"):
            if p.get(flag):
                bits.append(f"[{flag}]")
        line = " ".join(bits)
        for d in p.get("Documentation") or []:
            line += f"\n{indent}  -- {d}"
        out.append(line)
    return "\n".join(out)


def show(r, brief=False):
    d = json.loads(r["json"])
    if brief:
        return f"{d['signature']}"
    L = [f"{d['full']}   [{d['kind']}]"]
    L.append(f"  system: {d['system']}   file: {d['file']}" + (f"   env: {d['environment']}" if d.get("environment") else ""))
    if d["kind"] == "function":
        L.append(f"  signature: {d['signature']}")
        if d.get("args"):
            L.append("  arguments:\n" + fmt_params(d["args"]))
        else:
            L.append("  arguments: none")
        if d.get("returns"):
            L.append("  returns:\n" + fmt_params(d["returns"]))
        else:
            L.append("  returns: none")
        if d.get("may_return_nothing"):
            L.append("  NOTE: may return nothing (check for nil)")
        if d.get("secret_args"):
            L.append(f"  secret arguments: {d['secret_args']}   <- see references/secret-values.md")
        if d.get("secret_returns"):
            L.append("  RETURNS SECRET VALUES   <- see references/secret-values.md")
    elif d["kind"] == "event":
        L.append(f"  literal: {d.get('literal') or d['name']}")
        L.append("  payload:\n" + (fmt_params(d.get("payload")) or "    (none)"))
        if d.get("allow_from_insecure"):
            L.append("  allowed from insecure code: yes")
    elif d["kind"] in ("enumeration", "constants"):
        vals = d.get("values") or []
        L.append(f"  values ({len(vals)}):")
        for v in vals:
            ev = v.get("EnumValue", v.get("Value"))
            line = f"    {v.get('Name')} = {ev}"
            for doc in v.get("Documentation") or []:
                line += f"\n      -- {doc}"
            L.append(line)
    else:
        L.append("  fields:\n" + (fmt_params(d.get("fields")) or "    (none)"))
    for doc in d.get("doc") or []:
        L.append(f"  doc: {doc}")
    return "\n".join(L)


# ---- supplemental (unofficial) records: separate table, always labeled


def load_known(path: Path | None = None) -> dict:
    """known_globals.txt -> {name: note}. The note is the comment block
    directly above the name (up to the previous blank line)."""
    known, block = {}, []
    try:
        lines = Path(path or paths.KNOWN_GLOBALS).read_text(encoding="ascii").splitlines()
    except OSError:
        return known
    for line in lines:
        t = line.strip()
        if not t:
            block = []
        elif t.startswith("#"):
            block.append(t.lstrip("#").strip())
        else:
            known.setdefault(t, " ".join(block))
    return known


def known_record(name, note):
    return {"name": name, "full": name, "kind": "global", "source": "known_globals",
            "file": "data/known_globals.txt", "note": note, "supplemental": True}


def show_known(name, note):
    out = [f"{name}   [global]   (known_globals.txt)",
           "  source: data/known_globals.txt (hand-confirmed allowlist; no signature stored)"]
    if note:
        out.append(f"  note: {note}")
    out.append("  note: exists at runtime but has no record in Blizzard docs or the supplemental"
               " data; check its shape in-game (/dump) before relying on details")
    return "\n".join(out)


class _Index:
    """One open index plus its supp_meta cache."""

    def __init__(self, c: sqlite3.Connection):
        self.c = c
        self._meta: dict = {}
        self._has_supp = c.execute("SELECT 1 FROM sqlite_master WHERE name='supp'").fetchone() is not None

    def has_supp(self):
        return self._has_supp

    def supp_query(self, args, where, params):
        if args.official_only or not self._has_supp:
            return []
        return self.c.execute(f"SELECT * FROM supp WHERE {where}", params).fetchall()

    def meta(self, key):
        if key not in self._meta:
            row = self.c.execute("SELECT value FROM supp_meta WHERE key=?", (key,)).fetchone() \
                if self.c.execute("SELECT 1 FROM sqlite_master WHERE name='supp_meta'").fetchone() else None
            self._meta[key] = row[0] if row else ""
        return self._meta[key]

    def supp_record(self, r):
        """A supp row as one dict: stored data plus the row's columns and its URL."""
        d = json.loads(r["json"])
        d.update(kind=r["kind"], name=r["name"], full=r["full"], namespace=r["namespace"],
                 signature=r["signature"], source=r["source"], source_ref=r["source_ref"] or "")
        url = r["source_url"] or ""
        if not url and d["source_ref"] and r["source"] == "framexml":
            path, _, line = d["source_ref"].rpartition(":")
            tpl = self.meta("framexml_url")
            url = tpl.format(path=path, line=line) if tpl else ""
        if r["kind"] in ("globalstring", "color"):  # name-only rows: URL and note come from supp_meta
            url = url or self.meta(r["kind"] + "_url")
            note = self.meta(r["kind"] + "_note")
            if note:
                d["notes"] = [note]
        d["source_url"] = url
        return d

    def template_chain(self, d):
        """Inherited templates, merged mixins, and fields (own fields first, then inherited)."""
        c = self.c
        chain, seen, order, tpl = [], set(), list(d.get("inherits") or []), {}
        while order:
            t = order.pop(0)
            if t in seen:
                continue
            seen.add(t)
            chain.append(t)
            row = c.execute("SELECT json FROM supp WHERE kind='template' AND name=?", (t,)).fetchone()
            if row:
                tpl[t] = json.loads(row[0])
                order.extend(tpl[t].get("inherits") or [])
        mixins = list(d.get("mixins") or [])
        fields = [dict(f, frm="") for f in d.get("fields") or []]
        have = {f["name"] for f in fields}
        for t in chain:
            td = tpl.get(t, {})
            mixins += [m for m in td.get("mixins") or [] if m not in mixins]
            for f in td.get("fields") or []:
                if f["name"] not in have:
                    have.add(f["name"])
                    fields.append(dict(f, frm=t))
        return chain, mixins, fields

    def mixin_methods(self, name):
        """(own method signatures, [(method, from mixin)] inherited through mixins)."""
        c = self.c
        own = [r[0] for r in c.execute(
            "SELECT signature FROM supp WHERE kind='method' AND namespace=? ORDER BY name", (name,))]
        have = {r[0] for r in c.execute("SELECT name FROM supp WHERE kind='method' AND namespace=?", (name,))}
        inherited, done = [], {name}
        row = c.execute("SELECT json FROM supp WHERE kind IN ('mixin','table') AND name=?", (name,)).fetchone()
        order = list(json.loads(row[0]).get("mixins") or []) if row else []
        while order:
            m = order.pop(0)
            if m in done:
                continue
            done.add(m)
            for (meth,) in c.execute("SELECT name FROM supp WHERE kind='method' AND namespace=? ORDER BY name", (m,)):
                if meth not in have:
                    have.add(meth)
                    inherited.append((meth, m))
            row = c.execute("SELECT json FROM supp WHERE kind IN ('mixin','table') AND name=?", (m,)).fetchone()
            order += list(json.loads(row[0]).get("mixins") or []) if row else []
        return own, inherited

    def show_supp(self, r, brief=False):
        d = self.supp_record(r)
        kind = d["kind"] if d["kind"] != "typeinfo" else d.get("category", "type")
        if brief:
            return f"{d['signature']}   [{kind}, {d['source']}]" + ("   LEGACY" if d.get("legacy") else "")
        L = [f"{d['full']}   [{kind}]   (supplemental)"]
        if d.get("legacy"):
            L.append("  " + LEGACY_LABEL)
        L.append(f"  source: {d['source']} (unofficial, not in Blizzard docs)")
        if d.get("source_url"):
            L.append(f"  url: {d['source_url']}")
        for u in d.get("also_from") or []:
            L.append(f"  also: {u}")
        if d.get("source_ref"):
            L.append(f"  file: {d['source_ref']}")
        k = d["kind"]
        if k == "typeinfo":
            L.append(f"  {d['category']}: {d['detail']}")
        else:
            L.append(f"  signature: {d['signature']}")
        if k == "structure":
            L.append("  fields:\n" + (fmt_params(supp_fields(d)) or "    (none)"))
        if k in ("function", "method") and d["source"] != "framexml":
            L.append("  arguments:\n" + (fmt_params(supp_fields(d, "args")) or "    none"))
        elif k in ("function", "method"):
            ps = d.get("params") or []
            L.append("  parameters: " + (", ".join(ps) if ps else "none") + "   (names only; FrameXML Lua is untyped)")
            if d.get("alias_of"):
                L.append(f"  alias: assigned from {d['alias_of']}")
            if d.get("defs"):
                L.append(f"  note: defined in {d['defs']} places; the first is shown")
        if k in ("mixin", "table"):
            own, inherited = self.mixin_methods(d["full"])
            if d.get("mixins"):
                L.append("  mixes in: " + ", ".join(d["mixins"]))
            L.append(f"  methods ({len(own)}):" + ("".join(f"\n    {s}" for s in own) or " none"))
            if inherited:
                L.append(f"  inherited ({len(inherited)}): " + ", ".join(f"{m} ({src})" for m, src in inherited))
        if k in ("template", "frame"):
            chain, mixins, fields = self.template_chain(d)
            if d.get("tag"):
                L.append(f"  widget: {d['tag']}")
            if chain:
                L.append("  template chain: " + " > ".join(chain))
            if mixins:
                L.append("  mixins: " + ", ".join(mixins) + "   (fx <Mixin> for methods)")
            rows = []
            for f in fields:
                notes = ([f"inherits {', '.join(f['inherits'])}"] if f.get("inherits") else []) + \
                        ([f"from {f['frm']}"] if f.get("frm") else [])
                rows.append({"Name": f["name"], "Type": f["type"] + ("[]" if f.get("array") else ""),
                             "Documentation": ["; ".join(notes)] if notes else None})
            L.append(f"  child keys ({len(rows)}):" + (("\n" + fmt_params(rows)) if rows else " none"))
            if d.get("lua"):
                L.append("  note: created by CreateFrame in FrameXML Lua")
            if d.get("intrinsic"):
                L.append("  note: intrinsic, usable as its own XML tag")
            if d.get("curated"):
                L.append(f"  note: created by the client; no source file defines it (referenced by {d['curated']} loaded FrameXML files)")
        if k in ("handler", "overload"):
            if d.get("args") is not None:
                L.append("  arguments:\n" + (fmt_params(supp_fields(d, "args")) or "    none"))
            if d.get("returns"):
                L.append("  returns:\n" + fmt_params(supp_fields(d, "returns")))
            if d.get("replaced_by"):
                L.append("  current API: " + ", ".join(d["replaced_by"]))
        if k == "structure" and d.get("mixins"):
            L.append("  mixins: " + ", ".join(d["mixins"]) + "   (fx <Mixin> for methods)")
        for cf in d.get("conflicts") or []:
            L.append(f"  sources disagree: {cf}")
        for doc in d.get("notes") or []:
            L.append(f"  note: {doc}")
        return "\n".join(L)


def supp_fields(d, key="fields"):
    """Structure field dicts in the shape fmt_params prints."""
    ps = []
    for f in d.get(key) or []:
        p = {"Name": f.get("name"), "Type": f.get("type") or "?", "Nilable": f.get("nilable")}
        if f.get("inner_type"):
            p["InnerType"] = f["inner_type"]
        if f.get("default") is not None:
            p["Default"] = f["default"]
        docs = [f["note"]] if f.get("note") else []
        if f.get("source") and f["source"] != d.get("source"):
            docs.append(f"field from {f['source']}")
        if docs:
            p["Documentation"] = docs
        ps.append(p)
    return ps


def _out_supp(ix, p, rows, banner=False):
    """Print supplemental rows. banner=True when there is no Blizzard match at all."""
    if banner:
        srcs = ", ".join(sorted({r["source"] for r in rows}))
        p(f"NOT IN BLIZZARD DOCS - found in {srcs} (unofficial)")
    else:
        p(SUPP_SEP)
    brief = len(rows) > 3
    p(("\n\n" if not brief else "\n").join(ix.show_supp(r, brief) for r in rows))
    if brief:
        p(f"\n{len(rows)} supplemental results (brief). Use `get <exact name>` or `fx <name>` for detail.")


def _out_json(ix, p, rows, srows):
    recs = [json.loads(r["json"]) for r in rows]
    for r in srows:
        d = ix.supp_record(r)
        d["supplemental"] = True
        recs.append(d)
    p(json.dumps(recs, indent=1))


def _out(p, rows, args, header=""):
    if not rows:
        p(NO_MATCH)
        raise _Exit(1)
    if args.json:
        p(json.dumps([json.loads(r["json"]) for r in rows], indent=1))
        return
    if header:
        p(header)
    brief = len(rows) > 3 or bool(header)
    p(("\n\n" if not brief else "\n").join(show(r, brief) for r in rows))
    if brief:
        p(f"\n{len(rows)} results (brief). Use `get <exact name>` for full detail.")


def _mark(p, rows, lim):
    if lim and len(rows) >= lim:
        p.hit_limit = True
    return rows


def run(cmd: str, query: str = "", db: Path | None = None, *, as_json: bool = False,
        limit: int = DEFAULT_LIMIT, official_only: bool = False,
        known_path: Path | None = None) -> Result:
    if cmd not in COMMANDS:
        raise ValueError(f"cmd must be one of {COMMANDS}")
    db = Path(db or paths.API_DB)
    if not db.is_file():
        return Result(f"index not found at {db} - build it with: scryer api build-index\n", 1)
    p = _Out()
    c = connect(db)
    try:
        _dispatch(_Index(c), p, cmd, query, _Args(as_json, official_only), limit, known_path)
        rc = 0
    except _Exit as e:
        rc = e.rc
    finally:
        c.close()
    return Result(p.text(), rc, p.hit_limit)


def _dispatch(ix, p, cmd, q, a, lim, known_path):
    c = ix.c

    if cmd == "stats":
        p("records by kind:")
        for k, n in c.execute("SELECT kind, COUNT(*) FROM api GROUP BY kind ORDER BY 2 DESC"):
            p(f"  {k:14} {n}")
        p("systems:", c.execute("SELECT COUNT(DISTINCT system) FROM api").fetchone()[0])
        p("namespaces:", c.execute("SELECT COUNT(DISTINCT namespace) FROM api WHERE namespace<>''").fetchone()[0])
        if ix.has_supp() and not a.official_only:
            p("supplemental (unofficial, not in Blizzard docs):")
            for k, src, n in c.execute("SELECT kind, source, COUNT(*) FROM supp GROUP BY kind, source ORDER BY 3 DESC"):
                p(f"  {k:14} {src:10} {n}")
        return

    if cmd == "systems":
        rows = c.execute(
            "SELECT system, namespace, COUNT(*) n FROM api WHERE system LIKE ? OR namespace LIKE ?"
            " GROUP BY system ORDER BY system", (f"%{q}%", f"%{q}%")).fetchall()
        for r in rows:
            p(f"{r['system']:45} {r['namespace'] or '-':32} {r['n']} entries")
        p(f"\n{len(rows)} systems")
        return

    if cmd == "ns":
        rows = c.execute(
            "SELECT * FROM api WHERE namespace=? COLLATE NOCASE OR system=? COLLATE NOCASE ORDER BY kind, name",
            (q, q)).fetchall()
        if not rows:
            rows = c.execute("SELECT * FROM api WHERE namespace LIKE ? ORDER BY kind, name", (f"%{q}%",)).fetchall()
        if a.json:
            return _out(p, rows, a)
        p(f"{q}: {len(rows)} entries\n")
        for r in rows:
            p(f"  [{r['kind'][:4]}] {r['signature']}")
        return

    if cmd == "event":
        rows = _mark(p, c.execute(
            "SELECT * FROM api WHERE kind='event' AND (literal LIKE ? OR name LIKE ?) ORDER BY literal LIMIT ?",
            (f"%{q}%", f"%{q}%", lim)).fetchall(), lim)
        return _out(p, rows, a)

    if cmd == "type":
        rows = _mark(p, c.execute(
            "SELECT * FROM api WHERE kind IN ('structure','enumeration','constants','callbacktype')"
            " AND name LIKE ? ORDER BY (name=? COLLATE NOCASE) DESC, name LIMIT ?", (f"%{q}%", q, lim)).fetchall(), lim)
        srows = []
        if not any(r["name"].lower() == q.lower() for r in rows):  # no Blizzard record of that name
            srows = ix.supp_query(a, "kind IN ('structure','typeinfo') AND name=? COLLATE NOCASE LIMIT ?", (q, lim))
        if not srows:
            return _out(p, rows, a)
        if a.json:
            _out_json(ix, p, rows, srows)
            raise _Exit(0 if rows else 2)
        if rows:
            _out(p, rows, a)
            return _out_supp(ix, p, srows)
        _out_supp(ix, p, srows, banner=True)
        raise _Exit(2)

    if cmd == "get":
        rows = _mark(p, c.execute(
            "SELECT * FROM api WHERE full=? COLLATE NOCASE OR name=? COLLATE NOCASE OR literal=? COLLATE NOCASE"
            " ORDER BY kind LIMIT ?", (q, q, q, lim)).fetchall(), lim)
        # overloads last: they only explain what the current API replaced
        srows = ix.supp_query(a, "(full=? COLLATE NOCASE OR (name=? COLLATE NOCASE AND kind<>'method'))"
                              " ORDER BY (kind='overload'), kind, full LIMIT ?", (q, q, lim))
        if not srows:  # mixin methods by bare name only when nothing else has that name
            srows = ix.supp_query(a, "kind='method' AND name=? COLLATE NOCASE ORDER BY full LIMIT ?", (q, lim))
        # hand-confirmed globals (known_globals.txt): Lua is case-sensitive, so
        # a known name counts as unmatched unless a record has that exact spelling
        kg = None
        if not a.official_only:
            known = load_known(known_path)
            if q in known and not any(q in (r["full"], r["name"]) for r in srows) \
                    and not any(q in (r["full"], r["name"], r["literal"]) for r in rows):
                kg = (q, known[q])
        if kg:  # e.g. `format` (Lua) vs SecondsFormatter's Format
            if a.json:
                recs = [known_record(*kg)] + [json.loads(r["json"]) for r in rows]
                recs += [dict(ix.supp_record(r), supplemental=True) for r in srows]
                p(json.dumps(recs, indent=1))
            else:
                if rows or srows:
                    p("GLOBAL NOT IN BLIZZARD DOCS - found in known_globals (unofficial). "
                      "Matches below are different names (case-insensitive match only).")
                else:
                    p("NOT IN BLIZZARD DOCS - found in known_globals (unofficial)")
                p(show_known(*kg))
                if rows:
                    p(KNOWN_SEP)
                    _out(p, rows, a)
                if srows:
                    _out_supp(ix, p, srows)
            raise _Exit(0 if rows else 2)
        if rows:
            if a.json and srows:
                return _out_json(ix, p, rows, srows)
            # bare name whose only Blizzard matches are namespaced (CreateFrame ->
            # C_PingSecure.CreateFrame): show the undocumented global first
            glob = [r for r in srows if r["kind"] == "function" and not r["namespace"]
                    and r["full"].lower() == q.lower()] if "." not in q and ":" not in q else []
            if glob and all(r["namespace"] for r in rows):
                p(f"GLOBAL NOT IN BLIZZARD DOCS - found in {glob[0]['source']} (unofficial). "
                  "Blizzard's matches below are different functions inside a namespace.")
                p(ix.show_supp(glob[0]))
                p("\n-- Blizzard: same name inside a namespace --")
                _out(p, rows, a)
                rest = [r for r in srows if r not in glob]
                if rest:
                    _out_supp(ix, p, rest)
                return
            _out(p, rows, a)
            if srows and not a.json:
                _out_supp(ix, p, srows)
            return
        if srows:
            if a.json:
                _out_json(ix, p, [], srows)
            else:
                _out_supp(ix, p, srows, banner=True)
            raise _Exit(2)
        rows = _mark(p, c.execute(  # fuzzy fallback
            "SELECT * FROM api WHERE full LIKE ? OR name LIKE ? ORDER BY length(full) LIMIT ?",
            (f"%{q}%", f"%{q}%", lim)).fetchall(), lim)
        header = (
            f"!! NO EXACT MATCH for '{q}' — it does not exist under that name in this build.\n"
            f"!! Showing fuzzy matches only. Do not use these as if they were '{q}'.\n")
        sfuzzy = ix.supp_query(a, "(full LIKE ? OR name LIKE ?) AND kind NOT IN ('overload','globalstring','color') ORDER BY length(full) LIMIT ?",
                               (f"%{q}%", f"%{q}%", lim))
        if not sfuzzy:
            return _out(p, rows, a, header=header)
        if a.json:
            _out_json(ix, p, rows, sfuzzy)
            raise _Exit(0 if rows else 2)
        if rows:
            _out(p, rows, a, header=header)
            return _out_supp(ix, p, sfuzzy)
        p(header)
        _out_supp(ix, p, sfuzzy, banner=True)
        raise _Exit(2)

    if cmd == "search":
        terms = " OR ".join(f'"{t}"' for t in q.split())
        try:
            rows = c.execute(
                "SELECT a.* FROM api_fts f JOIN api a ON a.id=f.rowid WHERE api_fts MATCH ?"
                " ORDER BY rank LIMIT ?", (terms, lim)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        if not rows:
            rows = c.execute("SELECT * FROM api WHERE full LIKE ? OR doc LIKE ? LIMIT ?",
                             (f"%{q}%", f"%{q}%", lim)).fetchall()
        _mark(p, rows, lim)
        srows = []
        if ix.has_supp() and not a.official_only:
            words = [w for w in q.replace('"', " ").split() if w]
            for match in (" ".join(f'"{w}"' for w in words), " OR ".join(f'"{w}"' for w in words)):
                try:  # all words first, any word only if that finds nothing
                    srows = c.execute(
                        "SELECT s.* FROM supp_fts f JOIN supp s ON s.id=f.rowid WHERE supp_fts MATCH ?"
                        " AND s.kind NOT IN ('overload','globalstring','color') ORDER BY rank LIMIT ?", (match, lim)).fetchall()
                except sqlite3.OperationalError:
                    srows = []
                if srows:
                    break
        if not srows:
            return _out(p, rows, a)
        if a.json:
            _out_json(ix, p, rows, srows)
            raise _Exit(0 if rows else 2)
        if rows:
            _out(p, rows, a)
            return _out_supp(ix, p, srows)
        _out_supp(ix, p, srows, banner=True)
        raise _Exit(2)

    if cmd == "fx":
        kinds = "('function','method','mixin','table','template','frame','font','handler','overload','globalstring','color')"
        rows = ix.supp_query(a, f"kind IN {kinds} AND (full=? COLLATE NOCASE OR name=? COLLATE NOCASE)"
                             " ORDER BY (kind='overload'), kind, full LIMIT ?", (q, q, lim))
        if not rows:
            rows = ix.supp_query(a, f"kind IN {kinds} AND kind NOT IN ('overload','globalstring','color') AND (full LIKE ? OR name LIKE ?)"
                                 " ORDER BY length(full) LIMIT ?", (f"%{q}%", f"%{q}%", lim))
        _mark(p, rows, lim)
        if not rows:
            p(NO_FX_MATCH)
            raise _Exit(1)
        if a.json:
            return _out_json(ix, p, [], rows)
        brief = len(rows) > 3
        p(("\n\n" if not brief else "\n").join(ix.show_supp(r, brief) for r in rows))
        if brief:
            p(f"\n{len(rows)} results (brief). Use `fx <exact name>` for detail.")
        return
