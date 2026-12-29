"""logs_vs_sim: a player's logged DPS in one fight next to a sim of what they
wore in it.

The log or report gives the damage, and the gear, enchants and talents at the
pull. The sim module sims exactly that for the fight's length, on its own
preset's buffs, consumables, rotation and target; for a log a second time, with
only the buffs and consumables the player had at the pull. The answer is the gap
and what each side counts, never a verdict on the player.
"""
from __future__ import annotations

import json
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from scryer.core.envelope import envelope
from scryer.modules.logs import access, buffs, combatlog, events, ledger, localparse, refs, reports, rotation, tables
from scryer.modules.logs.access import Api, LogsError
from scryer.modules.logs.names import Names

# ChrClasses IDs of the classes in the game, as the sim and the profiles name them.
CLASSES = {1: "warrior", 2: "paladin", 3: "hunter", 4: "rogue", 5: "priest", 7: "shaman", 8: "mage",
           9: "warlock", 11: "druid"}
SHORTEST = 15               # seconds; the sim varies the length by 3
TOP = 5
NO_PICK = {"potions", "conjuredItems"}      # a preset's lists of what could be used, not of what is

GAP_NOTE = ("the gap is no verdict on the player. The sim stands still on one target with the buffs and consumables in "
            "sim_assumes; the log has the fight's movement, target changes, deaths and the buffs that were really "
            "there. one_fight_sd is how much one simmed fight differs from the next by luck alone")
SEEN_NOTE = ("sim_as_buffed is the same sim with only the buffs, flask, elixirs, food and weapon oils or stones the log shows "
             "at the pull (without: what that leaves out of sim_assumes; with: what it adds). gap.from_buffs is what "
             "that costs, gap.left what remains. A log names no totem buffs, so a totem counts when a player put it down in the "
             "5 minutes before the pull or in the fight. A lower rank counts as the top one, and a food's strength is "
             "not logged. Target debuffs, poisons, potions and explosives are the preset's in both sims")
REPORT_NOTE = ("no sim_as_buffed: a report's list of buffs at the pull (auras_at_pull) lacks most raid buffs, so it cannot say "
               "which were missing. The local combat log of the same fight can: log= and fight=")


@dataclass
class Logged:
    """One player in one fight, the same from a log and a report."""
    name: str
    spec_id: int
    talents: dict[int, int]     # TraitNodeEntry ID -> rank
    gear: list[dict]            # inventory slots 1 to 19: id, enchant, temporary, bonuses
    auras: list[str]
    damage: float
    seconds: float
    guid: str | None = None     # a report does not give it
    seen: combatlog.AtPull | None = None            # a report does not show every buff
    casts: list[combatlog.Cast] | None = None       # in order; None: not read, for the reason in no_casts
    no_casts: str = ""
    facts: dict = field(default_factory=dict)       # more of what was logged


# --- the saved characters ---------------------------------------------------------


def saved_characters(cfg) -> list[dict]:
    from scryer.modules import characters
    store = characters.store_for(Path(cfg.data_root))
    store.sync(characters.client_dir(cfg))
    return store.all()


def is_saved(profile: dict, name: str, guid: str | None) -> bool:
    """A log names a character by GUID, a report by name only."""
    if guid is not None:
        return profile.get("guid") == guid
    return (profile.get("name") or "").casefold() == name.casefold()


def pick_player(text: str, players: dict, saved: list[dict]):
    """The key of the player `text` names, or of the user's own character when
    it is empty. players: {key: (name, GUID or None)}."""
    plain = text.strip().casefold().replace("-", " ")
    hits = [k for k, (name, guid) in players.items()
            if (plain in (name.casefold(), str(k).casefold().replace("-", " ")) if plain
                else any(is_saved(p, name, guid) for p in saved))]
    if len(hits) == 1:
        return hits[0]
    wrong = (f"{len(hits)} players in this fight are named {text!r}" if plain and hits
             else f"no player in this fight is named {text!r}" if plain
             else "the fight has several of the user's saved characters" if hits
             else "none of the user's saved characters is in this fight")
    raise LogsError(wrong, "Pass player= as one of these names.", players=sorted(n for n, _ in players.values()))


