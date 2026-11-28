"""Supplemental (unofficial) data that fills gaps in Blizzard's generated docs.

Two steps, kept apart so a Blizzard rebuild never needs the network:

    extract(db, supp_dir, ketho_dir, ui_dir, wiki_cache, offline, framexml_label)
        Reads the upstream sources and writes supp_dir/*.json.
          ketho_dir   clone of github.com/Ketho/vscode-wow-api
          ui_dir      a UI source tree holding Interface/AddOns: the client's own
                      files dumped through WTL, or a Gethe/wow-ui-source clone
          wiki_cache  folder of raw warcraft.wiki.gg pages (fetched once, reused)
          offline     never fetch; use only what is already in the wiki cache

    load(db, supp_dir, framexml_url)
        Loads supp_dir/*.json into the supp / supp_fts / supp_meta tables. Run
        it after every index_build.build, which recreates api.db from scratch.

Every record carries a `source` tag (ketho, wiki, framexml, curated) and never
touches the `api` table, which holds Blizzard's documented records only.
Everything written here is facts (names, fields, types, flags) extracted from
the upstream sources, not copied text.
"""
import glob, json, os, re, sqlite3, subprocess, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

import scryer

WIKI = "https://warcraft.wiki.gg/wiki/"
KETHO_URL = "https://github.com/Ketho/vscode-wow-api/blob/{commit}/{path}#L{line}"
USER_AGENT = f"scryer/{scryer.__version__} (offline WoW API index)"

# ---------------------------------------------------------------- helpers


