"""characters module: the user's own characters. See docs/modules/characters.md.

MCP tools: character_list, character_get, character_import.
CLI: scryer characters list|show|history|sync|import|addon (scryer characters -h).

Profiles come from addon saved data (store.py reads it): the ScryerSnapshot
addon that ships in addon/ScryerSnapshot (gear, bags, bank, talents,
professions, gold; saved when the user types /snapshot) and the
WowSimsExporter addon. They live in <data_root>/characters/, one per GUID.
Item, enchant and suffix names come from the newest extracted wow.db when one
exists. Talent strings of /snapshot saves come from the talent trees of the
sim module's checkout (data_root/sim/vendor/forever, made by `scryer sim
build`); without it they stay empty.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from scryer.core import winpaths
from scryer.core.envelope import cap_rows, envelope

from . import store as S

SOURCE = "ScryerSnapshot / WowSimsExporter saved data"
DATA_NOTE = ("Profiles are the addons' last saves, not a live read: WoW writes them on /reload or "
             "logout. Each part (gear, bags, bank, talents) has its own save time in `sections`; "
             "say when the part you use was saved.")
MAX_ITEM_ROWS = 60
MAX_CHANGES = 5
INSTALL_STEP = ("Tell the user: the ScryerSnapshot addon ships with Scryer's characters module. "
                "Run `scryer characters addon install` (links it into the game's AddOns folder), "
                "restart the game, then on each character type /snapshot (at an open bank to "
                "include the bank) and /reload or log out.")


def _cfg(ctx):
    return getattr(ctx, "config", None) if ctx is not None else None


def client_dir(cfg) -> Path | None:
    """The client's flavor folder: scryer.toml `client`, else auto-detected."""
    flavor = cfg.client if cfg is not None and cfg.client else winpaths.detect_client()
    return Path(flavor) if flavor else None


def trees_dir(data_root: Path) -> Path:
    """The sim checkout's talent trees under data_root."""
    from scryer.modules.sim.paths import checkout_dir
    return checkout_dir(data_root).joinpath(*S.TREES_IN_CHECKOUT)


def store_for(data_root: Path) -> S.Store:
    """The profile store in data_root, reading talent trees from the sim checkout there."""
    return S.Store(Path(data_root) / "characters", trees_dir(Path(data_root)))


def _store(cfg) -> S.Store:
    if cfg is None:
        raise S.CharacterError("no scryer.toml loaded")
    return store_for(Path(cfg.data_root))


def _err(msg: str, nxt: str | None = None) -> dict:
    return envelope({"error": msg}, source=SOURCE, verified="unverified", next_step=nxt)


# --- the ScryerSnapshot addon ---------------------------------------------------


def _addon_common():
    from scryer.modules.addon import common
    return common


def _toc_value(folder: Path, field: str) -> str | None:
    try:
        text = (folder / f"{S.SNAPSHOT}.toc").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith(f"## {field}:"):
            return line.split(":", 1)[1].strip()
    return None


def addon_status(cfg) -> dict:
    """Whether the shipped addon is linked into the client, and whether its
    ## Interface matches the configured one."""
    common = _addon_common()
    addons = common.addons_dir(cfg)
    link = addons / S.SNAPSHOT if addons else None
    st = {"shipped": str(S.ADDON_DIR), "version": _toc_value(S.ADDON_DIR, "Version"),
          "link": str(link) if link else None, "installed": False, "problems": []}
    if link is None:
        st["problems"].append("no client folder: set client in scryer.toml")
    elif common.is_junction(link):
        target = common.junction_target(link)
        st["installed"] = common.same_path(target, S.ADDON_DIR)
        if not st["installed"]:
            st["problems"].append(f"{link} is a junction to {target}, not to the shipped addon")
    elif link.is_dir():
        st["installed"] = True
        shipped, there = st["version"], _toc_value(link, "Version")
        st["problems"].append(f"{link} is a copy, not a link to the shipped addon (version {there}, "
                              f"shipped {shipped}); `scryer characters addon install` cannot replace "
                              f"a real folder: delete it, then install")
    n, _ = common.interface(cfg)
    toc = _toc_value(S.ADDON_DIR, "Interface")
    if n is not None and toc != str(n):
        st["problems"].append(f"the addon's ## Interface is {toc}, the client's is {n}: run "
                              f"`scryer characters addon install` to update it")
    return st