# --- the two sources --------------------------------------------------------------


def one_fight(chosen: list[dict]) -> dict:
    if len(chosen) != 1:
        raise LogsError("one fight at a time is compared", "Pass fight= as one ID, or last.")
    return chosen[0]


def from_log(cfg, log: str, fight: str, player: str, saved: list[dict], names: Names) -> tuple[Logged, dict, str]:
    """(what was logged, the answer's head, its source)."""
    path = localparse.pick_log(localparse.client_dir(cfg), log)
    ix = combatlog.index(path)
    chosen = one_fight(reports.pick_fights({"fights": localparse.fight_list(ix)}, fight or "last", where="log"))
    part = localparse.Part([(*chosen["span"], chosen["id"], chosen["started"])], chosen["ms"] / 1000, [chosen])
    t = localparse.tally(ix, part)
    found = combatlog.combatants(path, *chosen["span"])
    if not found:
        raise LogsError("the log does not say what the players wore in this fight (no COMBATANT_INFO line)")
    guid = pick_player(player, {g: (t.name(g), g) for g in found}, saved)
    who = found[guid]
    targets: Counter = Counter()
    for (what, source, target, _), c in t.cells.items():
        if what == "done" and t.owner(source) == guid:
            targets[t.name(target)] += c["total"]
    facts = {"died_at_s": [d.at_s for d in t.deaths if d.guid == guid],
             "top_targets": [{"name": n, "total": x} for n, x in targets.most_common(TOP) if x]}
    seen = combatlog.at_pull(path, *chosen["span"], guid, buffs.TOTEM_LIFE)
    seen.auras |= set(who.auras)
    logged = Logged(t.name(guid), who.spec_id, who.talents, who.gear,
                    sorted({names.client("spell", a) or f"spell {a}" for a in seen.auras}),
                    sum(targets.values()), chosen["ms"] / 1000, guid, seen,
                    combatlog.casts(path, *chosen["span"], guid, rotation.BEFORE), facts=facts)
    head = {"log": path.name, "fight": localparse.fight_row(chosen, names)}
    return logged, head, f"combat log {path.name}"


def from_report(cfg, link: str, fight: str, player: str, saved: list[dict], names: Names,
                api: Api) -> tuple[Logged, dict, str]:
    ref = refs.parse(link)
    report = reports.load(api, ref)
    reports.check_open(report)
    chosen = one_fight(reports.pick_fights(report, fight or ("" if ref.fight else "last"), ref.fight))
    plain = tables.filters(report, "", "", "", False, "", "", "", "", "", 0)
    page = events.fetch(api, ref, report, chosen, {"type": "CombatantInfo", **plain, "start": chosen["startTime"],
                                                   "end": chosen["endTime"]})
    names_by_id = {a["id"]: a.get("name") or "" for a in reports.actors(report, "Player")}
    try:
        found = {e["sourceID"]: e for e in page["data"] if e["type"] == "combatantinfo" and e["sourceID"] in names_by_id}
    except (KeyError, TypeError):
        raise LogsError(events.FORMAT) from None
    if not found:
        raise LogsError("the report does not say what the players wore in this fight")
    ident = pick_player(player, {i: (names_by_id[i], None) for i in found}, saved)
    table = tables.fetch(api, ref, report, [chosen], {"type": "DamageDone", "view": "Default", **plain})
    e = found[ident]
    try:
        row = next((r for r in table["entries"] if r.get("id") == ident), {"total": 0})
        ms, total = ledger.number(table["totalTime"]), ledger.number(row["total"])
        if ms is None or total is None or not e["gear"] or not e["talentTree"]:
            raise ValueError
        gear = [{"id": g.get("id") or 0, "enchant": g.get("permanentEnchant") or 0,
                 "temporary": g.get("temporaryEnchant") or 0, "bonuses": list(g.get("bonusIDs") or [])}
                for g in e["gear"]]
        active = ledger.number(row.get("activeTime"))
        targets = sorted(((r["name"], r["total"]) for r in row.get("targets") or []), key=lambda r: -r[1])
        logged = Logged(names_by_id[ident], int(e["specID"]), {int(x["id"]): int(x["rank"]) for x in e["talentTree"]},
                        gear, [a.get("name") or f"spell {a.get('ability')}" for a in e.get("auras") or []],
                        total, ms / 1000, None, None, *rotation.of_report(api, ref, report, chosen, ident),
                        {"active_pct": round(100 * active / ms, 1) if active and ms else None,
                         "top_targets": [{"name": n, "total": x} for n, x in targets[:TOP]]})
    except (AttributeError, KeyError, TypeError, ValueError):
        raise LogsError("the report's gear, talents or damage are not in a format this Scryer reads") from None
    head = {**reports.head(report, ref), **api.facts(), "fight": reports.fight_row(chosen, names)}
    head["source_url"] = refs.ReportRef(ref.code, ref.host, chosen["id"]).url
    return logged, head, access.SOURCE


