"""A report's own data (logs_report) and the choice of fights, players, NPCs
and spells in it, which logs_table builds on."""
from __future__ import annotations

import re
from datetime import datetime

from scryer.core.envelope import cap_rows, envelope
from scryer.modules.logs import access, refs
from scryer.modules.logs.access import Api, LogsError
from scryer.modules.logs.names import Names, base

LIVE_WINDOW = 2 * 3600      # a report that ended this recently may still grow
LIVE_TTL = 300
NPC_ROWS = 40
WORDS = ("kills", "wipes", "encounters", "last", "all")

REPORT = """query($code: String!) { reportData { report(code: $code) {
  code title visibility revision startTime endTime
  archiveStatus { isArchived isAccessible } zone { id name }
  fights { id name encounterID originalEncounterID difficulty kill startTime endTime inProgress
    completeRaid size bossPercentage fightPercentage friendlyPlayers }
  masterData { abilities { gameID name } actors { id gameID name type subType petOwner server } }
} } }"""

# The same as the signed-in user, with what tells whether the report is theirs.
OWN_REPORT = REPORT.replace("{ reportData {", "{ userData { currentUser { id } } reportData {", 1).replace(
    "  code title", "  owner { id } code title", 1)

UNLISTED_NOTE = ("the report is not public (visibility): keep it out of artifacts, shared documents "
                 "and kb_record")


def _stamp(ms) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


def _read(api: Api, query: str, code: str) -> tuple[dict | None, dict, str]:
    """The report, the whole answer, and what went wrong."""
    r = api.query(query, {"code": code})
    data = r.data or {}
    return (data.get("reportData") or {}).get("report"), data, "; ".join(r.errors)[:300]


def _own(api: Api, ref: refs.ReportRef) -> dict:
    """A report the public API does not give, read with the user's sign-in.
    Only their own: the owner of another private report has not agreed that
    it is shown to anyone. It is never kept."""
    api.as_user = True
    report, data, wrong = _read(api, OWN_REPORT, ref.code)
    if wrong or report is None:
        api.client.own_reports.discard(ref.code)
        raise LogsError(f"Warcraft Logs did not give report {ref.code}, also not to the signed-in user: "
                        + (wrong or "no such report"), "Check the link.")
    owner = (report.pop("owner", None) or {}).get("id")
    if report.get("visibility") not in ("public", "unlisted"):
        me = ((data.get("userData") or {}).get("currentUser") or {}).get("id")
        if me is None or owner != me:
            raise LogsError(f"report {ref.code} is private and was not uploaded by the signed-in user: "
                            "Scryer reads only the user's own private reports",
                            "Its owner can make it unlisted or public on Warcraft Logs.")
    api.client.own_reports.add(ref.code)
    return report


def load(api: Api, ref: refs.ReportRef, refresh: bool = False) -> dict:
    """The report's fields as the API gives them. When only the user's sign-in
    can read it, `api` goes on asking as the user."""
    variables = {"code": ref.code}
    key = api.key(REPORT, variables)
    report = None if refresh else api.kept(key)
    if report is not None:
        return report
    if ref.code in api.client.own_reports and api.client.signed_in():
        report = _own(api, ref)
    else:
        report, data, wrong = _read(api, REPORT, ref.code)
        if report is None and data:
            api.cache.drop_report(ref.code)     # deleted or made private: keep no copy
            if api.client.signed_in():
                report, wrong = _own(api, ref), ""
        if wrong or report is None:
            raise LogsError(f"Warcraft Logs did not give report {ref.code}: "
                            + (wrong or "no such public report"),
                            "Check the link. If it is a private report of the user's own, they sign in once "
                            f"with `{access.SIGN_IN}` from the Scryer folder.")
    if not isinstance(report.get("fights"), list) or not isinstance(report.get("masterData"), dict):
        raise LogsError(f"report {ref.code} holds no fight or player list: it may still be processing")
    if api.as_user or report["visibility"] == "private":
        api.cache.drop_report(ref.code)
        return report
    api.cache.drop_report(ref.code, keep_revision=report["revision"])
    ended = api.clock() - report["endTime"] / 1000
    live = ended < LIVE_WINDOW or any(f.get("inProgress") for f in report["fights"])
    api.cache.put(key, report, api.clock(), report=ref.code, revision=report["revision"],
                  ttl=LIVE_TTL if live else None)
    return report