def addon_install(cfg) -> dict:
    common = _addon_common()
    addons = common.addons_dir(cfg)
    if addons is None or not addons.is_dir():
        raise S.CharacterError(f"no AddOns folder at {addons}: set client in scryer.toml")
    link = addons / S.SNAPSHOT
    out = {"link": str(link), "target": str(S.ADDON_DIR), "notes": []}
    if common.is_junction(link):
        if not common.same_path(common.junction_target(link), S.ADDON_DIR):
            raise S.CharacterError(f"{link} is a junction to {common.junction_target(link)}; "
                                   f"run `scryer characters addon remove` or delete it first")
        out["result"] = "already installed"
    elif link.exists():
        raise S.CharacterError(f"{link} is a real folder; Scryer never replaces one. Delete or "
                               f"rename it, then run install again")
    else:
        try:
            common.make_junction(link, S.ADDON_DIR)
        except common.AddonError as exc:
            raise S.CharacterError(str(exc)) from exc
        out["result"] = "installed"
        out["notes"].append("restart the game so it finds the new addon")
    n, src = common.interface(cfg)
    if n is not None:
        old = common.set_toc_interface(S.ADDON_DIR, n)
        if old is not None:
            out["notes"].append(f"## Interface {old} -> {n} ({src})")
    return out


def addon_remove(cfg) -> dict:
    common = _addon_common()
    addons = common.addons_dir(cfg)
    link = addons / S.SNAPSHOT if addons else None
    if link is None or not common.remove_junction(link, S.ADDON_DIR):
        raise S.CharacterError(f"no junction to the shipped addon at {link}; nothing removed")
    return {"result": "removed", "link": str(link)}


# --- names from wow.db ----------------------------------------------------------


class Names:
    """Item, enchant and random suffix names from the newest wow.db, or none."""

    def __init__(self, cfg):
        self.build, self.note = None, None
        self.items, self.enchants, self.suffixes = {}, {}, {}
        self._cfg = cfg

    def load(self, item_ids, enchant_ids, suffix_ids):
        try:
            from scryer.modules.data import builds as builds_mod
            from scryer.modules.data import db as db_mod
            src = builds_mod.source(self._cfg)
            b = builds_mod.pick(src, None)
        except Exception as exc:  # noqa: BLE001 - names are optional
            self.note = f"no item names (no wow.db: {exc}); ids only"
            return self
        self.build = b.version
        with db_mod.connect(builds_mod.db_path(b)) as conn:
            self.items = self._rows(conn, db_mod, "ItemSparse",
                                    "ID, Display_lang, ItemLevel, OverallQualityID, RequiredLevel",
                                    item_ids, lambda r: {"name": r[1], "ilvl": r[2], "quality": r[3],
                                                         "req_level": r[4]})
            self.enchants = self._rows(conn, db_mod, "SpellItemEnchantment", "ID, Name_lang",
                                       enchant_ids, lambda r: r[1])
            ids = {abs(x) for x in suffix_ids if x}
            for table in ("ItemRandomSuffix", "ItemRandomProperties"):
                for k, v in self._rows(conn, db_mod, table, "ID, Name_lang", ids,
                                       lambda r: r[1]).items():
                    self.suffixes.setdefault(k, v)
        return self

    @staticmethod
    def _rows(conn, db_mod, table, cols, ids, fn):
        ids = sorted({int(i) for i in ids if i})
        name = db_mod.table_name(conn, table)
        if not ids or not name:
            return {}
        out = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = f'SELECT {cols} FROM "{name}" WHERE ID IN ({",".join("?" * len(chunk))})'
            for r in conn.execute(q, chunk):
                out[r[0]] = fn(r)
        return out


def _names_for(cfg, profiles) -> Names:
    items, ench, sfx = set(), set(), set()
    for p in profiles:
        for g in list(p.get("gear") or []) + S.owned_items(p):
            if g:
                items.add(g["id"])
                ench.add(g.get("enchant") or 0)
                sfx.add(g.get("random_suffix") or 0)
    return Names(cfg).load(items, ench, sfx)


def _item_row(it: dict, names: Names) -> dict:
    row = {"id": it["id"]}
    info = names.items.get(it["id"])
    if info:
        row.update(info)
    elif names.build:
        row["name"] = f"not in wow.db {names.build}"
    if it.get("random_suffix"):
        row["random_suffix"] = it["random_suffix"]
        sn = names.suffixes.get(abs(it["random_suffix"]))
        if sn:
            row["suffix_name"] = sn
    if it.get("enchant"):
        row["enchant"] = {"id": it["enchant"], "name": names.enchants.get(it["enchant"], "")}
    if it.get("gems"):
        row["gems"] = [g for g in it["gems"] if g]
    if (it.get("count") or 1) > 1:
        row["count"] = it["count"]
    return row


