"""Build the Blizzard part of api.db from Blizzard_APIDocumentationGenerated.

    build(docs_dir, db_path) -> stats

Each file is run through a real Lua interpreter (lupa) with a two-pass enum
registry, so cross-file `Enum.*` references resolve. Writes the tables
    api, api_fts                 documented functions, events, tables
    secret_flags, secret_predicates
and recreates db_path from scratch, so the supplemental tables must be loaded
again afterwards (supplemental.load). Every record's JSON is written with
sorted keys: two builds of the same input produce the same rows.

Needs `lupa` (python -m pip install lupa); the MCP server does not.

The files are data tables, and the tree can come from a third-party mirror
(Gethe/wow-ui-source), so each runtime is a sandbox: no Python bridge
(register_eval/register_builtins off, the `python` global removed) and no
os, io, debug, package, require, load*, dofile or collectgarbage. A removed
name resolves to the same harmless proxy as any other unknown global.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

SANDBOX_REMOVED = ("os", "io", "debug", "package", "require", "load", "loadstring", "loadfile",
                   "dofile", "collectgarbage", "python")

PRELUDE = "\n".join(f"{n} = nil" for n in SANDBOX_REMOVED) + """
APIDocumentation = { AddDocumentationTable = function(self, t) _captured = t end }
bit = bit or {
  bor = function(...) local r=0 for _,v in ipairs({...}) do r = r | (v or 0) end return r end,
  band = function(a,b) return (a or 0) & (b or 0) end,
  bxor = function(a,b) return (a or 0) ~ (b or 0) end,
  lshift = function(a,b) return (a or 0) << (b or 0) end,
  rshift = function(a,b) return (a or 0) >> (b or 0) end,
  bnot = function(a) return ~(a or 0) end,
}
-- unknown globals resolve to an infinitely nested, arithmetic-safe proxy
local proxy_mt
proxy_mt = {
  __index = function(t,k) local v = setmetatable({}, proxy_mt); rawset(t,k,v); return v end,
  __call = function() return 0 end,
  __tostring = function() return "0" end,
  __add = function() return 0 end, __sub = function() return 0 end,
  __mul = function() return 0 end, __div = function() return 0 end,
  __band = function() return 0 end, __bor = function() return 0 end,
  __bxor = function() return 0 end, __shl = function() return 0 end,
  __shr = function() return 0 end, __unm = function() return 0 end,
  __eq = function() return false end, __lt = function() return false end,
  __concat = function(a,b) return "0" end, __len = function() return 0 end,
}
setmetatable(_G, {__index = function(t,k)
  local v = setmetatable({}, proxy_mt); rawset(t, k, v); return v
end})
"""

PARAM_FLAGS = ("NeverSecret", "SecretValue", "ConditionalSecret", "NeverSecretContents", "ConditionalSecretContents")
RE_FLAG = re.compile(r"^(Secret|Requires|ChecksForbidden|AddsForbidden|ReturnsNeverSecret|ConstSecretAccessor|CheckAllowInherit)")


def _lupa():
    try:
        import lupa
        from lupa import LuaRuntime
    except ImportError as exc:
        raise RuntimeError("building the API index needs lupa: python -m pip install lupa") from exc
    return lupa, LuaRuntime


def new_runtime(LuaRuntime):
    """A sandboxed runtime with PRELUDE loaded (see the module docstring)."""
    lua = LuaRuntime(unpack_returned_tuples=True, register_eval=False, register_builtins=False)
    lua.execute(PRELUDE)
    return lua


def _lua_to_py(lupa, v):
    if lupa.lua_type(v) == "table":
        keys = list(v.keys())
        if keys and all(isinstance(k, int) for k in keys):
            return [_lua_to_py(lupa, v[k]) for k in sorted(keys)]
        return {k: _lua_to_py(lupa, v[k]) for k in keys}
    return v


def sig(args):
    out = []
    for a in args or []:
        nm = a.get("Name", "?")
        ty = a.get("Type", "?")
        if a.get("InnerType"):
            ty = f"{ty}<{a['InnerType']}>"
        if a.get("Nilable"):
            ty += "?"
        out.append(f"{nm}: {ty}")
    return ", ".join(out)


def lua_literal(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return json.dumps(str(v))


def _registry_lua(reg):
    lines = []
    for root, tables in reg.items():
        lines.append(f"{root} = {root} or {{}}")
        for tname, vals in tables.items():
            body = ", ".join(f"[{json.dumps(str(k))}]={lua_literal(v)}" for k, v in vals.items() if k is not None)
            lines.append(f"{root}[{json.dumps(str(tname))}] = {{ {body} }}")
    return "\n".join(lines)


def build(docs_dir: Path, db_path: Path) -> dict:
    lupa, LuaRuntime = _lupa()
    src_dir = str(docs_dir)
    files = sorted(glob.glob(os.path.join(src_dir, "*.lua")))
    if not files:
        raise FileNotFoundError(f"no .lua files in {docs_dir}")

    def collect(path, enum_lua=""):
        lua = new_runtime(LuaRuntime)
        captured = []
        if enum_lua:
            lua.execute(enum_lua)
        lua.execute(Path(path).read_text(encoding="utf-8-sig"))
        t = lua.globals()._captured
        if t is not None:
            captured.append(_lua_to_py(lupa, t))
        return captured

    def raw_systems(file_list, enum_lua=""):
        ok, bad = [], []
        for f in file_list:
            try:
                for s in collect(f, enum_lua):
                    ok.append((f, s))
            except Exception as e:  # noqa: BLE001 - retried in pass 2, then reported
                bad.append((f, repr(e)))
        return ok, bad

    # pass 1: whatever parses standalone
    pass1, failed = raw_systems(files)

    # an Enum/Constants registry out of pass 1, so dependent files resolve
    reg = {"Enum": {}, "Constants": {}}
    for _f, s in pass1:
        for tb in s.get("Tables", []) or []:
            ttype, nm = tb.get("Type"), tb.get("Name")
            # members live under Fields in current dumps; Values is the older layout
            members = tb.get("Fields") or tb.get("Values") or []
            if ttype == "Enumeration":
                reg["Enum"][nm] = {v.get("Name"): v.get("EnumValue") for v in members}
            elif ttype == "Constants":
                reg["Constants"][nm] = {v.get("Name"): v.get("Value") for v in members}

    # pass 2: retry the failures with the registry loaded
    pass2, errors = raw_systems([f for f, _ in failed], _registry_lua(reg))
    parsed = pass1 + pass2

    records = []
    for f, sysdoc in parsed:
        try:
            base_name = os.path.basename(f).replace("Documentation.lua", "").replace(".lua", "")
            system = sysdoc.get("Name") or base_name
            ns = sysdoc.get("Namespace", "")
            env = sysdoc.get("Environment", "")
            base = os.path.basename(f)

            for fn in sysdoc.get("Functions", []) or []:
                nm = fn.get("Name", "")
                full = f"{ns}.{nm}" if ns else nm
                records.append({
                    "kind": "function", "name": nm, "full": full, "namespace": ns,
                    "system": system, "environment": env,
                    "args": fn.get("Arguments", []), "returns": fn.get("Returns", []),
                    "signature": f"{full}({sig(fn.get('Arguments'))}) -> {sig(fn.get('Returns')) or 'nil'}",
                    "doc": fn.get("Documentation", []),
                    "secret_args": fn.get("SecretArguments"), "secret_returns": fn.get("SecretReturns"),
                    "may_return_nothing": fn.get("MayReturnNothing"),
                    "file": base,
                })

            for ev in sysdoc.get("Events", []) or []:
                nm = ev.get("Name", "")
                lit = ev.get("LiteralName", "")
                records.append({
                    "kind": "event", "name": nm, "full": lit or nm, "literal": lit,
                    "namespace": ns, "system": system, "environment": env,
                    "payload": ev.get("Payload", []),
                    "signature": f"{lit} ({sig(ev.get('Payload')) or 'no payload'})",
                    "doc": ev.get("Documentation", []),
                    "allow_from_insecure": ev.get("AllowFromInsecureCode"),
                    "file": base,
                })

            for tb in sysdoc.get("Tables", []) or []:
                nm = tb.get("Name", "")
                ttype = (tb.get("Type") or "Table")
                # enums + structures keep entries under Fields; Constants usually under Values
                entries = (tb.get("Fields") or []) + (tb.get("Values") or [])
                if ttype == "Enumeration":
                    body = ", ".join(f"{v.get('Name')}={v.get('EnumValue', v.get('Value'))}" for v in entries)
                    signature = f"Enum.{nm} {{ {body} }}"
                elif ttype == "Constants":
                    body = ", ".join(f"{v.get('Name')}={v.get('Value', v.get('EnumValue'))}" for v in entries)
                    signature = f"Constants.{nm} {{ {body} }}"
                else:
                    signature = f"{nm} {{ {sig(entries)} }}"
                records.append({
                    "kind": ttype.lower(), "name": nm, "full": nm,
                    "namespace": ns, "system": system, "environment": env,
                    "fields": entries, "values": entries, "signature": signature,
                    "num_values": tb.get("NumValues"), "min_value": tb.get("MinValue"),
                    "max_value": tb.get("MaxValue"),
                    "doc": tb.get("Documentation", []), "file": base,
                })
        except Exception as e:  # noqa: BLE001
            errors.append((f, repr(e)))

    # Defaults that name a documented constant by bare name
    # (`Default = MAX_RAID_MARKERS`) evaluate to a placeholder table. Read the
    # name from the source line and use the constant's value when exactly one
    # Constants table defines it; otherwise leave the record as it is.
    const_vals = defaultdict(set)
    for _t, vals in reg["Constants"].items():
        for k, v in vals.items():
            const_vals[k].add(json.dumps(v))
    source_cache = {}
    for r in records:
        for key in ("args", "returns", "payload", "fields"):
            entries = r.get(key)
            if not isinstance(entries, list) or r["kind"] in ("enumeration", "constants"):
                continue
            for p in entries:
                if not isinstance(p.get("Default"), (dict, list)):
                    continue
                path = os.path.join(src_dir, r["file"])
                if path not in source_cache:
                    source_cache[path] = Path(path).read_text(encoding="utf-8-sig")
                m = re.search(r'Name = "%s"[^}\n]*Default = ([A-Za-z_]\w*)' % re.escape(p.get("Name", "")),
                              source_cache[path])
                if m and len(const_vals.get(m.group(1), ())) == 1:
                    p["Default"] = json.loads(next(iter(const_vals[m.group(1)])))

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(db_path)
    con.executescript("""