# --- fights ---------------------------------------------------------------------


def boss_id(fight: dict) -> int:
    """The encounter ID, also of a boss fight the site turned into trash."""
    return fight.get("encounterID") or fight.get("originalEncounterID") or 0


def is_boss(fight: dict) -> bool:
    return bool(boss_id(fight)) and not fight.get("completeRaid")


def pick_fights(report: dict, text: str, link_fight: int | str | None = None,
                where: str = "report") -> list[dict]:
    """The fights `text` names: IDs ('7' or '7,9') or one of WORDS. 'last' is
    the last boss attempt. Empty: the fight in the report link. `where` names
    the source in errors."""
    fights = report["fights"]
    text = str(text or link_fight or "").strip().lower()
    boss = [f for f in fights if is_boss(f)]
    listed = [f"{f['id']} {f['name']}" + ("" if f.get("kill") is None else " kill" if f["kill"] else " wipe")
              for f in boss]
    if not text:
        raise LogsError("name the fights", f"Pass fights= as IDs or one of {', '.join(WORDS)}.",
                        boss_fights=listed)
    if text in WORDS:
        got = {"kills": [f for f in boss if f.get("kill")],
               "wipes": [f for f in boss if f.get("kill") is False],
               "encounters": boss, "last": boss[-1:],
               "all": [f for f in fights if not f.get("completeRaid")]}[text]
        if not got:
            raise LogsError(f"the {where} has no fight for {text!r}", boss_fights=listed)
        return got
    if not re.fullmatch(r"\d+(\s*,\s*\d+)*", text):
        raise LogsError(f"fights must be IDs such as '7' or '7,9', or one of {', '.join(WORDS)}, "
                        f"not {text!r}")
    want = {int(x) for x in text.split(",")}
    by_id = {f["id"]: f for f in fights}
    missing = sorted(want - set(by_id))
    if missing:
        raise LogsError(f"the {where} has no fight {', '.join(map(str, missing))}", boss_fights=listed)
    return [by_id[i] for i in sorted(want)]


def fight_row(fight: dict, names: Names) -> dict:
    row = {"id": fight["id"], "name": fight["name"]}
    if boss_id(fight):
        row |= {"encounter_id": boss_id(fight), **names.label("encounter", boss_id(fight), fight["name"])}
    if fight.get("originalEncounterID") and not fight.get("encounterID"):
        row["counted_as_trash"] = True
    if fight.get("completeRaid"):
        row["whole_raid"] = True
    row |= {"difficulty": fight.get("difficulty"), "kill": fight.get("kill"),
            "start_s": round(fight["startTime"] / 1000, 1),
            "duration_s": round((fight["endTime"] - fight["startTime"]) / 1000, 1),
            "size": fight.get("size"), "players": len(fight.get("friendlyPlayers") or [])}
    if fight.get("kill") is False:
        row["boss_health_pct"], row["fight_left_pct"] = fight.get("bossPercentage"), fight.get("fightPercentage")
    if fight.get("inProgress"):
        row["in_progress"] = True
    return {k: v for k, v in row.items() if v is not None or k == "kill"}


def check_open(report: dict) -> None:
    archive = report.get("archiveStatus") or {}
    if archive.get("isArchived") and not archive.get("isAccessible"):
        raise LogsError("the report is archived: its tables and events need a Warcraft Logs subscription, "
                        "which Scryer cannot use")


# --- actors and abilities ---------------------------------------------------------


def actors(report: dict, *types: str) -> list[dict]:
    return [a for a in report["masterData"].get("actors") or [] if not types or a.get("type") in types]