# --- tool bodies ----------------------------------------------------------------


def _sync(cfg, st: S.Store, force=False) -> dict:
    return st.sync(client_dir(cfg), force=force)


def _sync_notes(rep: dict) -> list[str]:
    out = []
    if rep["added"] or rep["updated"]:
        out.append(f"synced from the addons' saved data: {len(rep['added'])} added, "
                   f"{len(rep['updated'])} updated")
    return out + rep.get("notes", []) + rep["warnings"]


def _count(p: dict, where: str):
    v = p.get(where)
    return len(v.get("items") or []) if isinstance(v, dict) else None


def _summary(p: dict) -> dict:
    filled = sum(1 for g in p.get("gear") or [] if g)
    return {"name": p["name"], "realm": p.get("realm"), "class": p.get("class"),
            "spec": p.get("spec"), "race": p.get("race"), "level": p.get("level"),
            "saved": p.get("saved_at_text"), "gear_slots": f"{filled}/{len(S.SLOTS)}",
            "gear_saved": S.section_text(p, "gear"),
            "bags": _count(p, "bags"), "bank": _count(p, "bank"),
            "bank_saved": S.section_text(p, "bank"),
            "gold": S.money_text(p["money"]) if "money" in p else None,
            "key": p["key"]}


def _sections(p: dict) -> dict:
    return {k: {"saved": S.section_text(p, k), "source": v.get("origin")}
            for k, v in sorted((p.get("sections") or {}).items())}


def list_tool(cfg, full: bool = False) -> dict:
    try:
        st = _store(cfg)
        rep = _sync(cfg, st)
        addon = addon_status(cfg)
    except (S.CharacterError, OSError) as exc:
        return _err(str(exc))
    rows, cut = cap_rows([_summary(p) for p in st.all()], 50, full)
    nxt = None
    if not addon["installed"]:
        nxt = INSTALL_STEP
    elif not rows:
        nxt = ("Tell the user: in game, type /snapshot on each character (at an open bank to "
               "include the bank), then /reload or log out so WoW writes the saved data.")
    notes = [DATA_NOTE] + _sync_notes(rep) + [f"ScryerSnapshot addon: {x}" for x in addon["problems"]]
    return envelope({"characters": rows, "store": str(st.root), "source_files": rep["files"],
                     "snapshot_addon": {k: addon[k] for k in ("installed", "version", "link")}},
                    source=SOURCE, verified="measured", truncated=cut, notes=notes, next_step=nxt)


def _changes(hist: list[dict], names: Names) -> list[dict]:
    out = []
    for prev, cur in zip(hist, hist[1:]):
        what = []
        for i, slot in enumerate(S.SLOTS):
            a = (prev.get("gear") or [None] * 17)[i]
            b = (cur.get("gear") or [None] * 17)[i]
            if (a or {}).get("id") != (b or {}).get("id"):
                na = names.items.get((a or {}).get("id"), {}).get("name", (a or {}).get("id"))
                nb = names.items.get((b or {}).get("id"), {}).get("name", (b or {}).get("id"))
                what.append(f"{slot}: {na or 'empty'} -> {nb or 'empty'}")
            elif (a or {}).get("enchant") != (b or {}).get("enchant"):
                what.append(f"{slot}: enchant {(a or {}).get('enchant')} -> {(b or {}).get('enchant')}")
        for k in ("talents", "spec", "level", "race"):
            if prev.get(k) != cur.get(k):
                what.append(f"{k}: {prev.get(k)} -> {cur.get(k)}")
        if prev.get("professions") != cur.get("professions"):
            what.append("professions: " + ", ".join(f"{x['name']} {x['level']}"
                                                    for x in cur.get("professions") or []))
        out.append({"saved": cur.get("saved_at_text"), "changes": what or ["(no field change)"]})
    return out[::-1]