CREATE TABLE api(
  id INTEGER PRIMARY KEY, kind TEXT, name TEXT, full TEXT, namespace TEXT,
  system TEXT, environment TEXT, literal TEXT, signature TEXT, doc TEXT, json TEXT, file TEXT);
CREATE INDEX i_name ON api(name);
CREATE INDEX i_full ON api(full);
CREATE INDEX i_ns ON api(namespace);
CREATE INDEX i_kind ON api(kind);
CREATE INDEX i_sys ON api(system);
CREATE VIRTUAL TABLE api_fts USING fts5(full, name, signature, doc, system, content='api', content_rowid='id', tokenize='unicode61');
""")
    for i, r in enumerate(records, 1):
        doc = " ".join(r.get("doc") or [])
        con.execute("INSERT INTO api VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
            i, r["kind"], r["name"], r["full"], r.get("namespace", ""), r["system"],
            r.get("environment", ""), r.get("literal", ""), r["signature"], doc,
            json.dumps(r, ensure_ascii=False, sort_keys=True), r["file"]))
    con.execute("INSERT INTO api_fts(rowid, full, name, signature, doc, system) "
                "SELECT id, full, name, signature, doc, system FROM api")
    con.commit()

    # Secret flags: separate tables, the api records above are not touched.
    # Pass 3 re-reads every file with the Enum registry loaded so aspect lists
    # resolve to numbers, which are mapped back to their enum names here.
    # A file that does not call AddDocumentationTable has its first local
    # table captured directly.
    full_reg = {"Enum": {}, "Constants": {}}  # from every parsed file, not only pass 1
    for _f, s_ in parsed:
        for tb in s_.get("Tables", []) or []:
            if tb.get("Type") == "Enumeration":
                entries_ = (tb.get("Fields") or []) + (tb.get("Values") or [])
                full_reg["Enum"][tb.get("Name")] = {v.get("Name"): v.get("EnumValue") for v in entries_}
            elif tb.get("Type") == "Constants":
                full_reg["Constants"][tb.get("Name")] = {v.get("Name"): v.get("Value") for v in tb.get("Values", []) or []}
    enum_lua_full = _registry_lua(full_reg)
    inverse = {e: {v: k for k, v in full_reg["Enum"].get(e, {}).items()} for e in ("SecretAspect", "ForbiddenAspect")}

    def collect_any(path, enum_lua):
        lua = new_runtime(LuaRuntime)
        if enum_lua:
            lua.execute(enum_lua)
        src = Path(path).read_text(encoding="utf-8-sig")
        lua.execute(src)
        t = lua.globals()._captured
        if t is None:
            m = re.match(r"\s*local\s+(\w+)\s*=", src)
            if m:
                t = lua.eval(f"(function() {src}\nreturn {m.group(1)} end)()")
        return _lua_to_py(lupa, t) if t is not None else None

    def flag_value(key, v):
        enum = "SecretAspect" if "SecretAspect" in key or key.endswith("ForAspect") or key.endswith("AddAspect") else \
            "ForbiddenAspect" if "ForbiddenAspect" in key else None
        name = lambda n: inverse.get(enum, {}).get(n, n) if enum else n  # noqa: E731
        if v is True:
            return "true"
        if isinstance(v, list):
            parts = []
            for x in v:
                if isinstance(x, dict):
                    parts.append(" ".join(f"{k}={name(x[k]) if k == 'Aspect' else x[k]}" for k in sorted(x)))
                else:
                    parts.append(str(name(x)))
            return ", ".join(parts)
        return str(v)

    flag_rows, predicates, flag_errors = [], [], []
    for f in files:
        sysdoc, err = None, None
        for enum_lua in (enum_lua_full, ""):  # some files only parse without the registry
            try:
                sysdoc = collect_any(f, enum_lua)
                break
            except Exception as e:  # noqa: BLE001
                err = (f, repr(e))
        if sysdoc is None and err:
            flag_errors.append(err)
        if not sysdoc:
            continue
        preds = {p.get("Name") for p in sysdoc.get("Predicates") or []}
        for p in sysdoc.get("Predicates") or []:
            predicates.append((p.get("Name"), p.get("Type"), p.get("FailureMode") or "",
                               " ".join(p.get("Documentation") or [])))
        ns = sysdoc.get("Namespace", "")
        system = sysdoc.get("Name") or os.path.basename(f).replace("Documentation.lua", "")
        entries = [("function", x) for x in sysdoc.get("Functions") or []] + \
                  [("event", x) for x in sysdoc.get("Events") or []] + \
                  [("table", x) for x in sysdoc.get("Tables") or []]
        for kind, x in entries:
            nm = x.get("Name", "")
            full = x.get("LiteralName") or (f"{ns}.{nm}" if ns and kind == "function" else nm)
            for key, v in x.items():
                if isinstance(key, str) and (RE_FLAG.match(key) or key in preds):
                    flag_rows.append((full, system, kind, "", key, flag_value(key, v)))
            for part, plist in (("arg", x.get("Arguments")), ("return", x.get("Returns")),
                                ("payload", x.get("Payload")), ("field", x.get("Fields"))):
                for p in plist or []:
                    for key in PARAM_FLAGS:
                        if p.get(key):
                            flag_rows.append((full, system, kind, f"{part}:{p.get('Name')}", key, "true"))
    con.executescript("""
CREATE TABLE secret_flags(full TEXT, system TEXT, kind TEXT, part TEXT, flag TEXT, value TEXT);
CREATE INDEX sf_full ON secret_flags(full);
CREATE INDEX sf_flag ON secret_flags(flag);
CREATE TABLE secret_predicates(name TEXT PRIMARY KEY, type TEXT, failure_mode TEXT, doc TEXT);
""")
    con.executemany("INSERT INTO secret_flags VALUES(?,?,?,?,?,?)", sorted(flag_rows))
    con.executemany("INSERT OR REPLACE INTO secret_predicates VALUES(?,?,?,?)", sorted(predicates))
    con.commit()

    counts = dict(con.execute("SELECT kind, COUNT(*) FROM api GROUP BY kind ORDER BY 2 DESC").fetchall())
    nsys = con.execute("SELECT COUNT(DISTINCT system) FROM api").fetchone()[0]
    con.close()
    return {"files": len(files), "records": len(records), "systems": nsys,
            "by_kind": counts, "errors": errors[:5], "n_errors": len(errors),
            "secret_flags": len(flag_rows), "secret_flag_errors": flag_errors[:5]}