# --- the sim's side -----------------------------------------------------------------


def build(cfg, who: Logged, names: Names) -> dict:
    """The player as a character profile: class, spec and talent string by the
    rules of /snapshot profiles, gear in the sim's slots."""
    from scryer.modules import characters
    from scryer.modules.characters import store as S
    cls = CLASSES.get(names.client("class_of_spec", who.spec_id))
    ranks = {names.client("talent", entry): rank for entry, rank in who.talents.items()}
    if cls is None or not ranks or None in ranks:
        raise LogsError("the extracted client data does not hold this player's class or talents",
                        names.error or "The user runs `scryer sync` when the log is from a newer build.")
    talents, unplaced = S.talent_string(cls, ranks, characters.trees_dir(Path(cfg.data_root)))
    if talents is None:
        raise LogsError("the sim's talent trees are not there", "The user runs `scryer sim build`.")
    lost = [f"{unplaced} talent points that the sim's talent trees do not hold"] if unplaced else []
    gear = []
    for inv in S.INV_SLOTS:
        it = who.gear[inv - 1] if inv <= len(who.gear) else None
        if not it or not it["id"]:
            gear.append(None)
            continue
        gear.append({"id": it["id"], "enchant": it["enchant"], "bonuses": it["bonuses"]})
    return {"class": cls, "spec": S.spec_for(cls, talents, ranks), "talents": talents, "gear": gear, "lost": lost}


def words(key: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key).lower()


def assumed(request: dict, names: Names, targets: int) -> dict:
    """What the preset adds to the player: buffs, debuffs, consumables, target."""
    party = request["raid"]["parties"][0]
    player = party["players"][0]

    def on(*groups) -> list[str]:
        return sorted({words(k) for g in groups for k, v in (g or {}).items() if v and v != "TristateEffectMissing"})

    used: list[int] = []
    for key, value in (player.get("consumables") or {}).items():
        if key not in NO_PICK and not key.startswith("swap"):
            used += value if isinstance(value, list) else [value] if value else []
    target = request["encounter"]["targets"][0]
    return {"buffs": on(request["raid"].get("buffs"), party.get("buffs"), player.get("buffs")),
            "debuffs": on(request["raid"].get("debuffs")),
            "consumables": [names.client("item", i) or f"item {i}" for i in dict.fromkeys(used)],
            "targets": targets, "target_level": target.get("level")}


def as_buffed(who: Logged, names: Names, request: dict) -> dict:
    """The preset's request with only what the log shows on the player."""
    from scryer.modules.sim import simdb
    main, off = (who.gear[i]["temporary"] if i < len(who.gear) else 0 for i in (15, 16))
    return buffs.as_seen(request, who.seen.auras, who.seen.summoned, (main, off), simdb.db().consumables, names.triggered)


