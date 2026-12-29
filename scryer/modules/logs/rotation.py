"""The casts of a logs_vs_sim answer: what a player cast in a fight next to what
the sim's rotation cast, per minute, and the first casts of both.

The sim side is the same run that gave the DPS (casts per minute, on average)
and the log of one simmed fight (the opener). Nothing here says which cast was
wrong: that needs the cooldowns, resources and procs of the moment.
"""
from __future__ import annotations

from collections import Counter

from scryer.modules.logs import access, combatlog, events, tables
from scryer.modules.logs.access import Api, LogsError
from scryer.modules.logs.names import Names, base

BEFORE = 10                 # seconds before the pull that count for the opener
OPENER = 12
ROWS = 20
RARE = 0.3                  # per minute: under it on both sides an ability is no row
WHITE = {75, 5019}          # Auto Shot and a wand's Shoot, which the sim counts as white hits

NOTE = ("casts.per_minute counts casts over the whole fight on both sides, so deaths and time out of range lower the logged "
        "side, and a sim that is hit all the time by one target has other procs and resources. A logged cast with sim 0 can "
        "also be a proc the sim does not know. opener is the first casts "
        "(seconds from the pull, a cast's end) of the log and of one simmed fight, an example. A difference is no "
        "mistake by itself. not_compared: logged casts that the game or a proc makes, by the sim's account")


def from_events(api: Api, ref, report: dict, fight: dict, ident: int) -> list[combatlog.Cast]:
    """A player's casts in one fight of a report, for a point."""
    plain = tables.filters(report, "", "", "", False, "", "", "", "", "", 0)
    page = events.fetch(api, ref, report, fight, {"type": "Casts", **plain, "source": ident,
                                                  "start": fight["startTime"], "end": fight["endTime"]})
    if page.get("nextPageTimestamp") is not None:
        raise LogsError("the player's casts do not fit one page of events")
    names = {int(a["gameID"]): a.get("name") for a in report["masterData"].get("abilities") or []
             if a.get("gameID") is not None}
    try:
        return [combatlog.Cast(round((e["timestamp"] - fight["startTime"]) / 1000, 2), int(e["abilityGameID"]),
                               base(names.get(int(e["abilityGameID"]))) or f"spell {e['abilityGameID']}")
                for e in page["data"] if e["type"] == "cast" and e.get("sourceID") == ident]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise LogsError(events.FORMAT) from None


def compare(logged: list[combatlog.Cast], seconds: float, run: dict, names: Names) -> dict | None:
    """run: the sim's answer to a job with "actions" and "castLog". None when the
    built sim is too old to give them."""
    from scryer.modules.sim import casts

    def client(spell):
        return names.client("spell", spell)

    found = casts.abilities(run, client)
    if found is None or not run.get("Log"):
        return None
    mine = [x for x in found if not x.pet and x.name != casts.OTHER[casts.WHITE_HITS]
            and x.name != casts.OTHER[casts.AUTO_SHOTS]]
    by_spell = {u: (x, True) for x in mine for i in x.items for u in names.used(i)}
    by_spell |= {s: (x, own) for x in mine for s, own in x.spells.items()}
    by_name = {x.name.casefold(): x for x in mine}
    counts, called, left_out, opener = Counter(), {}, set(), []
    for c in logged:
        if c.spell in WHITE:
            continue
        ability, own = by_spell.get(c.spell) or (by_name.get(c.name.casefold()), True)
        if ability and (ability.casts is None or not own):
            left_out.add(c.name)
            continue
        key = ability.name if ability else c.name
        called[key] = c.name        # a log and the sim can name one ability differently
        counts[key] += c.at_s >= 0
        opener.append(f"{round(c.at_s, 1) + 0.0:.1f} {c.name}")       # + 0.0: no -0.0
    sim = {x.name: x.casts for x in mine if x.casts is not None}
    rows = [{"ability": called.get(k, k), "logged": round(counts[k] * 60 / seconds, 1), "sim": round(sim.get(k, 0), 1)}
            for k in sim.keys() | called.keys()
            if max(counts[k] * 60 / seconds, sim.get(k, 0)) >= RARE]
    rows.sort(key=lambda r: (-max(r["logged"], r["sim"]), r["ability"]))
    order, _ = casts.read_log(run["Log"], client)
    first = sorted((c for c in order if not c.queued and c.at >= -BEFORE), key=lambda c: c.done)
    out = {"per_minute": rows[:ROWS], "opener": {"logged": opener[:OPENER],
                                                 "sim": [f"{c.done:.1f} {c.name}" for c in first[:OPENER]]}}
    if len(rows) > ROWS:
        out["more_abilities"] = len(rows) - ROWS
    if left_out:
        out["not_compared"] = sorted(left_out)
    return out


def side_by_side(who, run: dict, names: Names, next_to: str) -> tuple[dict, str]:
    """(the answer's `casts` part, or {}, and the note that goes with it)."""
    from scryer.modules.sim.casts import OLD_BUILD
    if who.casts is None:
        return {}, f"no casts next to the sim's: {who.no_casts}"
    got = compare(who.casts, who.seconds, run, names)
    if got is None:
        return {}, f"no casts next to the sim's: {OLD_BUILD}"
    return {"casts": {"next_to": next_to, **got}}, NOTE


def of_report(api: Api, ref, report: dict, fight: dict, ident: int) -> tuple[list[combatlog.Cast] | None, str]:
    """(the casts, "") or (None, why not): the DPS answers without them."""
    try:
        return from_events(api, ref, report, fight, ident), ""
    except access.ERRORS as exc:
        return None, str(exc)