def git_commit(path):
    try:
        return subprocess.check_output(["git", "-C", path, "rev-parse", "HEAD"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def ascii_only(s):
    """Replace the few non-ASCII characters upstream text uses; drop the rest."""
    if s is None:
        return s
    table = {0x2014: "-", 0x2013: "-", 0x2018: "'", 0x2019: "'", 0x201C: '"',
             0x201D: '"', 0x2026: "...", 0x00A0: " ", 0x2192: "->"}
    for k, v in table.items():
        s = s.replace(chr(k), v)
    return s.encode("ascii", "ignore").decode("ascii")


def write_json(supp_dir, name, data, compact=False):
    os.makedirs(supp_dir, exist_ok=True)
    path = os.path.join(supp_dir, name)
    with open(path, "w", encoding="ascii", newline="\n") as fh:
        if compact:  # the large FrameXML file
            json.dump(data, fh, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        else:
            json.dump(data, fh, indent=1, sort_keys=True, ensure_ascii=True)
        fh.write("\n")
    return path


def read_json(supp_dir, name):
    path = os.path.join(supp_dir, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding="ascii") as fh:
        return json.load(fh)


def blizzard_types(db):
    """Type names used in Blizzard signatures, and the names Blizzard defines."""
    used, defined = set(), set()
    for kind, name, js in db.execute("SELECT kind, name, json FROM api"):
        d = json.loads(js)
        if kind in ("structure", "enumeration", "constants", "callbacktype"):
            defined.add(name)
        for key in ("args", "returns", "payload", "fields"):
            if kind in ("enumeration", "constants") and key == "fields":
                continue
            for p in d.get(key) or []:
                for t in (p.get("Type"), p.get("InnerType")):
                    if t:
                        used.add(t)
    return used, defined


# ---------------------------------------------------------------- wiki


class Wiki:
    def __init__(self, cache, offline):
        self.cache, self.offline = cache, offline
        os.makedirs(cache, exist_ok=True)

    def page(self, title):
        """Raw wikitext for a page title, or None if the page does not exist."""
        fn = os.path.join(self.cache, re.sub(r"[^A-Za-z0-9_.-]", "_", title) + ".wiki")
        miss = fn + ".missing"
        if os.path.exists(fn):
            return Path(fn).read_text(encoding="utf-8")
        if os.path.exists(miss) or self.offline:
            return None
        url = WIKI + urllib.parse.quote(title.replace(" ", "_")) + "?action=raw"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        time.sleep(0.5)  # one request at a time, politely
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                text = r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 404:
                open(miss, "w").close()
                return None
            raise
        m = re.match(r"#REDIRECT\s*\[\[([^\]]+)\]\]", text, re.I)
        if m:
            text = self.page(m.group(1))
            if text is None:
                open(miss, "w").close()
                return None
        with open(fn, "w", encoding="utf-8", newline="\n") as fh:  # redirects cached under both titles
            fh.write(text)
        return text

    @staticmethod
    def url(title):
        return WIKI + urllib.parse.quote(title.replace(" ", "_"))


def parse_wiki_structure(name, text):
    """Fields of the table captioned `name` on a wiki Structure page."""
    fields, inside = [], False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|+"):
            inside = line.rstrip("}").rsplit("|", 1)[-1].strip().rstrip("}") == name
            continue
        if not inside:
            continue
        if line.startswith("|}"):
            break
        fm = re.search(r"\{\{apiname\|(\w+)", line)
        tm = re.search(r"\{\{apitype\|([^}]*)\}\}", line)
        if not (fm and tm):
            continue
        parts = [p.strip() for p in tm.group(1).split("|")]
        declared = parts[0]
        nilable = declared.endswith("?")
        ty = declared.rstrip("?")
        secret = [p.split("=", 1)[1] for p in parts[1:] if p.startswith("secret=")]
        fields.append({"name": fm.group(1), "type": ty, "nilable": nilable,
                       "secret": secret[0] if secret else None})
    return fields


# ---------------------------------------------------------------- ketho annotations


def parse_ketho(ketho_dir):
    """Aliases, classes (with fields and parents) and Enum names from the annotations."""
    core = os.path.join(ketho_dir, "Annotations", "Core")
    aliases, classes, enums = {}, {}, set()
    for path in sorted(glob.glob(os.path.join(core, "**", "*.lua"), recursive=True)):
        rel = os.path.relpath(path, ketho_dir).replace("\\", "/")
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        cur = None
        for i, line in enumerate(lines, 1):
            m = re.match(r"---@alias\s+([A-Za-z_]\w*)\s*(.*)$", line)
            if m:
                target = m.group(2).split("#")[0].strip()
                values = []
                j = i
                while j < len(lines) and lines[j].startswith("---|"):
                    v = re.match(r'---\|\s*"([^"]*)"', lines[j])
                    if v:
                        values.append(v.group(1))
                    j += 1
                aliases.setdefault(m.group(1), {"target": target, "values": values, "path": rel, "line": i})
                cur = None
                continue
            m = re.match(r"---@class\s+([A-Za-z_]\w*)\s*(?::\s*(.*))?$", line)
            if m:
                parents = [p.strip() for p in (m.group(2) or "").split(",") if p.strip()]
                cur = classes.setdefault(m.group(1), {"parents": parents, "fields": [], "path": rel, "line": i})
                continue
            m = re.match(r"---@field\s+([A-Za-z_]\w*)(\??)\s+(\S+)", line)
            if m and cur is not None:
                ty = m.group(3)
                nil = bool(m.group(2)) or ty.endswith("?")
                cur["fields"].append({"name": m.group(1), "type": ty.rstrip("?"), "nilable": nil})
                continue
            if not line.startswith("---"):
                cur = None
            m = re.match(r"^Enum\.(\w+)\s*=\s*\{", line)
            if m:
                enums.add(m.group(1))
    return aliases, classes, enums


def ketho_fields(classes, name, seen=None):
    """A class's own fields plus those of its data parents (not mixins)."""
    seen = seen or set()
    if name in seen or name not in classes:
        return []
    seen.add(name)
    out = []
    for p in classes[name]["parents"]:
        if not p.endswith("Mixin"):
            out += ketho_fields(classes, p, seen)
    return out + classes[name]["fields"]


def ketho_mixins(classes, name, seen=None):
    """Mixins a class picks up, directly or through its parents."""
    seen = seen or set()
    if name in seen or name not in classes:
        return []
    seen.add(name)
    out = []
    for p in classes[name]["parents"]:
        out += [p] if p.endswith("Mixin") else ketho_mixins(classes, p, seen)
    return sorted(set(out))


# ---------------------------------------------------------------- phase 4: types


PRIMITIVES = {"any", "bool", "cstring", "luaIndex", "number", "string", "table"}


def lua_type(t):
    """Normalise annotation types to the doc vocabulary used by the index."""
    t = t.replace("boolean", "bool")
    if t.endswith("[]"):
        return "table", t[:-2]
    return t, None


def extract_types(db, ketho_dir, wiki):
    used, defined = blizzard_types(db)
    missing = sorted(t for t in used if t not in defined)
    aliases, classes, enums = parse_ketho(ketho_dir)
    commit = git_commit(ketho_dir)
    systems = {r[0] for r in db.execute("SELECT DISTINCT system FROM api")}
    kurl = lambda c: KETHO_URL.format(commit=commit, path=c["path"], line=c["line"])

    types, structs = [], []
    for t in missing:
        rec = {"name": t}
        cls = classes.get(t)
        # a plain data table: Ketho's structure file, or a FrameXML class built on a *Data class
        is_struct = cls and (cls["path"].endswith("Type/Structure.lua") or (
            "/FrameXML/" in cls["path"] and any(p.endswith("Data") for p in cls["parents"])))
        if t in PRIMITIVES:
            rec.update(category="primitive", detail="Lua value type used by the docs", source="curated")
        elif is_struct:
            rec.update(category="structure", detail="see fields", source="ketho", source_url=kurl(cls))
            structs.append(t)
        elif t in enums:
            rec.update(category="enum", detail=f"Enum.{t} exists in the client's LuaEnum table but not in the generated docs",
                       source="ketho", source_url="https://github.com/Ketho/vscode-wow-api/blob/%s/Annotations/Core/Data/Enum.lua" % commit)
        elif f"{t}API" in systems or f"{t}ObjectAPI" in systems:
            sysn = f"{t}API" if f"{t}API" in systems else f"{t}ObjectAPI"
            rec.update(category="object", detail=f"script object; methods documented under system {sysn} (wowapi.py ns {sysn})",
                       source="curated")
        elif t in aliases:
            a = aliases[t]
            if a["values"]:
                detail = "string enum: " + ", ".join(f'"{v}"' for v in a["values"][:40])
            else:
                detail = f"alias of {a['target'] or '?'}"
            rec.update(category="alias", detail=ascii_only(detail), source="ketho", source_url=kurl(a))
        elif cls:
            parents = ", ".join(cls["parents"]) or "-"
            cat = "widget" if cls["path"].startswith("Annotations/Core/Widget") else "object"
            rec.update(category=cat, detail=f"class, inherits {parents}", source="ketho", source_url=kurl(cls))
        else:
            rec.update(category="unresolved", detail="no upstream source defines it; likely an opaque scalar or ID",
                       source="curated")
        types.append(rec)

    # structures: Ketho fields first, then fields only the wiki has; the wiki
    # also carries per-field secrecy, which Ketho does not.
    extra = {"TooltipDataLine"}  # nested in TooltipData, not named in any signature
    out = []
    for t in sorted(set(structs) | extra):
        cls = classes.get(t)
        fields, conflicts = [], []
        for f in ketho_fields(classes, t):
            ty, inner = lua_type(f["type"])
            fields.append({"name": f["name"], "type": ty, "inner_type": inner, "nilable": f["nilable"],
                           "note": None, "source": "ketho"})
        title = f"Structure {t}"
        wt = wiki.page(title)
        wfields = parse_wiki_structure(t, wt) if wt else []
        byname = {f["name"]: f for f in fields}
        for w in wfields:
            ty, inner = lua_type(w["type"])
            note = f"secret: {w['secret']} (wiki)" if w["secret"] else None
            if w["name"] in byname:
                f = byname[w["name"]]
                if (f["type"], f["inner_type"], f["nilable"]) != (ty, inner, w["nilable"]):
                    conflicts.append(f"{w['name']}: ketho {f['type']}{'?' if f['nilable'] else ''}"
                                     f" vs wiki {ty}{'?' if w['nilable'] else ''}")
                if note:
                    f["note"] = note
            else:
                fields.append({"name": w["name"], "type": ty, "inner_type": inner, "nilable": w["nilable"],
                               "note": note, "source": "wiki"})
        if not fields:
            continue
        primary = "ketho" if cls else "wiki"
        out.append({
            "name": t, "fields": sorted(fields, key=lambda f: f["name"].lower()),
            "source": primary,
            "source_url": kurl(cls) if cls else Wiki.url(title),
            "also_from": [Wiki.url(title)] if cls and wfields else [],
            "conflicts": conflicts,
            "mixins": ketho_mixins(classes, t),
        })
    return types, out


# ---------------------------------------------------------------- phase 5: FrameXML
#
# Only files the Forever client loads are read. The Forever branch serves many
# game types from one tree; Forever's own type is `camelot`, and it belongs to
# the `mainline` family, so a toc line gated to either of those loads, and
# [Family] / [Game] folders resolve to Mainline / Camelot.

GAME_TOKENS = {"camelot", "mainline"}
FAMILY_DIR, GAME_DIR = "Mainline", "Camelot"
RE_DIRECTIVE = re.compile(r"\[(\w+)(?:\s+([^\]]*))?\]")
SKIP_ADDON_PREFIXES = ("Blizzard_Deprecated",)  # re-create replaced globals; never "known"
ENGINE_FRAMES = ("UIParent", "WorldFrame")
UI_URL = "https://github.com/Gethe/wow-ui-source/blob/{commit}/Interface/AddOns/{path}#L{line}"


def loads_here(directives):
    """True if a toc line's [...] directives let it load in the Forever game client."""
    for key, val in directives:
        toks = {t.lower() for t in re.split(r"[,\s]+", val or "") if t}
        if key == "AllowLoadGameType" and not toks & GAME_TOKENS:
            return False
        if key == "ExcludeLoadGameType" and toks & GAME_TOKENS:
            return False
        if key == "AllowLoad" and toks == {"glue"}:
            return False
    return True


def toc_load_list(addon_dir):
    """Files (absolute paths) an addon's toc loads in the Forever game client."""
    name = os.path.basename(addon_dir)
    tocs = sorted(glob.glob(os.path.join(addon_dir, "*.toc")))
    toc = os.path.join(addon_dir, name + ".toc")
    if toc not in tocs:
        if not tocs:
            return []
        toc = tocs[0]
    files = []
    for raw in Path(toc).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("##"):
            key, _, val = line[2:].partition(":")
            key, val = key.strip(), val.strip()
            head = val.split("[")[0].strip().lower()
            dirs = RE_DIRECTIVE.findall(val)
            if key == "AllowLoad" and head == "glue" and loads_here(dirs):
                return []
            if key == "AllowLoadGameType":
                toks = {t.lower() for t in re.split(r"[,\s]+", head) if t}
                if not toks & GAME_TOKENS:
                    return []
            continue
        if line.startswith("#"):
            continue
        m = re.match(r"^((?:\[(?:Family|Game)\][\\/])?[^\[]+?)\s*((?:\[[^\]]*\]\s*)*)$", line)
        if not m:
            continue
        path, rest = m.group(1).strip(), m.group(2)
        if not loads_here(RE_DIRECTIVE.findall(rest)):
            continue
        path = path.replace("[Family]", FAMILY_DIR).replace("[Game]", GAME_DIR).replace("\\", "/")
        files.append(os.path.normpath(os.path.join(addon_dir, path)))
    return files


def strip_lua_comments(src):
    """Blank out comments, keeping line numbers. Strings are left alone."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            out.append(src[i:j + 1])
            i = j + 1
            continue
        if src.startswith("--", i):
            m = re.match(r"--\[(=*)\[", src[i:])
            if m:
                end = src.find("]" + m.group(1) + "]", i)
                end = n if end < 0 else end + len(m.group(1)) + 2
            else:
                end = src.find("\n", i)
                end = n if end < 0 else end
            out.append(re.sub(r"[^\n]", " ", src[i:end]))
            i = end
            continue
        m = re.match(r"\[(=*)\[", src[i:])
        if m:
            end = src.find("]" + m.group(1) + "]", i)
            end = n if end < 0 else end + len(m.group(1)) + 2
            out.append(src[i:end])
            i = end
            continue
        out.append(c)
        i += 1
    return "".join(out)


RE_FN = re.compile(r"^function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)")
RE_FN_MEMBER = re.compile(r"^function\s+([A-Za-z_]\w*)([.:])([A-Za-z_]\w*)\s*\(([^)]*)\)")
RE_ASSIGN_FN = re.compile(r"^([A-Za-z_]\w*)\s*=\s*function\s*\(([^)]*)\)")
RE_ASSIGN_MEMBER_FN = re.compile(r"^([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*=\s*function\s*\(([^)]*)\)")
RE_TABLE = re.compile(r"^([A-Za-z_]\w*)\s*=\s*(?:\{|\1\s+or\s+\{|CreateFromMixins\s*\(([^)]*)\)|"
                      r"Mixin\s*\(\s*\{\s*\}\s*,([^)]*)\)|CreateAndInitFromMixin\s*\(\s*(\w+))")
RE_ALIAS = re.compile(r"^([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*;?\s*$")
RE_LOCAL = re.compile(r"^local\s+(?:function\s+)?([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)")
RE_CREATEFRAME = re.compile(r"\bCreateFrame\s*\(\s*[\"'](\w+)[\"']\s*,\s*[\"']([A-Za-z_]\w*)[\"']"
                            r"(?:\s*,\s*[^,)]+)?(?:\s*,\s*[\"']([^\"']+)[\"'])?")


def params_of(raw):
    return [p.strip() for p in raw.split(",") if p.strip()]


def mixin_list(raw):
    return [p.strip() for p in (raw or "").split(",") if re.fullmatch(r"[A-Za-z_]\w*", p.strip() or "")]


def scan_lua(path, rel, fx):
    src = strip_lua_comments(Path(path).read_text(encoding="utf-8-sig", errors="replace"))
    lines = src.split("\n")
    local = set()
    for ln, line in enumerate(lines, 1):
        m = RE_LOCAL.match(line)
        if m:
            local.update(x.strip() for x in m.group(1).split(","))
            continue
        ref = f"{rel}:{ln}"
        m = RE_FN_MEMBER.match(line)
        if m:
            tbl, sep, meth, ps = m.groups()
            if tbl not in local:
                fx.add_method(tbl, meth, sep, params_of(ps), ref)
            continue
        m = RE_FN.match(line) or RE_ASSIGN_FN.match(line)
        if m and m.group(1) not in local:
            fx.add_function(m.group(1), params_of(m.group(2)), ref)
            continue
        m = RE_ASSIGN_MEMBER_FN.match(line)
        if m and m.group(1) not in local:
            fx.add_method(m.group(1), m.group(2), ".", params_of(m.group(3)), ref)
            continue
        m = RE_ALIAS.match(line)
        if m and m.group(1) not in local and m.group(2) not in ("nil", "true", "false"):
            fx.aliases.setdefault(m.group(1), (m.group(2), ref))
            continue
        m = RE_TABLE.match(line)
        if m and m.group(1) not in local:
            fx.add_table(m.group(1), mixin_list(m.group(2) or m.group(3) or m.group(4)), ref)
        for fm in RE_CREATEFRAME.finditer(line):
            ftype, fname, templ = fm.groups()
            fx.add_frame(fname, ftype, mixin_list(templ), [], [], ref, created_in_lua=True)


class Node:
    __slots__ = ("tag", "attrs", "line", "children")

    def __init__(self, tag, attrs, line):
        self.tag, self.attrs, self.line, self.children = tag, attrs, line, []


def parse_xml(path):
    import xml.parsers.expat
    root = Node("#doc", {}, 0)
    stack = [root]
    p = xml.parsers.expat.ParserCreate()

    def start(tag, attrs):
        n = Node(tag.split(":")[-1], attrs, p.CurrentLineNumber)
        stack[-1].children.append(n)
        stack.append(n)

    def end(_tag):
        stack.pop()

    p.StartElementHandler, p.EndElementHandler = start, end
    p.Parse(Path(path).read_bytes(), True)
    return root


OBJECT_ATTRS = ("name", "parentKey", "parentArray", "inherits", "mixin", "secureMixin", "virtual", "intrinsic")
WIDGET_TAGS = set("""Frame Button CheckButton StatusBar Slider EditBox ScrollFrame MessageFrame
ScrollingMessageFrame SimpleHTML Cooldown GameTooltip Model PlayerModel DressUpModel ModelScene
ColorSelect Minimap MovieFrame Browser EventFrame EventButton EventEditBox EventScrollFrame ItemButton
DropdownButton ContainedAlertFrame CinematicModel TabardModel UnitPositionFrame ArchaeologyDigSiteFrame
QuestPOIFrame ScenarioPOIFrame FogOfWarFrame OffScreenFrame WorldFrame MapScene Checkbox ModelFFX
AnimationGroup Texture MaskTexture FontString Line Alpha Scale LineScale Translation LineTranslation
Rotation Path ControlPoint FlipBook TextureCoordTranslation VertexColor Actor ModelSceneActor
ButtonText NormalTexture PushedTexture DisabledTexture HighlightTexture CheckedTexture
DisabledCheckedTexture ThumbTexture BarTexture SwipeTexture EdgeTexture BlingTexture NormalFont
Font FontFamily""".split())


def is_object(n, widget_tags):
    return n.tag in widget_tags or any(k in n.attrs for k in OBJECT_ATTRS)


def attr_list(n, key):
    return mixin_list(n.attrs.get(key, ""))


def scan_xml(path, rel, fx, widget_tags):
    try:
        root = parse_xml(path)
    except Exception as e:  # malformed file: record and move on
        fx.errors.append(f"{rel}: {e}")
        return []
    includes = []

    def fields_of(owner):
        """parentKey / parentArray children that attach to `owner`."""
        out = []

        def walk(n):
            for ch in n.children:
                if is_object(ch, widget_tags):
                    key = ch.attrs.get("parentKey") or ch.attrs.get("parentArray")
                    if key:
                        out.append({"name": key, "type": ch.tag, "inherits": attr_list(ch, "inherits"),
                                    "array": "parentArray" in ch.attrs and "parentKey" not in ch.attrs,
                                    "line": ch.line})
                else:
                    walk(ch)
        walk(owner)
        return out

    def visit(n, parent_name, in_template):
        if n.tag in ("Include", "Script") and n.attrs.get("file"):
            includes.append(os.path.normpath(os.path.join(os.path.dirname(path), n.attrs["file"].replace("\\", "/"))))
            return
        name = n.attrs.get("name")
        virtual = n.attrs.get("virtual", "").lower() == "true" or n.attrs.get("intrinsic", "").lower() == "true"
        if is_object(n, widget_tags) and name:
            if "$parent" in name or "$Parent" in name:
                name = None if (in_template or not parent_name) else re.sub(r"\$[Pp]arent", parent_name, name)
            if name and not (in_template and not virtual):
                ref = f"{rel}:{n.line}"
                mixins = attr_list(n, "mixin") + attr_list(n, "secureMixin")
                if n.tag in ("Font", "FontFamily"):
                    fx.add_font(name, n.tag, attr_list(n, "inherits"), ref)
                elif virtual:
                    fx.add_template(name, n.tag, attr_list(n, "inherits"), mixins, fields_of(n), ref,
                                    intrinsic=n.attrs.get("intrinsic", "").lower() == "true")
                else:
                    fx.add_frame(name, n.tag, attr_list(n, "inherits"), mixins, fields_of(n), ref)
            if name:
                parent_name = name
        in_template = in_template or virtual
        for ch in n.children:
            visit(ch, parent_name, in_template)

    for top in root.children:
        visit(top, None, False)
    return includes


class FrameXML:
    def __init__(self):
        self.functions, self.tables, self.frames, self.templates, self.fonts = {}, {}, {}, {}, {}
        self.errors, self.files, self.aliases = [], [], {}

    def add_function(self, name, params, ref, alias_of=None):
        f = self.functions.setdefault(name, {"name": name, "params": params, "ref": ref, "defs": 0})
        f["defs"] += 1
        if alias_of and "alias_of" not in f:
            f["alias_of"] = alias_of

    def resolve_aliases(self):
        """`A = B` at file scope: A becomes a function or table if B is one."""
        changed = True
        while changed:
            changed = False
            for name, (target, ref) in self.aliases.items():
                if name in self.functions or name in self.tables:
                    continue
                if target in self.functions:
                    self.add_function(name, self.functions[target]["params"], ref, alias_of=target)
                elif target in self.tables:
                    self.add_table(name, [target], ref)
                elif "." in target:
                    tbl, _, meth = target.partition(".")
                    m = self.tables.get(tbl, {}).get("methods", {}).get(meth)
                    if not m:
                        continue
                    self.add_function(name, m["params"], ref, alias_of=target)
                else:
                    continue
                changed = True

    def add_table(self, name, mixins, ref):
        t = self.tables.setdefault(name, {"name": name, "mixins": [], "methods": {}, "ref": ref})
        if not t["ref"]:
            t["ref"] = ref
        for m in mixins:
            if m not in t["mixins"]:
                t["mixins"].append(m)

    def add_method(self, tbl, meth, sep, params, ref):
        t = self.tables.setdefault(tbl, {"name": tbl, "mixins": [], "methods": {}, "ref": ""})
        t["methods"].setdefault(meth, {"name": meth, "sep": sep, "params": params, "ref": ref})

    def add_frame(self, name, tag, inherits, mixins, fields, ref, created_in_lua=False):
        self.frames.setdefault(name, {"name": name, "tag": tag, "inherits": inherits, "mixins": mixins,
                                      "fields": fields, "ref": ref, "lua": created_in_lua})

    def add_template(self, name, tag, inherits, mixins, fields, ref, intrinsic=False):
        self.templates.setdefault(name, {"name": name, "tag": tag, "inherits": inherits, "mixins": mixins,
                                         "fields": fields, "ref": ref, "intrinsic": intrinsic})

    def add_font(self, name, tag, inherits, ref):
        self.fonts.setdefault(name, {"name": name, "tag": tag, "inherits": inherits, "ref": ref})


def resolve_chain(templates, rec):
    """Inherited template chain, merged mixins and fields (own fields win)."""
    chain, seen, order = [], set(), list(rec["inherits"])
    while order:
        t = order.pop(0)
        if t in seen:
            continue
        seen.add(t)
        chain.append(t)
        if t in templates:
            order.extend(templates[t]["inherits"])
    mixins = list(rec["mixins"])
    fields = [dict(f, **{"from": ""}) for f in rec["fields"]]
    have = {f["name"] for f in fields}
    for t in chain:
        tr = templates.get(t)
        if not tr:
            continue
        mixins += [m for m in tr["mixins"] if m not in mixins]
        for f in tr["fields"]:
            if f["name"] not in have:
                have.add(f["name"])
                fields.append(dict(f, **{"from": t}))
    return chain, mixins, fields


def extract_framexml(ui_dir):
    addons_dir = os.path.join(ui_dir, "Interface", "AddOns")
    fx = FrameXML()
    todo, seen, skipped = [], set(), []
    for addon in sorted(os.listdir(addons_dir)):
        adir = os.path.join(addons_dir, addon)
        if not os.path.isdir(adir):
            continue
        if addon.startswith(SKIP_ADDON_PREFIXES) or addon == "Blizzard_APIDocumentationGenerated":
            skipped.append(addon)
            continue
        todo += toc_load_list(adir)
    # intrinsic tags first, so anonymous uses of them count as objects
    widget_tags = set(WIDGET_TAGS)
    for path in glob.glob(os.path.join(addons_dir, "**", "*.xml"), recursive=True):
        for m in re.finditer(r'<(\w+)\s[^>]*name="(\w+)"[^>]*intrinsic="true"', Path(path).read_text(encoding="utf-8", errors="replace")):
            widget_tags.add(m.group(2))
    while todo:
        path = todo.pop(0)
        if path in seen or not os.path.exists(path):
            continue
        seen.add(path)
        rel = os.path.relpath(path, addons_dir).replace("\\", "/")  # refs are relative to Interface/AddOns
        fx.files.append(rel)
        if path.lower().endswith(".lua"):
            scan_lua(path, rel, fx)
        elif path.lower().endswith(".xml"):
            todo[0:0] = scan_xml(path, rel, fx, widget_tags)
    fx.resolve_aliases()
    # frames the client itself creates: referenced everywhere, defined in no source file
    for name in ENGINE_FRAMES:
        if name not in fx.frames:
            word = re.compile(r"\b" + name + r"\b")
            used = 0
            for rel in fx.files:
                with open(os.path.join(addons_dir, rel), encoding="utf-8", errors="replace") as fh:
                    used += bool(word.search(fh.read()))
            fx.frames[name] = {"name": name, "tag": "Frame", "inherits": [], "mixins": [], "fields": [],
                               "ref": "", "lua": False, "curated": used}
    return fx, skipped


def framexml_json(fx, commit):
    out = {"commit": commit, "files_scanned": len(fx.files), "parse_errors": fx.errors,
           "functions": sorted(fx.functions.values(), key=lambda r: r["name"]),
           "fonts": sorted(fx.fonts.values(), key=lambda r: r["name"])}
    tables = []
    for t in sorted(fx.tables.values(), key=lambda r: r["name"]):
        if not t["methods"] and not t["mixins"] and not t["name"].endswith("Mixin"):
            continue  # plain data tables: not useful as lookups
        tables.append({"name": t["name"], "mixins": t["mixins"], "ref": t["ref"],
                       "methods": sorted(t["methods"].values(), key=lambda m: m["name"])})
    out["tables"] = tables
    for key, src in (("templates", fx.templates), ("frames", fx.frames)):
        recs = []
        for r in sorted(src.values(), key=lambda r: r["name"]):
            rec = dict(r,
                       fields=[{k: v for k, v in f.items() if k != "line" and v} for f in r["fields"]])
            recs.append({k: v for k, v in rec.items() if v not in ([], False, "")})
        out[key] = recs
    return out


# ---------------------------------------------------------------- phase 6: handlers, legacy forms
#
# Facts only: names, argument names/types, forms, removal patch. Wiki prose is
# not copied.

RE_APITYPE = re.compile(r"\{\{apitype\|([^}]*)\}\}")
RE_API = re.compile(r"\{\{api\|([^}]*)\}\}")


def wiki_section(text, title):
    m = re.search(r"^==\s*" + title + r"\s*==\s*$(.*?)(?=^==[^=]|\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def wiki_param_lines(text, wiki, depth=0):
    """(name, type, nilable) from `;name : {{apitype|T}}` style lines, following {{:Page}} transclusions."""
    out = []
    for line in text.splitlines():
        t = re.match(r"^\s*\{\{:([^}|]+)\}\}\s*$", line)
        if t and depth < 2:
            sub = wiki.page(t.group(1).strip())
            if sub:
                out += wiki_param_lines(sub, wiki, depth + 1)
            continue
        m = re.match(r"^\s*:?\s*;\s*([A-Za-z_][\w]*|\.\.\.)\s*:\s*(.*)$", line)
        if not m:
            continue
        name, rest = m.group(1), m.group(2)
        ty, nil = "?", False
        at = RE_APITYPE.search(rest)
        ap = RE_API.search(rest)
        if at:  # {{apitype|T|nilable}}: first value is the type
            vals = [p.strip() for p in at.group(1).split("|") if "=" not in p]
            ty = vals[0] if vals else "?"
            nil = ty.endswith("?") or "nilable" in vals[1:]
        elif ap:  # {{api|t=o|Button}}: last value is the type
            vals = [p.strip() for p in ap.group(1).split("|") if "=" not in p]
            ty = vals[-1] if vals else "?"
        elif name == "...":
            ty = "..."
        out.append({"name": name, "type": ascii_only(ty.rstrip("?").replace("boolean", "bool")), "nilable": nil})
    return out


def parse_forms(text, name):
    """Call forms from {{apisig|...}}: lists of argument names, optional ones marked '?'."""
    m = re.search(r"\{\{apisig\|(.*?)\}\}\s*$", text, re.S | re.M)
    body = m.group(1) if m else text[:2000]
    forms = []
    for fm in re.finditer(r"(?<![\w.:])" + re.escape(name) + r"\s*\(([^)]*)\)", body):
        args, optional = [], False
        for tok in re.findall(r"\[|\]|\.\.\.|[A-Za-z_]\w*", fm.group(1)):
            if tok == "[":
                optional = True
            elif tok == "]":
                optional = False
            else:
                args.append(tok + ("?" if optional else ""))
        if args not in forms:
            forms.append(args)
    return forms


def wiki_category(wiki, title):
    """Page titles in a wiki category (cached as one JSON file)."""
    fn = os.path.join(wiki.cache, "category_" + re.sub(r"[^A-Za-z0-9_.-]", "_", title) + ".json")
    if os.path.exists(fn):
        return json.load(open(fn, encoding="utf-8"))
    if wiki.offline:
        return []
    titles, cont = [], {}
    while True:
        q = {"action": "query", "list": "categorymembers", "cmtitle": "Category:" + title,
             "cmlimit": "500", "format": "json"}
        q.update(cont)
        url = "https://warcraft.wiki.gg/api.php?" + urllib.parse.urlencode(q)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        time.sleep(0.5)
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
        titles += [m["title"] for m in d["query"]["categorymembers"]]
        if "continue" not in d:
            break
        cont = {"cmcontinue": d["continue"]["cmcontinue"]}
    with open(fn, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(titles, fh)
    return titles


def ketho_handlers(ketho_dir):
    """Script handler name -> widget types that accept it (Ketho ScriptType.lua)."""
    path = os.path.join(ketho_dir, "Annotations", "Core", "Widget", "UIType", "ScriptType.lua")
    owners, alias = {}, None
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"---@alias\s+(\w+)\s*(.*)$", line)
        if m:
            alias = m.group(1)
            for h in re.findall(r'"(On\w+|PreClick|PostClick)"', m.group(2)):
                owners.setdefault(h, set()).add(alias.replace("Script", "", 1) or "ScriptObject")
            continue
        m = re.match(r'---\|\s*"(\w+)"\s*(?:#\s*(\w+))?', line)
        if m:
            owners.setdefault(m.group(1), set()).add(m.group(2) or (alias or "").replace("Script", "", 1))
    return {h: sorted(o for o in ws if o) for h, ws in owners.items()
            if re.match(r"(On[A-Z]|PreClick$|PostClick$)", h)}


def extract_handlers(ketho_dir, wiki):
    out = []
    for h, widgets in sorted(ketho_handlers(ketho_dir).items()):
        title = f"UIHANDLER {h}"
        text = wiki.page(title)
        rec = {"name": h, "widgets": widgets, "source": "ketho", "source_url": "", "args": None}
        if text:
            sig = re.search(r"^\s*\(([^)]*)\)\s*$", text, re.M)
            args = wiki_param_lines(wiki_section(text, "(?:Arguments|Payload)"), wiki)
            if not args and sig:
                args = [{"name": a.strip(), "type": "?", "nilable": False} for a in sig.group(1).split(",") if a.strip()]
            rec.update(source="wiki", source_url=Wiki.url(title), args=args)
        out.append(rec)
    return out


def extract_legacy(db, wiki):
    """Legacy global forms for names that MOVED into a C_* namespace."""
    g = {r[0] for r in db.execute("SELECT name FROM api WHERE kind='function' AND namespace=''")}
    moved = {}
    for name, full in db.execute("SELECT name, full FROM api WHERE kind='function' AND namespace LIKE 'C_%'"):
        if name not in g:
            moved.setdefault(name, []).append(full)
    titles = set()
    for cat in ("Deprecated API", "Deprecated API/removed", "API functions/Removed"):
        titles |= set(wiki_category(wiki, cat))
    out, done = [], set()
    for t in sorted(titles):
        name = t[4:] if t.startswith(("API ", "API:")) else None
        if name in done:
            continue
        if not name or name not in moved:
            continue
        text = wiki.page(t)
        if not text:
            continue
        dep = re.search(r"\{\{(deprecatedapi|removedapi)\|?([^}]*)\}\}", text)
        if not dep:
            continue  # only pages the wiki itself marks deprecated or removed
        info = dict(p.split("=", 1) for p in (dep.group(2).split("|") if dep else []) if "=" in p)
        # same bare name can exist in several namespaces; keep the ones the page names, if any
        named = [f for f in moved[name] if f in text]
        out.append({
            "name": name, "forms": parse_forms(text, name),
            "args": wiki_param_lines(wiki_section(text, "Arguments"), wiki),
            "returns": wiki_param_lines(wiki_section(text, "Returns"), wiki),
            "deprecated_in": ascii_only(info.get("patch", "")), "removed_in": ascii_only(info.get("removed", "")),
            "replaced_by": sorted(named or moved[name]), "source": "wiki", "source_url": Wiki.url(t),
        })
        done.add(name)
    return out


def extract_hooksecurefunc(wiki):
    title = "API hooksecurefunc"
    text = wiki.page(title)
    if not text:
        return None
    return {"name": "hooksecurefunc", "forms": parse_forms(text, "hooksecurefunc"),
            "args": wiki_param_lines(wiki_section(text, "Arguments"), wiki),
            "source": "wiki", "source_url": Wiki.url(title)}


# ---------------------------------------------------------------- phase 7: GlobalStrings, colors
#
# Names only: the values (enUS text, RGB) are not stored. The names feed
# scan_addon's known set and exact get/fx lookups.

GLOBALSTRING_NOTE = "retail snapshot (June 2026), may differ on Forever; value not stored"


def extract_globals(ketho_dir):
    """GlobalString and color global names from Ketho's data files."""
    path = os.path.join(ketho_dir, "src", "data", "globalstring", "enUS.ts")
    strings = []
    if os.path.exists(path):
        text = Path(path).read_text(encoding="utf-8")
        # keys are quoted only when they are not identifiers; values are String.raw`...`
        for m in re.finditer(r'^\t"?([^"\n:]+)"?: String\.raw`', text, re.M):
            if re.fullmatch(r"[A-Za-z_]\w*", m.group(1)):
                strings.append(m.group(1))
    colors = []
    cpath = os.path.join(ketho_dir, "Annotations", "Core", "Type", "GlobalColors.lua")
    for line in Path(cpath).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z_]\w*)\s*=\s*CreateColor\(", line)
        if m:
            colors.append(m.group(1))
    commit = git_commit(ketho_dir)
    return {"strings": sorted(set(strings)), "colors": sorted(set(colors)),
            "strings_url": f"https://github.com/Ketho/vscode-wow-api/blob/{commit}/src/data/globalstring/enUS.ts",
            "colors_url": f"https://github.com/Ketho/vscode-wow-api/blob/{commit}/Annotations/Core/Type/GlobalColors.lua"}


def global_records(supp_dir):
    d = read_json(supp_dir, "globals.json")
    if not d:
        return []
    out = []
    # rows carry only name, kind and source; URL and notes live in supp_meta
    # and are added by wowapi.py at display time (24k rows, kept small)
    for kind, names in (("globalstring", d["strings"]), ("color", d["colors"])):
        for name in names:
            out.append({"kind": kind, "name": name, "full": name, "namespace": "", "system": "",
                        "signature": name, "doc": "", "source": "ketho", "source_url": "",
                        "source_ref": "", "data": {}})
    return out


# ---------------------------------------------------------------- engine globals (Ketho Data/Wiki.lua)


def extract_engine_globals(ketho_dir, db, framexml_functions, legacy_names, other_supp=()):
    """Wiki-documented global functions the generated docs omit.

    Excluded: names Blizzard documents as globals, MOVED targets the wiki marks
    as replaced (a LEGACY record exists for them), and names FrameXML already
    defines (the Forever source wins). A name that merely shares its bare name
    with an unrelated C_* function (CreateFrame vs C_PingSecure.CreateFrame) is
    kept with a note; scan_addon still reports a bare call to it as MOVED,
    because it checks MOVED before VERIFY."""
    path = os.path.join(ketho_dir, "Annotations", "Core", "Data", "Wiki.lua")
    blizzard = {r[0] for r in db.execute("SELECT name FROM api WHERE kind='function' AND namespace=''")}
    moved = {}
    for n, full in db.execute("SELECT name, full FROM api WHERE kind='function' AND namespace LIKE 'C_%'"):
        moved.setdefault(n, []).append(full)
    out, skipped = [], {"blizzard": 0, "moved_target_legacy": 0, "framexml": 0, "other_supplemental": 0}
    doc, params, returns = None, [], []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"---\[Documentation\]\((\S+)\)", line)
        if m:
            doc, params, returns = m.group(1), [], []
            continue
        m = re.match(r"---@param\s+([A-Za-z_]\w*|\.\.\.)(\??)\s+(\S+)", line)
        if m:
            ty = m.group(3)
            ty = ty.replace("`", "")  # LuaLS generic markers
            params.append({"name": m.group(1), "type": ty.rstrip("?").replace("boolean", "bool"),
                           "nilable": bool(m.group(2)) or ty.endswith("?")})
            continue
        m = re.match(r"---@return\s+(\S+)(?:\s+([A-Za-z_]\w*))?", line)
        if m:
            ty = m.group(1)
            returns.append({"name": m.group(2) or f"result{len(returns) + 1}",
                            "type": ty.rstrip("?").replace("boolean", "bool"), "nilable": ty.endswith("?")})
            continue
        m = re.match(r"function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)", line)
        if m:
            name = m.group(1)
            if name in blizzard:
                skipped["blizzard"] += 1
            elif name in moved and name in legacy_names:
                skipped["moved_target_legacy"] += 1
            elif name in framexml_functions:
                skipped["framexml"] += 1
            elif name in other_supp:
                skipped["other_supplemental"] += 1
            else:
                names = [p.strip() for p in m.group(2).split(",") if p.strip()]
                if not params:
                    params = [{"name": p, "type": "?", "nilable": False} for p in names]
                out.append({"name": name, "args": params, "returns": returns, "url": ascii_only(doc or ""),
                            "same_name_in": sorted(moved.get(name, []))})
            doc, params, returns = None, [], []
            continue
        if not line.startswith("---"):
            doc, params, returns = None, [], []
    return {"functions": sorted(out, key=lambda r: r["name"]), "skipped": skipped,
            "file_url": f"https://github.com/Ketho/vscode-wow-api/blob/{git_commit(ketho_dir)}/Annotations/Core/Data/Wiki.lua"}


def engine_global_records(supp_dir):
    d = read_json(supp_dir, "engine_globals.json")
    if not d:
        return []
    out = []
    for f in d["functions"]:
        sig = f"{f['name']}({', '.join(a['name'] for a in f['args'])})"
        if f["returns"]:
            sig += " -> " + ", ".join(f"{r['name']}: {r['type']}{'?' if r['nilable'] else ''}" for r in f["returns"])
        out.append({"kind": "function", "name": f["name"], "full": f["name"], "namespace": "", "system": "",
                    "signature": sig, "doc": camel_words(f["name"]), "source": "ketho-wiki",
                    "source_url": f["url"] or d["file_url"], "source_ref": "",
                    "data": {"args": f["args"], "returns": f["returns"],
                             "notes": ["engine global documented on the wiki (retail); not in Blizzard's generated docs"]
                             + ([f"unrelated namespaced function with the same name: {', '.join(f['same_name_in'])};"
                                 " scan_addon reports a bare call as MOVED - verify which one you mean"]
                                if f.get("same_name_in") else [])}})
    return out


def camel_words(name):
    return " ".join(w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name))