def simulate(who: dict, race: str | None, seconds: float, targets: int, target: float | None,
             change: Callable[[dict], dict] | None = None) -> dict:
    """The build's DPS: {spec, race, dps, ...}, and under `changed` the same on
    the request that `change` makes of the preset's. Raises what the sim module raises."""
    from scryer.modules.sim import characters as sim_characters
    from scryer.modules.sim import consts, harness
    from scryer.modules.sim import tables as sim_tables
    spec = sim_characters.sim_spec(who)
    if spec is None:
        raise ValueError(f"the sim has no spec for this {who['spec'].replace('_', ' ')} {who['class']} build "
                         f"({who['talents']}). It has: {sim_characters.configured()}")
    race = race or sim_tables.player(spec)["race"]
    sim_tables.check_race(spec, race)
    gear, lost = sim_characters.gear(who)
    target = consts.DEFAULT_TARGET if target is None else float(target)
    if not target > 0:
        raise ValueError(f"target is a percent of the mean above 0, such as 0.1; got {target:g}")
    job = gear.job("log", iterations=consts.RANKING_CAP, seed=consts.SEED_COMPARE, concurrent=True, race=race,
                   actions=True, castLog=True, talents=who["talents"], duration=round(seconds, 1), targetErrorPct=target,
                   targetMetric="PrecisionMetricDps", **({"targets": targets} if targets > 1 else {}))

    def run(base: Path, request: dict) -> dict:
        o = harness.one(job, base)
        if o["Err"]:
            raise ValueError(o["Err"])
        return {"dps": o["Dps"], "sd": o["DpsSd"], "error_pct": o.get("ErrorPct", 0.0), "iterations": o["Iterations"],
                "request": request, "run": o}

    preset = Path(harness.preset_path(spec))
    request = json.loads(preset.read_text(encoding="utf-8"))
    out = {"spec": spec, "race": race, "lost": lost, **run(preset, request)}
    if change:
        changed = change(request)
        with tempfile.TemporaryDirectory(prefix="scryer-sim-") as folder:
            base = Path(folder) / "request.json"
            base.write_text(json.dumps(changed), encoding="utf-8")
            out["changed"] = run(base, changed)
    return out


def proto_race(text: str) -> str | None:
    """'night elf' or 'RaceNightElf' as the sim names it; None when empty."""
    plain = "".join(w[:1].upper() + w[1:] for w in re.split(r"[\s_-]+", text))
    return (plain if plain.startswith("Race") else f"Race{plain}") if plain else None


# --- the tool ---------------------------------------------------------------------