def _one(what: str, text: str, rows: list[dict], id_key: str) -> int:
    """The ID of the row `text` names: its ID, or its name, any case,
    with or without a spell's rank."""
    text = str(text).strip()
    hits = ([r for r in rows if str(int(r[id_key] or 0)) == text] if re.fullmatch(r"-?\d+", text)
            else [r for r in rows if text.casefold() in ((r.get("name") or "").casefold(),
                                                         base(r.get("name")).casefold())])
    ids = {int(r[id_key]): r for r in hits if r.get(id_key) is not None}
    if len(ids) == 1:
        return next(iter(ids))
    show = [{k: v for k, v in r.items() if v is not None} for r in list(ids.values())[:10]]
    if ids:
        raise LogsError(f"several {what} are named {text!r}", f"Pass the {id_key} of one.", matches=show)
    near = [r for r in rows if text.casefold() in (r.get("name") or "").casefold()][:10]
    raise LogsError(f"the report has no {what} {text!r}",
                    "Use a name or ID from logs_report; do not guess one.",
                    similar=[{"name": r["name"], id_key: r[id_key]} for r in near])


def actor_id(report: dict, text: str) -> int:
    return _one("actor", text, actors(report), "id")


def ability_id(report: dict, text: str) -> int:
    return _one("ability", text, report["masterData"].get("abilities") or [], "gameID")


# --- the tool ---------------------------------------------------------------------


def head(report: dict, ref: refs.ReportRef) -> dict:
    return {"title": report["title"], "source_url": ref.url, "visibility": report["visibility"],
            "private": report["visibility"] != "public"}


def logs_report(cfg, link: str, trash: bool = False, refresh: bool = False, full: bool = False,
                api: Api | None = None) -> dict:
    api = api or Api(cfg.data_root, cfg.logs_cache_mb)
    try:
        ref = refs.parse(link)
        report = load(api, ref, refresh)
    except access.ERRORS as exc:
        return access.error(exc, api)
    names = Names(cfg)
    with names:
        shown = [f for f in report["fights"] if trash or is_boss(f) or f.get("completeRaid")]
        fights, cut = cap_rows([fight_row(f, names) for f in shown], full=full)
        npcs = []
        for a in sorted(actors(report, "NPC"), key=lambda a: (a.get("subType") != "Boss", a["id"])):
            row = {"id": a["id"], "npc_id": int(a.get("gameID") or 0), "name": a.get("name")}
            if a.get("subType") == "Boss":
                row["boss"] = True
            label = names.label("npc", row["npc_id"], row["name"])
            npcs.append(row | {k: v for k, v in label.items() if k == "client_name"})
    by_id = {a["id"]: a.get("name") for a in actors(report)}
    players = [{k: v for k, v in (("id", a["id"]), ("name", a.get("name")), ("class", a.get("subType")),
                                  ("server", a.get("server"))) if v} for a in actors(report, "Player")]
    pets = [{"id": a["id"], "name": a.get("name"), "owner": by_id.get(a.get("petOwner"))}
            for a in actors(report, "Pet")]
    npc_total, pet_total = len(npcs), len(pets)
    npcs, c1 = cap_rows(npcs, NPC_ROWS, full)
    pets, c2 = cap_rows(pets, NPC_ROWS, full)
    archive = report.get("archiveStatus") or {}
    data = {**head(report, ref), **api.facts(), "zone": report.get("zone"),
            "started": _stamp(report["startTime"]), "ended": _stamp(report["endTime"]),
            "revision": report["revision"], "fights": fights,
            "trash_fights_left_out": len(report["fights"]) - len(shown),
            "players": players, "pets": pets, "pet_total": pet_total, "npcs": npcs, "npc_total": npc_total}
    notes = [names.note()]
    if data["private"]:
        notes.append(UNLISTED_NOTE)
    if archive.get("isArchived") and not archive.get("isAccessible"):
        data["archived"] = True
        notes.append("the report is archived: its tables need a Warcraft Logs subscription, which Scryer cannot use")
    return envelope(data, source=access.SOURCE, verified="measured", build=None,
                    truncated=cut or c1 or c2, notes=notes)