# ---------------------------------------------------------------- load


def fmt_sig_fields(fields):
    parts = []
    for f in fields:
        ty = f["type"] + (f"<{f['inner_type']}>" if f.get("inner_type") else "")
        parts.append(f"{f['name']}: {ty}{'?' if f.get('nilable') else ''}")
    return ", ".join(parts)


def records(supp_dir):
    """Every supplemental record, in the shape the index stores."""
    out = []
    for s in read_json(supp_dir, "structures.json") or []:
        out.append({
            "kind": "structure", "name": s["name"], "full": s["name"], "namespace": "", "system": "",
            "signature": f"{s['name']} {{ {fmt_sig_fields(s['fields'])} }}",
            "doc": camel_words(s["name"]), "source": s["source"], "source_url": s["source_url"], "source_ref": "",
            "data": s,
        })
    for t in read_json(supp_dir, "types.json") or []:
        if t["category"] == "structure":
            continue  # the structure record above describes it
        out.append({
            "kind": "typeinfo", "name": t["name"], "full": t["name"], "namespace": "", "system": "",
            "signature": f"{t['name']}: {t['category']} - {t['detail']}",
            "doc": t["detail"], "source": t["source"], "source_url": t.get("source_url", ""),
            "source_ref": "", "data": t,
        })
    out += framexml_records(supp_dir)
    out += handler_records(supp_dir)
    out += global_records(supp_dir)
    out += engine_global_records(supp_dir)
    return out


