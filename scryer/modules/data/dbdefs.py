"""WoWDBDefs, read the way WTL reads it: the fallback when WTL is not running.

WTL builds its relations, column flags and enum mappings from a WoWDBDefs
clone (source-read, wow.tools.local):

- Providers/DBDProvider.cs: every definitions/<Table>.dbd is read with
  DBDefsLib's DBDReader; for each column in the COLUMNS section with a
  foreign key, `Table::Column` is added under `ForeignTable::ForeignColumn`.
  That map is /dbc/relations. It takes no build.
- Controllers/DBC/HeaderController.cs: /dbc/header/<Table>?build= lists the
  table's columns for the build (arrays expanded to Name[i]) and, from the
  COLUMNS section, each one's foreign key, comment and unverified flag
  (a name ending in `?`), plus the columns that reference it.
- Providers/EnumProvider.cs -> DBCD FilesystemEnumProvider: meta/mapping.dbdm
  names the ENUM, FLAGS and COLOR columns; enums/<Name>.dbde and
  flags/<Name>.dbdf hold the entries. /dbc/meta/getMappings?build= keeps an
  entry only when it carries no build tag or its tag matches the build
  (MetaController.EntryMatchesBuild, BuildRange.Contains).

This module reproduces those readers (DBDReader.cs, DBDMReader.cs,
DBDEnumReader.cs, Build.cs, BuildRange.cs in WoWDBDefs/code/C#/DBDefsLib),
including their quirks, so its answers can be compared with WTL's.
`scryer data check-meta` makes that comparison.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# BuildRange.cs presetRanges.
PRESETS = {
    "Pre": ((0, 3, 4, 2953), (0, 12, 0, 3988)),
    "Vanilla": ((1, 0, 0, 3980), (1, 12, 3, 6141)),
    "TBC": ((2, 0, 0, 5610), (2, 4, 3, 8606)),
    "WotLK": ((3, 0, 0, 8120), (3, 3, 5, 12340)),
    "Cata": ((4, 0, 0, 11927), (4, 3, 4, 15595)),
    "MoP": ((5, 0, 1, 15464), (5, 4, 8, 18414)),
    "WoD": ((6, 0, 1, 18125), (6, 2, 4, 21742)),
    "Legion": ((7, 0, 1, 20740), (7, 3, 5, 26972)),
    "BfA": ((8, 0, 1, 25703), (8, 3, 7, 35662)),
    "SL": ((9, 0, 1, 33411), (9, 2, 7, 45745)),
    "DF": ((10, 0, 0, 43342), (10, 2, 7, 55664)),
    "TWW": ((11, 0, 0, 54311), (11, 2, 7, 65299)),
}
META_TYPES = {"FLAGS": 0, "ENUM": 1, "COLOR": 2}   # DBDefsLib/Constants/MetaType.cs


def parse_build(s: str) -> tuple | None:
    parts = s.strip().split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def range_contains(lo: tuple, hi: tuple, b: tuple) -> bool:
    """BuildRange.Contains: componentwise on expansion, major and build; the
    minor field is not compared."""
    return (lo[0] <= b[0] <= hi[0] and lo[1] <= b[1] <= hi[1] and lo[3] <= b[3] <= hi[3])


def parse_range(s: str) -> tuple | None:
    s = s.strip()
    if s in PRESETS:
        return PRESETS[s]
    parts = s.split("-")
    if len(parts) != 2:
        return None
    lo, hi = parse_build(parts[0]), parse_build(parts[1])
    return (lo, hi) if lo and hi else None


# --- .dbd ---------------------------------------------------------------------


@dataclass
class Column:
    type: str
    foreign: str | None      # "Table::Column"
    verified: bool
    comment: str | None


@dataclass
class Field:
    name: str
    arr_len: int             # 0 = not an array
    is_id: bool


@dataclass
class Version:
    builds: list[tuple]
    ranges: list[tuple]
    layouts: list[str]
    fields: list[Field]

    def matches(self, build: tuple) -> bool:
        return build in self.builds or any(range_contains(lo, hi, build) for lo, hi in self.ranges)


@dataclass
class Definition:
    name: str
    columns: dict[str, Column]
    versions: list[Version] = field(default_factory=list)

    def version_for(self, build: tuple | None, layout: str | None = None) -> Version | None:
        """The version block by layout hash, then by build (DBDefsLib Utils)."""
        if layout:
            for v in self.versions:
                if layout.upper() in (h.upper() for h in v.layouts):
                    return v
        if build:
            for v in self.versions:
                if v.matches(build):
                    return v
        return None


def _column_line(line: str) -> tuple[str, Column]:
    cut = min([i for i in (line.find(" "), line.find("<")) if i >= 0], default=-1)
    if cut < 0:
        raise ValueError(f"no type in column line {line!r}")
    ctype = line[:cut]
    foreign = None
    if line.startswith(ctype + "<"):
        inner = line[line.index("<") + 1:line.index(">")]
        parts = inner.split("::")
        if len(parts) == 2:
            foreign = f"{parts[0]}::{parts[1]}"
    first = line.index(" ")
    if line.rfind(" ") == first:
        name = line[first + 1:]
    else:
        name = line[first + 1:line.index(" ", first + 1)]
    verified = not name.endswith("?")
    if not verified:
        name = name[:-1]
    comment = line[line.index("//") + 2:].strip() if "//" in line else None
    return name, Column(ctype, foreign, verified, comment)


def _field_line(line: str) -> Field:
    is_id = False
    if "$" in line:
        a = line.index("$")
        b = line.index("$", a + 1)
        is_id = "id" in line[a + 1:b].split(",")
        line = line[:a] + line[b + 1:]
    if "<" in line:
        line = line[:line.index("<")] + line[line.index(">") + 1:]
    arr = 0
    if "[" in line:
        arr = int(line[line.index("[") + 1:line.index("]")])
        line = line[:line.index("[")] + line[line.index("]") + 1:]
    if "//" in line:
        line = line[:line.index("//")].strip()
    return Field(line.strip(), arr, is_id)


def read_dbd(path: Path, columns_only: bool = False) -> Definition:
    text = Path(path).read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    if not lines or not lines[0].startswith("COLUMNS"):
        raise ValueError(f"{path}: does not start with COLUMNS")
    cols: dict[str, Column] = {}
    i = 1
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip():
            break
        name, col = _column_line(line)
        cols.setdefault(name, col)      # DBDReader skips a duplicate name
    d = Definition(Path(path).stem, cols)
    if columns_only:
        return d
    cur = Version([], [], [], [])

    def flush():
        nonlocal cur
        if cur.builds or cur.ranges or cur.layouts:
            d.versions.append(cur)
        cur = Version([], [], [], [])

    for line in lines[i:]:
        if not line.strip():
            flush()
            continue
        if line.startswith("LAYOUT"):
            cur.layouts += [h.strip() for h in line[7:].split(", ")]
        elif line.startswith("BUILD"):
            for part in line[6:].split(", "):
                if "-" in part:
                    r = parse_range(part)
                    if r:
                        cur.ranges.append(r)
                else:
                    b = parse_build(part)
                    if b:
                        cur.builds.append(b)
        elif line.startswith("COMMENT"):
            continue
        else:
            cur.fields.append(_field_line(line))
    flush()
    return d


# --- mapping.dbdm and the enum/flag files --------------------------------------


@dataclass
class Mapping:
    meta: int
    table: str
    column: str
    arr_index: int | None
    meta_value: str | None
    cond_table: str | None
    cond_column: str | None
    cond_value: str | None


def read_dbdm(path: Path) -> list[Mapping]:
    out = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line:
            continue
        body = line[:line.index("//")] if "//" in line else line
        split = body.split()
        if len(split) < 2:
            raise ValueError(f"{path}:{n}: expected 'META Table::Column'")
        table, _, column = split[1].partition("::")
        arr = None
        if "[" in column and "]" in column:
            arr = int(column[column.index("[") + 1:column.index("]")])
            column = column[:column.index("[")]
        value = split[2] if len(split) >= 3 else None
        ct = cc = cv = None
        if len(split) == 4:
            cond = split[3]
            left, _, cv = cond.partition("=")
            ct, _, cc = left.partition("::")
        out.append(Mapping(META_TYPES[split[0]], table, column, arr, value, ct, cc, cv))
    return out


def read_enum(path: Path, meta: int) -> list[dict]:
    entries = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        builds, ranges = [], []
        if line.startswith("(BUILD "):
            close = line.index(")")
            for part in line[len("(BUILD "):close].split(", "):
                part = part.strip()
                if not part:
                    continue
                r = parse_range(part)
                if r:
                    ranges.append(r)
                elif parse_build(part):
                    builds.append(parse_build(part))
            line = line[close + 1:].lstrip()
        comment = None
        if "//" in line:
            k = line.index("//")
            comment = line[k + 2:].strip()
            line = line[:k].rstrip()
        parts = line.split()
        value_s = parts[0]
        value = int(value_s[2:], 16) if meta == 0 else int(value_s)
        name = line[len(value_s):].lstrip() or None
        entries.append({"value": value, "name": name, "comment": comment,
                        "builds": builds, "ranges": ranges})
    return entries


def entry_matches(entry: dict, build: tuple | None) -> bool:
    """MetaController.EntryMatchesBuild."""
    if build is None or (not entry["builds"] and not entry["ranges"]):
        return True
    if build in entry["builds"]:
        return True
    return any(range_contains(lo, hi, build) for lo, hi in entry["ranges"])


# --- the whole clone ------------------------------------------------------------


class DBDefs:
    """One WoWDBDefs clone. Parses lazily and keeps what it parsed."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.definitions = self.root / "definitions"
        self.meta = self.root / "meta"
        self._files: dict[str, Path] | None = None
        self._defs: dict[str, Definition] = {}
        self._relations: dict[str, list[str]] | None = None
        self._mappings: list[Mapping] | None = None
        self._enums: dict[tuple, list[dict] | None] = {}

    @property
    def available(self) -> bool:
        return self.definitions.is_dir()

    def files(self) -> dict[str, Path]:
        if self._files is None:
            self._files = {}
            if self.definitions.is_dir():
                for e in os.scandir(self.definitions):
                    if e.is_file() and e.name.endswith(".dbd"):
                        self._files[e.name[:-4].lower()] = Path(e.path)
        return self._files

    def names(self) -> list[str]:
        return sorted(p.stem for p in self.files().values())

    def definition(self, table: str) -> Definition | None:
        key = table.lower()
        if key not in self._defs:
            p = self.files().get(key)
            if p is None:
                return None
            self._defs[key] = read_dbd(p)
        return self._defs[key]

    def relations(self) -> dict[str, list[str]]:
        """{"Foreign::Column": ["Table::Column", ...]}, as /dbc/relations."""
        if self._relations is None:
            rel: dict[str, list[str]] = {}
            for key, path in sorted(self.files().items()):
                d = self._defs.get(key) or read_dbd(path, columns_only=True)
                for col, cdef in d.columns.items():
                    if cdef.foreign:
                        rel.setdefault(cdef.foreign, []).append(f"{d.name}::{col}")
            self._relations = rel
        return self._relations

    def relations_to(self, target: str) -> list[str]:
        """DBDProvider.GetRelationsToColumn with fixCase: the table part takes
        the definition file's spelling, the column must match exactly."""
        t, sep, c = target.partition("::")
        if sep:
            p = self.files().get(t.lower())
            if p is not None:
                t = p.stem
            target = f"{t}::{c}"
        return list(self.relations().get(target, []))

    def header(self, table: str, build: tuple | None, layout: str | None = None,
               empty: bool = False) -> dict:
        """What /dbc/header/<table>?build= returns, from the definition alone.

        `empty`: the table has no rows in this build, so WTL lists bare
        column names instead of expanding arrays (HeaderController.cs).
        """
        d = self.definition(table)
        if d is None:
            return {"error": f"Definition for {table}", "headers": [], "fks": {}, "comments": {},
                    "unverifieds": [], "relationsToColumns": {}}
        v = d.version_for(build, layout)
        if v is None:
            return {"error": f"no version block for build {'.'.join(map(str, build or ()))} "
                             f"or layout {layout}", "headers": [], "fks": {}, "comments": {},
                    "unverifieds": [], "relationsToColumns": {}}
        headers, fks, comments, unverified = [], {}, {}, []
        for f in v.fields:
            names = [f.name] if (empty or not f.arr_len) else [f"{f.name}[{i}]" for i in range(f.arr_len)]
            col = d.columns.get(f.name)
            for n in names:
                headers.append(n)
                if col is None:
                    continue
                if col.foreign:
                    fks[n] = col.foreign
                if col.comment is not None:
                    comments[n] = col.comment
                if not col.verified:
                    unverified.append(n)
        rel = {h: r for h in headers if (r := self.relations_to(f"{table}::{h}"))}
        return {"headers": headers, "fks": fks, "comments": comments, "unverifieds": unverified,
                "relationsToColumns": rel, "error": ""}

    def mappings(self) -> list[Mapping]:
        if self._mappings is None:
            p = self.meta / "mapping.dbdm"
            self._mappings = read_dbdm(p) if p.is_file() else []
        return self._mappings

    @staticmethod
    def _base_key(table: str, column: str, arr: int | None) -> str:
        k = f"{table.lower()}::{column.lower()}"
        return f"{k}[{arr}]" if arr is not None else k

    def _cache(self) -> dict[str, list[dict]]:
        """FilesystemEnumProvider.PopulateCache: cache key -> entries, for
        every non-COLOR mapping whose enum/flag file exists."""
        if "cache" not in self._enums:
            files: dict[tuple, list[dict] | None] = {}
            cache: dict[str, list[dict]] = {}
            for m in self.mappings():
                if m.meta == 2:
                    continue
                fk = (m.meta, m.meta_value)
                if fk not in files:
                    sub, ext = ("enums", ".dbde") if m.meta == 1 else ("flags", ".dbdf")
                    p = self.meta / sub / f"{m.meta_value}{ext}"
                    files[fk] = read_enum(p, m.meta) if p.is_file() else None
                if files[fk] is not None:
                    key = self._base_key(m.table, m.column, m.arr_index)
                    if m.cond_table:
                        key += f"@{m.cond_table.lower()}.{(m.cond_column or '').lower()}={m.cond_value}"
                    cache[key] = files[fk]
            self._enums["cache"] = cache
        return self._enums["cache"]

    def _entries(self, m: Mapping) -> list[dict] | None:
        """FilesystemEnumProvider.GetEnumDefinition: the conditional key first,
        then the indexed key, then the bare column."""
        cache = self._cache()
        base = self._base_key(m.table, m.column, m.arr_index)
        if m.cond_table:
            hit = cache.get(f"{base}@{m.cond_table.lower()}.{(m.cond_column or '').lower()}={m.cond_value}")
            if hit is not None:
                return hit
        if m.arr_index is not None:
            hit = cache.get(base)
            return hit if hit is not None else cache.get(self._base_key(m.table, m.column, None))
        return cache.get(base)

    def get_mappings(self, table: str | None = None, build: tuple | None = None) -> list[dict]:
        """What /dbc/meta/getMappings?tableName=&build= returns."""
        out = []
        for m in self.mappings():
            if table and m.table.lower() != table.lower():
                continue
            entries = None
            if m.meta in (0, 1):
                raw = self._entries(m)
                if raw is not None:
                    if build is None:
                        entries = list(raw)
                    else:
                        for e in raw:
                            if entries is None:
                                entries = []
                            if entry_matches(e, build):
                                entries.append(e)
            out.append({
                "meta": m.meta, "tableName": m.table, "columnName": m.column, "arrIndex": m.arr_index,
                "conditionalTable": m.cond_table, "conditionalColumn": m.cond_column,
                "conditionalValue": m.cond_value,
                "entries": None if entries is None else
                [{"value": e["value"], "name": e["name"], "comment": e["comment"]} for e in entries],
            })
        return out