def logs_vs_sim(cfg, link: str = "", log: str = "", fight: str = "", player: str = "", race: str = "",
                targets: int = 1, target: float = 0, api: Api | None = None) -> dict:
    where = access.SOURCE if link.strip() else "the client's combat log"
    try:
        if link.strip() and log.strip():
            raise LogsError("pass report= or log=, not both")
        if targets < 1:
            raise LogsError("targets is how many targets the sim hits, 1 or more")
        if getattr(cfg, "modules", {}).get("sim", True) is False:
            raise LogsError("the sim module is turned off", "The user turns it on: [modules] in scryer.toml, or the "
                            "Gear sims switch of the Claude Desktop extension.")
        from scryer.modules import characters, sim
        from scryer.modules.sim import characters as sim_characters
        from scryer.modules.sim import harness, paths

        def ask_sim(fn):
            """fn's result; its errors come with the sim module's next steps."""
            answer = sim.call(fn)
            if isinstance(answer["data"], dict) and "error" in answer["data"]:
                raise LogsError(answer["data"]["error"], answer.get("next_step"))
            return answer["data"]

        paths.use(Path(cfg.data_root), characters.client_dir(cfg))
        ask_sim(harness.require_built)          # before a query costs points
        saved = saved_characters(cfg)
        names = Names(cfg, "report" if link.strip() else "log")
        with names:
            if link.strip():
                api = api or Api(cfg.data_root, cfg.logs_cache_mb)
                who, head, where = from_report(cfg, link, fight, player, saved, names, api)
            else:
                who, head, where = from_log(cfg, log, fight, player, saved, names)
            if who.seconds < SHORTEST:
                raise LogsError(f"the fight lasted {who.seconds:.0f} s: too short to compare with a sim")

            def compare() -> tuple[dict, dict, dict, str]:
                toon = build(cfg, who, names)
                mine = [p for p in saved if is_saved(p, who.name, who.guid) and p.get("class") == toon["class"]]
                known = sim_characters.race(mine[0]) if len(mine) == 1 else None
                origin = "race=" if race.strip() else "the saved character" if known else "the sim's preset"
                got = simulate(toon, proto_race(race) or known, who.seconds, targets, target or None,
                               partial(as_buffed, who, names) if who.seen else None)
                return toon, got, assumed(got["request"], names, targets), origin

            toon, got, assumes, origin = ask_sim(compare)
            changed = got.get("changed")
            now = assumed(changed["request"], names, targets) if changed else None
            casts, cast_note = rotation.side_by_side(who, (changed or got)["run"], names,
                                                     "sim_as_buffed" if changed else "sim")
            world = sorted({names.client("spell", a) or f"spell {a}" for a in who.seen.auras & buffs.WORLD}) if changed else []
    except localparse.ERRORS + access.ERRORS as exc:
        if api:
            return access.error(exc, api)
        extra = exc.data if isinstance(exc, LogsError) else {}
        text = f"the log cannot be read: {exc.strerror}" if isinstance(exc, OSError) else str(exc)
        return envelope({"error": text, **extra}, source=where, verified="unverified", next_step=access.next_step(exc))
    dps = who.damage / who.seconds
    gap = {"dps": round(dps - got["dps"], 1), "logged_pct_of_sim": round(100 * dps / got["dps"], 1) if got["dps"] else None,
           "in_one_fight_sds": round((dps - got["dps"]) / got["sd"], 1) if got["sd"] else None}
    data = {**head, "player": {"name": who.name, "class": toon["class"], "spec": toon["spec"], "talents": toon["talents"]},
            "logged": {"damage": who.damage, "dps": round(dps, 1), "time_s": round(who.seconds, 1),
                       **{k: v for k, v in who.facts.items() if v not in (None, [])}},
            "sim": {"spec": got["spec"], "race": got["race"], "race_from": origin, "dps": round(got["dps"], 1),
                    "error_pct_95": round(got["error_pct"], 3), "iterations": got["iterations"],
                    "one_fight_sd": round(got["sd"], 1), "time_s": round(who.seconds, 1)},
            "gap": gap, **casts, "not_simmed": toon["lost"] + got["lost"] + world, "auras_at_pull": who.auras, "sim_assumes": assumes}
    notes = [GAP_NOTE, "both DPS count pets; the logged one counts every target", SEEN_NOTE if changed else REPORT_NOTE, cast_note]
    if changed:
        full, had = ([*a["buffs"], *a["consumables"]] for a in (assumes, now))
        data["sim_as_buffed"] = {"dps": round(changed["dps"], 1), "error_pct_95": round(changed["error_pct"], 3),
                                 "iterations": changed["iterations"], "one_fight_sd": round(changed["sd"], 1),
                                 "without": [x for x in full if x not in had], "with": [x for x in had if x not in full]}
        gap |= {"from_buffs": round(changed["dps"] - got["dps"], 1), "left": round(dps - changed["dps"], 1),
                "logged_pct_of_sim_as_buffed": round(100 * dps / changed["dps"], 1) if changed["dps"] else None}
    if origin == "the sim's preset":
        notes.append("a log does not name a player's race, so the sim used its preset's: pass race= when it is known")
    if head["fight"].get("unfinished") or head["fight"].get("in_progress"):
        notes.append("the fight has no end in the log, so its length and DPS are not final")
    if data.get("private"):
        notes.append(reports.UNLISTED_NOTE)
    return envelope(data, source=f"{where}; {sim.source()}", verified="simulated", notes=notes)