def fmt_forms(name, forms):
    return " | ".join(f"{name}({', '.join(f)})" for f in forms) or f"{name}(...)"


def handler_records(supp_dir):
    d = read_json(supp_dir, "handlers.json")
    if not d:
        return []
    out = []
    for h in d["handlers"]:
        args = h["args"] or []
        sig = f"{h['name']}({', '.join(a['name'] for a in args)})" if h["args"] is not None else f"{h['name']}(...)"
        notes = ["widgets: " + ", ".join(h["widgets"])] if h["widgets"] else []
        notes.append(f'set with frame:SetScript("{h["name"]}", func) or frame:HookScript("{h["name"]}", func)')
        if h["args"] is None:
            notes.append("argument list not documented upstream")
        out.append({"kind": "handler", "name": h["name"], "full": h["name"], "namespace": "", "system": "",
                    "signature": sig, "doc": camel_words(h["name"]) + " script handler", "source": h["source"],
                    "source_url": h["source_url"], "source_ref": "",
                    "data": {"args": args, "notes": notes}})
    hf = d.get("hooksecurefunc")
    if hf:
        out.append({"kind": "function", "name": hf["name"], "full": hf["name"], "namespace": "", "system": "",
                    "signature": fmt_forms(hf["name"], hf["forms"]), "doc": "hook secure function",
                    "source": hf["source"], "source_url": hf["source_url"], "source_ref": "",
                    "data": {"args": hf["args"], "forms": hf["forms"],
                             "notes": ["forms: " + fmt_forms(hf["name"], hf["forms"]),
                                       "the hook runs after the original with the same arguments; "
                                       "its return values are discarded"]}})
    for lg in d["legacy"]:
        notes = []
        if lg["deprecated_in"] or lg["removed_in"]:
            notes.append(f"deprecated in {lg['deprecated_in'] or '?'}, removed in {lg['removed_in'] or '?'}")
        notes.append("forms: " + fmt_forms(lg["name"], lg["forms"]))
        out.append({"kind": "overload", "name": lg["name"], "full": lg["name"], "namespace": "", "system": "",
                    "signature": fmt_forms(lg["name"], lg["forms"]), "doc": "", "source": lg["source"],
                    "source_url": lg["source_url"], "source_ref": "",
                    "data": {"legacy": True, "args": lg["args"], "returns": lg["returns"],
                             "replaced_by": lg["replaced_by"], "notes": notes}})
    return out