def _container_block(p: dict, where: str, names: Names, full: bool):
    v = p.get(where)
    if not isinstance(v, dict):
        return None, False
    rows, cut = cap_rows([_item_row(b, names) for b in v.get("items") or []], MAX_ITEM_ROWS, full)
    block = {"saved": S.section_text(p, where),
             "source": ((p.get("sections") or {}).get(where) or {}).get("origin"),
             "count": len(v.get("items") or []), "items": rows}
    if v.get("other"):
        block["not_items"] = v["other"]
    return block, cut


def get_tool(cfg, name: str = "", full: bool = False) -> dict:
    try:
        st = _store(cfg)
        rep = _sync(cfg, st)
        p = st.find(name)
    except (S.CharacterError, OSError) as exc:
        return _err(str(exc), "Call character_list and pick a character from it.")
    names = _names_for(cfg, [p] + st.history(p["key"]))
    gear = []
    for i, slot in enumerate(S.SLOTS):
        g = (p.get("gear") or [None] * len(S.SLOTS))[i]
        gear.append({"slot": slot, **_item_row(g, names)} if g else {"slot": slot, "empty": True})
    data = {k: p.get(k) for k in ("name", "realm", "class", "race", "level", "spec", "guid")}
    data["talents"] = {"string": p.get("talents"), "points_per_tree": S.talent_points(p.get("talents"))}
    data["professions"] = p.get("professions")
    data["gear"] = gear
    data["gold"] = S.money_text(p["money"]) if "money" in p else None
    cut = False
    for where in ("bags", "bank"):
        data[where], c = _container_block(p, where, names, full)
        cut = cut or c
    hist = st.history(p["key"])
    changes = _changes(hist, names)
    data["changes"] = changes if full else changes[:MAX_CHANGES]
    cut = cut or len(changes) > len(data["changes"])
    data.update({"sections": _sections(p), "saved": p.get("saved_at_text"),
                 "previous_guids": p.get("previous_guids"), "sim_page": S.sim_page(p),
                 "sim_gear_arg": f"character:{p['key']}", "key": p["key"]})
    notes = [DATA_NOTE] + _sync_notes(rep)
    if names.note:
        notes.append(names.note)
    if not p.get("bank"):
        notes.append("No bank stored: in game, open the bank and type /snapshot (ScryerSnapshot "
                     "addon), then /reload.")
    if not p.get("bags"):
        notes.append("No bag contents stored: in game, type /snapshot (ScryerSnapshot addon), "
                     "then /reload.")
    src = SOURCE + (f" + wow.db {names.build} (names)" if names.build else "")
    return envelope(data, source=src, verified="measured", build=names.build, truncated=cut,
                    notes=notes)


def import_tool(cfg, text: str, character: str = "") -> dict:
    try:
        st = _store(cfg)
        _sync(cfg, st)
        p, kind, res = st.import_text(text, character)
    except (S.CharacterError, OSError) as exc:
        return _err(str(exc), "Ask the user for the export text from /wse (Generate Data or "
                              "Export bags) and, for a bag export, which character it is.")
    data = {"kind": kind, "result": res, **_summary(p)}
    notes = []
    if res == "older":
        notes.append("not stored: the store holds a newer save of these parts of the character")
    return envelope(data, source="pasted WowSimsExporter export", verified="measured", notes=notes)


def register(host):
    ctx = host.context

    @host.tool("character_list", title="List the user's characters", description=(
        "The user's own WoW Forever characters from addon saved data (the ScryerSnapshot addon's "
        "/snapshot and WowSimsExporter; refreshed on every call): name, class, spec, race, "
        "level, when gear and bank were saved, equipped slots, bag and bank item counts, gold, "
        "and whether the ScryerSnapshot addon is installed. Call it before advising on the "
        "user's own gear, items, talents or professions instead of asking what they have."))
    def character_list(full: bool = False) -> dict:
        return list_tool(_cfg(ctx), full)

    @host.tool("character_get", title="One character's profile", description=(
        "A character's saved profile: race, level, spec, talent string and points per tree, "
        "professions with skill, the 17 equipped slots (item, item level, enchant, gems, random "
        "suffix, with names from the newest wow.db), bag and bank items, gold, the save time "
        "and source of each part, recent gear and talent changes, the wowsims page, and "
        "sim_gear_arg ('character:<key>') for the sim tools. name: a name, a GUID or the "
        "key from character_list; empty when there is one character."))
    def character_get(name: str = "", full: bool = False) -> dict:
        return get_tool(_cfg(ctx), name, full)

    @host.tool("character_import", read_only=False, title="Store a pasted export", description=(
        "Store a pasted WowSimsExporter export in the character profiles: a character export "
        "(/wse -> Generate Data; works below max level) or a bag export (/wse -> Export bags; "
        "give character= to attach it to). The ScryerSnapshot addon's /snapshot covers both "
        "without pasting."))
    def character_import(text: str, character: str = "") -> dict:
        return import_tool(_cfg(ctx), text, character)