def framexml_records(supp_dir):
    """FrameXML records. Rows stay small: inherited template fields and mixin
    method lists are resolved by wowapi.py at display time, and source URLs are
    built from `source_ref` plus the template in supp_meta."""
    fx = read_json(supp_dir, "framexml.json")
    if not fx:
        return []

    def rec(kind, name, full, sig, ref, data, namespace="", source="framexml"):
        return {"kind": kind, "name": name, "full": full, "namespace": namespace, "system": "",
                "signature": sig, "doc": camel_words(full), "source": source,
                "source_url": "", "source_ref": ref, "data": data}

    out = []
    for f in fx["functions"]:
        data = {"params": f["params"]}
        if f.get("alias_of"):
            data["alias_of"] = f["alias_of"]
        if f["defs"] > 1:
            data["defs"] = f["defs"]
        out.append(rec("function", f["name"], f["name"], f"{f['name']}({', '.join(f['params'])})", f["ref"], data))
    for t in fx["tables"]:
        kind = "mixin" if t["name"].endswith("Mixin") else "table"
        sig = f"{t['name']} {{ {len(t['methods'])} methods }}"
        if t["mixins"]:
            sig += " mixes in " + ", ".join(t["mixins"])
        ref = t["ref"] or (t["methods"][0]["ref"] if t["methods"] else "")
        out.append(rec(kind, t["name"], t["name"], sig, ref, {"mixins": t["mixins"]} if t["mixins"] else {}))
        for m in t["methods"]:
            full = f"{t['name']}{m['sep']}{m['name']}"
            out.append(rec("method", m["name"], full, f"{full}({', '.join(m['params'])})", m["ref"],
                           {"params": m["params"]}, namespace=t["name"]))
    for key, kind in (("templates", "template"), ("frames", "frame")):
        for r in fx[key]:
            sig = f"{r['name']} <{r['tag']}>" + (f" inherits {', '.join(r['inherits'])}" if r.get("inherits") else "")
            data = {k: r[k] for k in ("tag", "inherits", "mixins", "fields", "lua", "intrinsic", "curated") if r.get(k)}
            if "curated" in r:
                out.append(rec(kind, r["name"], r["name"], f"{r['name']} <Frame>", "", data, source="curated"))
                continue
            out.append(rec(kind, r["name"], r["name"], sig, r["ref"], data))
    for f in fx["fonts"]:
        sig = f"{f['name']} <{f['tag']}>" + (f" inherits {', '.join(f['inherits'])}" if f.get("inherits") else "")
        out.append(rec("font", f["name"], f["name"], sig, f["ref"], {}))
    return out


def load(db_path, supp_dir, framexml_url):
    """framexml_url: a str.format template with {path} and {line}."""
    recs = records(supp_dir)
    con = sqlite3.connect(db_path)
    con.executescript("""
DROP TABLE IF EXISTS supp_fts;
DROP TABLE IF EXISTS supp;
DROP TABLE IF EXISTS supp_meta;
CREATE TABLE supp(
  id INTEGER PRIMARY KEY, kind TEXT, name TEXT, full TEXT, namespace TEXT, system TEXT,
  signature TEXT, doc TEXT, json TEXT, source TEXT, source_url TEXT, source_ref TEXT);
CREATE INDEX s_name ON supp(name);
CREATE INDEX s_full ON supp(full);
CREATE INDEX s_kind ON supp(kind);
CREATE INDEX s_ns ON supp(namespace);
CREATE VIRTUAL TABLE supp_fts USING fts5(full, doc, content='supp', content_rowid='id', tokenize='unicode61');
CREATE TABLE supp_meta(key TEXT PRIMARY KEY, value TEXT);
""")
    con.execute("INSERT INTO supp_meta VALUES('framexml_url', ?)",
                (framexml_url,))
    gl = read_json(supp_dir, "globals.json") or {}
    for key, val in (("globalstring_url", gl.get("strings_url", "")), ("color_url", gl.get("colors_url", "")),
                     ("globalstring_note", GLOBALSTRING_NOTE),
                     ("color_note", "color global, a ColorMixin object; RGB not stored (fx ColorMixin)")):
        con.execute("INSERT INTO supp_meta VALUES(?, ?)", (key, val))
    for i, r in enumerate(recs, 1):
        con.execute("INSERT INTO supp VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
            i, r["kind"], r["name"], r["full"], r["namespace"], r["system"], r["signature"], r["doc"],
            json.dumps(r["data"], sort_keys=True, separators=(",", ":")), r["source"], r["source_url"],
            r["source_ref"]))
    # search never returns these kinds, so they stay out of the full-text index
    con.execute("INSERT INTO supp_fts(rowid, full, doc) SELECT id, full, doc FROM supp"
                " WHERE kind NOT IN ('globalstring', 'color', 'overload')")
    con.commit()
    con.execute("VACUUM")
    counts = con.execute("SELECT kind, source, COUNT(*) FROM supp GROUP BY kind, source ORDER BY kind, source").fetchall()
    con.close()
    return counts