# --- CLI ----------------------------------------------------------------------


def add_cli(sub, ctx):
    p = sub.add_parser("characters", help="character profiles from the ScryerSnapshot and "
                                          "WowSimsExporter addons")
    s = p.add_subparsers(dest="char_cmd", required=True)
    s.add_parser("list", help="sync, then list the stored characters")
    q = s.add_parser("show", help="one character's profile (JSON)")
    q.add_argument("name", nargs="?", default="")
    q.add_argument("--full", action="store_true")
    q = s.add_parser("history", help="one character's stored changes (JSON)")
    q.add_argument("name", nargs="?", default="")
    q = s.add_parser("sync", help="read the addons' saved data now")
    q.add_argument("--force", action="store_true", help="re-read files that look unchanged")
    q = s.add_parser("import", help="store a /wse export from a file, or - for stdin")
    q.add_argument("file")
    q.add_argument("--character", default="", help="the character a bag export belongs to")
    q = s.add_parser("addon", help="the ScryerSnapshot addon: status, install (link it into the "
                                   "client's AddOns folder), remove")
    q.add_argument("action", choices=("status", "install", "remove"), nargs="?", default="status")
    p.set_defaults(_handler=_cli)


def _write(obj) -> None:
    text = json.dumps(obj, indent=1, ensure_ascii=False)
    out = getattr(sys.stdout, "buffer", None)
    if out is None:
        print(text)
    else:
        out.write(text.encode("utf-8") + b"\n")
        out.flush()


def _cli_addon(cfg, action: str) -> int:
    try:
        if action == "install":
            out = addon_install(cfg)
            print(f"{out['result']}: {out['link']} -> {out['target']}")
            for n in out["notes"]:
                print(f"note: {n}")
            print("In game: /snapshot on each character (at an open bank for the bank), then "
                  "/reload or log out; then `scryer characters list`.")
            return 0
        if action == "remove":
            out = addon_remove(cfg)
            print(f"{out['result']}: {out['link']}")
            return 0
    except S.CharacterError as exc:
        print(f"characters: {exc}", file=sys.stderr)
        return 1
    st = addon_status(cfg)
    print(f"ScryerSnapshot {st['version']}: {'installed' if st['installed'] else 'not installed'}"
          f" ({st['link']} -> {st['shipped']})")
    for n in st["problems"]:
        print(f"problem: {n}")
    return 0 if st["installed"] and not st["problems"] else 1


def _cli(args, ctx) -> int:
    cfg = _cfg(ctx)
    c = args.char_cmd
    if c == "addon":
        return _cli_addon(cfg, args.action)
    if c == "list":
        out = list_tool(cfg, True)
        if "error" in out["data"]:
            _write(out)
            return 1
        for r in out["data"]["characters"]:
            extra = "".join(f", {r[k]} {k} items" for k in ("bags", "bank") if r[k] is not None)
            gold = f", {r['gold']}" if r["gold"] else ""
            print(f"{r['name']}: {r['level']} {r['race']} {r['spec']} {r['class']}, gear "
                  f"{r['gear_slots']} (saved {r['gear_saved']}){extra}{gold} [{r['key']}]")
        for n in out.get("notes", [])[1:]:
            print(f"note: {n}")
        if out.get("next_step"):
            print(out["next_step"])
        return 0
    if c == "show":
        out = get_tool(cfg, args.name, args.full)
        _write(out)
        return 1 if "error" in out["data"] else 0
    if c == "history":
        try:
            st = _store(cfg)
            _write(st.history(st.find(args.name)["key"]))
        except S.CharacterError as exc:
            print(f"characters: {exc}", file=sys.stderr)
            return 1
        return 0
    if c == "sync":
        try:
            st = _store(cfg)
            _write(_sync(cfg, st, force=args.force))
        except S.CharacterError as exc:
            print(f"characters: {exc}", file=sys.stderr)
            return 1
        return 0
    if c == "import":
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        out = import_tool(cfg, text, args.character)
        _write(out)
        return 1 if "error" in out["data"] else 0
    return 2