# ---------------------------------------------------------------- main


def extract(db_path, supp_dir, ketho_dir, ui_dir, wiki_cache, offline=False, framexml_label="unknown"):
    """Write supp_dir/*.json from the upstream sources. Returns counts."""
    db = sqlite3.connect(db_path)
    try:
        wiki = Wiki(wiki_cache, offline)
        types, structs = extract_types(db, ketho_dir, wiki)
        write_json(supp_dir, "types.json", types)
        write_json(supp_dir, "structures.json", structs)
        cats = {}
        for t in types:
            cats[t["category"]] = cats.get(t["category"], 0) + 1
        handlers = extract_handlers(ketho_dir, wiki)
        legacy = extract_legacy(db, wiki)
        write_json(supp_dir, "handlers.json", {"handlers": handlers, "legacy": legacy,
                                               "hooksecurefunc": extract_hooksecurefunc(wiki)})
        gl = extract_globals(ketho_dir)
        write_json(supp_dir, "globals.json", gl, compact=True)
        fx, skipped = extract_framexml(ui_dir)
        fxj = framexml_json(fx, framexml_label)
        write_json(supp_dir, "framexml.json", fxj, compact=True)
        eg = extract_engine_globals(ketho_dir, db, set(fx.functions), {x["name"] for x in legacy}, {"hooksecurefunc"})
        write_json(supp_dir, "engine_globals.json", eg)
    finally:
        db.close()
    return {"handlers": len(handlers),
            "handlers_with_args": sum(1 for h in handlers if h["args"] is not None),
            "legacy": len(legacy), "globalstrings": len(gl["strings"]), "colors": len(gl["colors"]),
            "engine_globals": len(eg["functions"]), "engine_globals_skipped": eg["skipped"],
            "types": cats, "structures": len(structs),
            "framexml": {k: len(fxj[k]) for k in ("functions", "tables", "templates", "frames", "fonts")},
            "framexml_files": fxj["files_scanned"], "framexml_parse_errors": len(fx.errors),
            "skipped_addons": len(skipped)}
