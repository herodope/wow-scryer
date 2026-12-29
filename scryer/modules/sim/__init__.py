"""sim module: local wowsims/forever sims for the user's gear. See docs/modules/sim.md.

MCP tools: sim_status, sim_gear, sim_weights, sim_compare, sim_upgrades, sim_optimize,
sim_job_status, sim_job_result, sim_export, sim_results_list, sim_results_get,
sim_results_save.
CLI: scryer sim build|status|sim|weights|compare|close-calls|upgrades|optimize|job|result|
export|results|save|rebase-rules|rules|preset (scryer sim -h).

The sim runs in the bisrun harness (bisrun/, built by `scryer sim build` into
data_root/sim/bin) as a subprocess; no sim runs inside the Scryer process.
sim_optimize, and sim_upgrades over a large search, start a detached job (runner.py) and returns its id at once; the
job keeps running if the server stops. Every tool answers with the same
compact text as the CLI, in the envelope's data.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from scryer.core.envelope import envelope

from . import paths

EVIDENCE = "simulated"


def _cfg(ctx):
    return getattr(ctx, "config", None) if ctx is not None else None


def configure(ctx) -> paths.SimPaths | None:
    """Point the module at the loaded config's data_root and client folder."""
    cfg = _cfg(ctx)
    if cfg is None:
        return None
    from scryer.modules.characters import client_dir

    from . import casts
    casts.use_config(cfg)
    return paths.use(Path(cfg.data_root), client_dir(cfg))


def source() -> str:
    """The envelope source: the sim sha and its item database hash."""
    from . import harness
    try:
        info = harness.build_info()
    except paths.NotConfigured:
        return "wowsims/forever (no data_root)"
    sha, dbh = info.get("sim_sha"), info.get("db_json_sha256")
    if not sha:
        return "wowsims/forever (not built)"
    return f"wowsims/forever {sha[:10]}, sim item db {(dbh or '?')[:10]} (local bisrun)"


def _next_step(msg: str) -> str | None:
    if "scryer sim build" in msg:
        return ("Tell the user the sim is not built here: they run `scryer sim build "
                "--setup-toolchains` once (downloads Go and protoc into the data folder, then "
                "builds; about 800 MB and a minute or two), then retry.")
    if "No rules profiles" in msg or "no rules profile suits" in msg:
        return ("Tell the user no rules profile fits yet: they run `scryer sim rules new <name> "
                "--from horde|alliance --race <race>`, then add the exclusions they want. Ask "
                "which items they accept rather than guessing.")
    if "character" in msg.lower() and ("snapshot" in msg or "no character" in msg):
        return "Call character_list and pick a character from it."
    return None


def call(fn, *args, verified: str = EVIDENCE, **kwargs) -> dict:
    """Run one api function and wrap its text, or its error, in an envelope."""
    from scryer.modules.characters.store import CharacterError
    try:
        paths.current()
        text = fn(*args, **kwargs)
    except (ValueError, RuntimeError, OSError, CharacterError) as exc:
        msg = str(exc)
        return envelope({"error": msg}, source=source(), verified="unverified",
                        next_step=_next_step(msg))
    return envelope(text, source=source(), verified=verified)


def register(host):
    from . import api
    configure(host.context)

    @host.tool("sim_status", title="Sim build and setup", description=(
        "What is built (sim sha vs pin), the sim item db hash, rules profiles and templates, "
        "specs with their default rules, metric and set toggles, budgets and recent jobs. Call "
        "when a sim errors, before trusting a saved sim result, or to see which specs are "
        "configured."))
    def sim_status() -> dict:
        return call(api.status, verified="measured")

    @host.tool("sim_gear", title="Sim one gear set", description=(
        "Sim one gear set: TPS/DPS/DTPS/TMI/CoD with standard errors, HP, armor, defense, active "
        "set bonuses, and what each ability did (casts per minute, DPS, TPS). cast_order: also list "
        "the casts of one simmed fight up to this second, with the rotation entry behind each (30 "
        "shows an opener). gear: .gear.siml text, a sim result set id, a job id, 'preset', or "
        "'character:<name>' (that character's equipped gear, race and talents). Runs to a Target "
        "± (target: percent of the mean, 95 %, default 0.1) on metric (dps|tps|dtps|tmi, default "
        "the spec's), capped at iterations (default 40000); iterations alone runs that fixed "
        "count. encounter: boss (the preset's lvl-63 raid boss) or trash62 (lvl-62 pack, 60 s); "
        "targets: count. tschool: physical|arcane|fire|frost|holy|nature|shadow melee school, to "
        "model magic melee."))
    def sim_gear(gear: str = "preset", spec: str | None = None, race: str | None = None,
                 iterations: int | None = None, targets: int = 1, encounter: str = "boss",
                 tschool: str | None = None, rules_profile: str | None = None,
                 target: float | None = None, metric: str | None = None,
                 cast_order: float = 0) -> dict:
        return call(api.sim_gear, gear, spec, race, iterations, targets, encounter, tschool,
                    rules_profile, target, metric, cast_order)

    @host.tool("sim_weights", title="Stat weights", description=(
        "Stat weights at a gear set on the sim's own stat weights run: per stat, paired runs "
        "below and above the gear at common seeds, each weight with its standard error and the "
        "paired iterations it took. Runs each stat until its EP ± (target: 90 %, in EP of the unit "
        "stat, default 0.1, as the site) is met on the asked metrics among TPS and DPS, capped at "
        "iterations per side (default 40000); iterations alone runs that fixed count per stat. "
        "metrics: any of tps, dps, dtps, tmi (DTPS and TMI come from the same runs). Normalised "
        "to the spec's unit stat (paladins Sta=1 for TMI, SP=1 for TPS/DPS; hunters Agi=1; warlocks, priests, mages, Elemental shamans and Balance druids SP=1; Enhancement shamans, DPS warriors and rogues AP=1; Protection warriors Str=1, Sta=1 for TMI; cat druids Str=1); DTPS "
        "per point. targets: list "
        "of target counts, e.g. [1,3,5,7] for AoE weights (uses the trash62 encounter when any "
        "count > 1). Specs that fight with weapons also get the worn weapons' weights: a point of "
        "weapon DPS, of damage per hit, and weapon speed, per hand (two-seed has none). "
        "method='two-seed': the older finite-difference method (iterations "
        "default 8000 × 2 seeds). Weights are local to the gear measured on."))
    def sim_weights(gear: str = "preset", metrics: list[str] | None = None,
                    targets: list[int] | None = None, iterations: int | None = None,
                    spec: str | None = None, race: str | None = None,
                    encounter: str | None = None, tschool: str | None = None,
                    rules_profile: str | None = None, target: float | None = None,
                    method: str = "upstream") -> dict:
        return call(api.stat_weights, gear, metrics or ["tps", "dps", "dtps", "tmi"],
                    targets or [1], iterations, spec, race, encounter, tschool, rules_profile,
                    target, method)

    @host.tool("sim_compare", title="Compare items in one slot", description=(
        "Swap alternatives into one slot of a gear set and rank each against the current item on "
        "a metric (dps|tps|dtps|tmi|dtps_min_hp:N) with the sim's own Batch ranking: paired Δ ± "
        "its standard error, a verdict (ahead, behind, tie, unsettled), tie group and iterations "
        "per row, the other metrics' deltas and each item's source. Runs to a Target ± (target, "
        "percent of the mean, default 0.1, DTPS 0.5, TMI 1; cap 40000 iterations per row); iterations alone runs "
        "that fixed count. DPS/TPS rows stop once settled (seconds); DTPS/TMI rows run together "
        "with no early stop (slower; target=0.1 settles a DTPS or TMI near-tie). Give items (names or ids; in main_hand "
        "also 'one-hander + off-hand item' as one entry), top_n (best allowed under the rules "
        "profile: a full-sim screen for the spec's proc slots such as trinkets and weapons, EP "
        "otherwise), or owned=true with gear='character:<name>' to try the items in that "
        "character's stored bags and bank that fit the slot (rules do not filter owned items). "
        "A two-hander replaces a worn pair; against a worn two-hander a one-hander is simmed "
        "with an off hand. Items the class cannot wear are listed as not simmed. "
        "Slot: head, neck, ..., finger1, finger2, trinket1, trinket2, main_hand, off_hand, ranged "
        "(libram, idol, totem, wand, bow, gun also name ranged). metric defaults to the spec's. "
        "sets: the spec's set toggles for top_n, e.g. {\"t05\": \"off\"} (sim_status lists "
        "them and their defaults)."))
    def sim_compare(gear: str, slot: str, items: list[str] | None = None,
                    top_n: int | None = None, metric: str | None = None,
                    iterations: int | None = None,
                    sets: dict[str, str | bool] | None = None, spec: str | None = None,
                    race: str | None = None, encounter: str | None = None, targets: int = 1,
                    tschool: str | None = None, rules_profile: str | None = None,
                    owned: bool = False, target: float | None = None) -> dict:
        return call(api.compare_items, gear, slot, items, top_n, metric, iterations, sets,
                    spec, race, encounter, targets, tschool, rules_profile, owned, target)

    @host.tool("sim_upgrades", read_only=False, title="Next upgrades", description=(
        "The next upgrades for a gear set (usually 'character:<name>'): every item the rules "
        "profile allows and the set does not wear, placed alone in each slot it fits (a "
        "random-suffix item with its best suffix; unique and limit-category rules kept), ranked "
        "against the set with the sim's own Batch ranking. The top_n rows (default 15) run "
        "together until their order is settled or they tie, each with Δ ± its standard error, a "
        "verdict against the current gear, tie group, the other metrics' deltas and where the "
        "item comes from; the rest leave once they cannot reach those rows. metric: "
        "dps|tps|dtps|tmi (default the spec's). slots: limit to these slots; source: only items "
        "whose source contains this text (a zone, boss or vendor, e.g. 'Scholomance'). Up to 150 "
        "placements it answers at once (about a minute); a larger search, such as the whole pool "
        "(about 3 minutes), starts a background job and returns its id: poll sim_job_status, "
        "then sim_job_result. background forces either way. Runs to a Target ± (target, percent "
        "of the mean, default 0.1, DTPS 0.5, TMI 1; cap 40000 iterations); iterations alone runs that count."))
    def sim_upgrades(gear: str = "preset", metric: str | None = None,
                     slots: list[str] | None = None, source: str | None = None, top_n: int = 15,
                     sets: dict[str, str | bool] | None = None, spec: str | None = None,
                     race: str | None = None, rules_profile: str | None = None,
                     encounter: str | None = None, targets: int = 1, tschool: str | None = None,
                     target: float | None = None, iterations: int | None = None,
                     background: bool | None = None) -> dict:
        return call(api.upgrades, gear, metric, slots, source, top_n, sets, spec, race,
                    rules_profile, encounter, targets, tschool, target, iterations, background)

    @host.tool("sim_optimize", read_only=False, title="Start a gear optimization", description=(
        "Start a full gear optimization in the background and return its job id at once. "
        "objective: tps|dps|dtps|tmi|dtps_min_hp:<HP>. sets: the spec's set toggles, e.g. "
        "{\"t05\": \"off\"} to leave out the Soulforge T0.5 set (sim_status lists each spec's "
        "toggles and defaults; unset ones keep the default). rules_profile: exclusion rules "
        "(default: the last one used for this spec). budget: quick (~4 min on 12 threads) | "
        "standard | thorough. seed_from: optional gear (a sim result set id, a job id, or "
        "'character:<name>', which also sims that character's race and talents) to start from; "
        "with a toggle on and no seed_from, the matching sim result with every toggle off seeds "
        "it. Poll sim_job_status, then sim_job_result."))
    def sim_optimize(objective: str, sets: dict[str, str | bool] | None = None,
                     rules_profile: str | None = None, budget: str = "quick",
                     seed_from: str | None = None, spec: str | None = None,
                     race: str | None = None) -> dict:
        return call(api.start_optimize, objective, sets, rules_profile, budget, seed_from,
                    spec, race, verified="measured")

    @host.tool("sim_job_status", title="Background job progress", description=(
        "Progress of a background job: status, phase, elapsed time and the last log lines. "
        "With no job_id, lists recent jobs."))
    def sim_job_status(job_id: str | None = None) -> dict:
        return call(api.job_status, job_id, verified="measured")

    @host.tool("sim_job_result", title="Background job result", description=(
        "Result of a finished background job. An optimize job: slot table with enchants and "
        "sources, final metrics with standard errors and the Target ± reached, the climbed seed "
        "sets ranked against the starting gear (Δ ±, tie group), and items the rules excluded "
        "that rank higher by EP. An upgrades job: the ranked upgrade rows, as sim_upgrades."))
    def sim_job_result(job_id: str) -> dict:
        return call(api.job_result, job_id)

    @host.tool("sim_export", title="Export a set as .gear.siml", description=(
        "A .gear.siml export (paste into the wowsims site or CLI) for an optimize job id, a sim "
        "result set id or 'character:<name>', with a // header naming its provenance."))
    def sim_export(result_id: str) -> dict:
        return call(api.export_gear_siml, result_id)

    @host.tool("sim_results_list", title="Saved sim results", description=(
        "Saved sim results (previous sims, not ground truth), each flagged stale when the sim "
        "sha, the sim item db or its rules profile changed. Optional substring filter."))
    def sim_results_list(contains: str = "") -> dict:
        return call(api.results_list, contains, verified="measured")

    @host.tool("sim_results_get", title="One saved sim result", description=(
        "One saved sim result: its sets' metrics and staleness; with a set ('<id>/<set>' or "
        "set_name), that set's slot table. Re-sim a stale result before quoting its numbers."))
    def sim_results_get(result_id: str, set_name: str | None = None) -> dict:
        return call(api.results_get, result_id, set_name)

    @host.tool("sim_results_save", read_only=False, title="Save an optimization", description=(
        "Save a finished optimize job as a new sim result in the data folder "
        "(sim/results/<date>_<topic>/: meta, result, summary.md, .gear.siml)."))
    def sim_results_save(job_id: str, topic: str, set_name: str | None = None) -> dict:
        return call(api.results_save, job_id, topic, set_name, verified="measured")


# --- CLI ----------------------------------------------------------------------


def add_cli(sub, ctx):
    p = sub.add_parser("sim", help="local wowsims/forever gear sims (build, sim, weights, "
                                   "compare, optimize)")
    shared = _shared_parser()
    s = p.add_subparsers(dest="sim_cmd", required=True)

    def add(name, help_):
        return s.add_parser(name, parents=[shared], help=help_)

    q = s.add_parser("build", help="clone the pinned sim and build bisrun into the data folder")
    q.add_argument("--setup-toolchains", action="store_true",
                   help="download Go, protoc and protoc-gen-go into data_root/sim/vendor/toolchains")
    q.add_argument("--ref", help="commit to build (default: the pin)")
    q.add_argument("--force", action="store_true", help="rebuild everything")
    q.add_argument("--check", action="store_true", help="report state only")
    q = s.add_parser("preset", help="a full .siml setup as the RaidSimRequest JSON a spec "
                                    "preset holds (stdout)")
    q.add_argument("siml", type=Path)
    q.add_argument("build", type=Path, nargs="*",
                   help="laid over the setup in turn: a build, as loading it on the site does "
                        "(.siml or .build.json), or the site's gear (.gear.json) or rotation "
                        "(.apl.json) file; a path in the sim checkout will do")
    q.add_argument("--var", action="append", default=[], metavar="NAME=VALUE",
                   help="set a variable of the rotation, as a build's toggle on the site does "
                        "(repeatable)")
    add("status", "what is built, rules profiles, specs, recent jobs")
    q = add("sim", "sim one gear set")
    q.add_argument("--gear", default="preset")
    _precision_args(q)
    q.add_argument("--metric", help="the Target ±'s metric (default: the spec's default_metric)")
    q.add_argument("--targets", type=int, default=1)
    q.add_argument("--encounter", default="boss")
    q.add_argument("--tschool")
    q.add_argument("--cast-order", type=float, default=0, metavar="SECONDS",
                   help="also list the casts of one simmed fight up to this second")
    q = add("weights", "stat weights at a gear set")
    q.add_argument("--gear", default="preset")
    q.add_argument("--metrics", default="tps,dps,dtps,tmi")
    q.add_argument("--targets", default="1")
    q.add_argument("--iterations", type=int,
                   help="alone: a fixed count per stat; with --target: the cap per side")
    q.add_argument("--target", type=float,
                   help="EP ± per stat (90 %%, in EP of the unit stat; default 0.1)")
    q.add_argument("--method", choices=["upstream", "two-seed"], default="upstream",
                   help="two-seed: the older finite-difference method (default 8000 iterations)")
    q.add_argument("--encounter")
    q.add_argument("--tschool")
    q = s.add_parser("rules", help="rules profiles: list, show <name>, new <name> --from "
                                   "<template> --race <race>")
    q.add_argument("action", nargs="?", choices=["list", "show", "new"], default="list")
    q.add_argument("name", nargs="?")
    q.add_argument("--from", dest="template", help="template: horde or alliance")
    q.add_argument("--race", help="proto race, e.g. RaceUndead")
    q.add_argument("--description")
    q = add("compare", "compare items in one slot")
    q.add_argument("--gear", required=True)
    q.add_argument("--slot", required=True)
    q.add_argument("--items", help="names or ids, comma-separated; 'one-hander + off-hand item' is a pair")
    q.add_argument("--top-n", type=int)
    q.add_argument("--metric", help="default: the spec's default_metric")
    _precision_args(q)
    _sets_args(q)
    q.add_argument("--owned", action="store_true",
                   help="try the bag and bank items stored for --gear character:<name>")
    q = add("close-calls", "per slot, the best alternatives to the current item")
    q.add_argument("--gear", required=True)
    q.add_argument("--metric", help="default: the spec's default_metric")
    _sets_args(q)
    _precision_args(q)
    q = add("upgrades", "the next upgrades for a gear set, one item at a time")
    q.add_argument("--gear", default="preset")
    q.add_argument("--metric", help="default: the spec's default_metric")
    q.add_argument("--slots", help="comma-separated slots to search (default: every slot)")
    q.add_argument("--source", help="only items whose source contains this text")
    q.add_argument("--top-n", type=int, default=15)
    q.add_argument("--background", choices=["auto", "yes", "no"], default="no",
                   help="no (CLI default): run here; yes: start a job; auto: a job past 150 "
                        "placements, as the MCP tool")
    _sets_args(q)
    _precision_args(q)
    q = add("optimize", "start a gear optimization job")
    q.add_argument("--objective", required=True)
    _sets_args(q)
    q.add_argument("--budget", default="quick")
    q.add_argument("--seed-from")
    q.add_argument("--wait", action="store_true", help="poll until the job finishes")
    q = add("job", "a job's progress; no id lists recent jobs")
    q.add_argument("job_id", nargs="?")
    q = add("result", "a finished optimize job's result")
    q.add_argument("job_id")
    q = add("export", ".gear.siml for a job, a sim result set or character:<name>")
    q.add_argument("result_id")
    q = add("results", "saved sim results; with an id, one of them")
    q.add_argument("result_id", nargs="?")
    q = add("save", "save a finished optimize job as a sim result")
    q.add_argument("job_id")
    q.add_argument("--topic", required=True)
    q.add_argument("--set-name")
    q = add("rebase-rules", "re-stamp a sim result after a rules edit that only removes items")
    q.add_argument("result_id")
    q.add_argument("--old-profile", help="the profile JSON the result was simmed under "
                                         "(default: its rules_snapshot)")
    p.set_defaults(_handler=_cli)


def _precision_args(q):
    q.add_argument("--target", type=float,
                   help="Target ±: percent of the mean, 95 %% (default 0.1; a ranking on DTPS 0.5, on TMI 1)")
    q.add_argument("--iterations", type=int,
                   help="alone: a fixed count; with --target: the cap (sim only)")


def _sets_args(q):
    import argparse
    q.add_argument("--sets", help="set toggles, e.g. t05=off (sim status lists each spec's)")
    q.add_argument("--t05", help=argparse.SUPPRESS)     # same as --sets t05=<on|off>


def _sets(a):
    parts = [f"t05={a.t05}"] if a.t05 else []
    return ",".join(parts + ([a.sets] if a.sets else [])) or None


def _shared_parser():
    import argparse
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--spec", help="spec (sim status lists them; default prot_paladin)")
    shared.add_argument("--rules", help="rules profile in data_root/sim/rules/ (default: the last "
                                        "one used for this spec, else the spec's default_rules)")
    shared.add_argument("--race", help="proto race, e.g. RaceUndead (default: the profile's)")
    return shared


def _print(text: str) -> None:
    out = getattr(sys.stdout, "buffer", None)
    if out is None:
        print(text)
    else:
        out.write(text.encode("utf-8") + b"\n")
        out.flush()


def _csv(s):
    return [x.strip() for x in s.split(",") if x.strip()] if s else None


def _cli(args, ctx) -> int:
    from scryer.modules.characters.store import CharacterError

    from .build import BuildError
    if configure(ctx) is None:
        print(f"sim: no scryer.toml loaded ({getattr(ctx, 'config_error', None) or 'none found'})",
              file=sys.stderr)
        return 1
    try:
        return _run(args)
    except BuildError as exc:
        print(f"sim build: {exc}", file=sys.stderr)
        return exc.code
    except (ValueError, RuntimeError, OSError, CharacterError) as exc:
        print(f"sim: {exc}", file=sys.stderr)
        return 1


def _run(a) -> int:
    from . import api, jobs, results
    c = a.sim_cmd
    if c == "build":
        return _build(a)
    if c == "preset":
        return _preset(a.siml, *a.build, set_vars=a.var)
    if c == "rules":
        if a.action == "new":
            if not (a.name and a.template and a.race):
                raise ValueError("scryer sim rules new <name> --from <template> --race <race>")
            _print(api.rules_new(a.name, a.template, a.race, a.description))
        else:
            _print(api.rules_show(a.name if a.action == "show" else None))
        return 0
    common = dict(spec=a.spec, race=a.race, rules=a.rules)
    if c == "status":
        _print(api.status())
    elif c == "sim":
        _print(api.sim_gear(a.gear, iterations=a.iterations, targets=a.targets,
                            encounter=a.encounter, tschool=a.tschool, target=a.target,
                            metric=a.metric, cast_order=a.cast_order, **common))
    elif c == "weights":
        _print(api.stat_weights(a.gear, _csv(a.metrics), [int(t) for t in _csv(a.targets)],
                                a.iterations, encounter=a.encounter, tschool=a.tschool,
                                target=a.target, method=a.method, **common))
    elif c == "compare":
        _print(api.compare_items(a.gear, a.slot, _csv(a.items), a.top_n, a.metric, a.iterations,
                                 _sets(a), owned=a.owned, target=a.target, **common))
    elif c == "close-calls":
        _print(api.close_calls(a.gear, a.metric, _sets(a), iterations=a.iterations,
                               target=a.target, **common))
    elif c == "upgrades":
        _print(api.upgrades(a.gear, a.metric, _csv(a.slots) or None, a.source, a.top_n, _sets(a),
                            target=a.target, iterations=a.iterations,
                            background={"auto": None, "yes": True, "no": False}[a.background],
                            **common))
    elif c == "optimize":
        jid, msg = api.start_optimize_job(a.objective, _sets(a), a.rules, a.budget, a.seed_from,
                                          a.spec, a.race)
        _print(msg)
        if a.wait:
            while jobs.status(jid)["status"] in ("starting", "running"):
                time.sleep(5)
            _print(api.job_status(jid))
            if jobs.status(jid)["status"] == "done":
                _print(api.job_result(jid))
    elif c == "job":
        _print(api.job_status(a.job_id))
    elif c == "result":
        _print(api.job_result(a.job_id))
    elif c == "export":
        _print(api.export_gear_siml(a.result_id))
    elif c == "results":
        _print(api.results_get(a.result_id) if a.result_id else api.results_list())
    elif c == "save":
        _print(api.results_save(a.job_id, a.topic, a.set_name))
    elif c == "rebase-rules":
        meta, _ = results.load(a.result_id)
        ctx = api.context(meta.get("spec"), meta["rules_profile"], a.race, log=print)
        old = json.loads(Path(a.old_profile).read_text(encoding="utf-8")) if a.old_profile else None
        _print(results.rebase_rules(a.result_id, ctx, old))
    return 0


def _build(a) -> int:
    from . import pins
    from .build import Builder
    b = Builder(paths.current())
    if a.check:
        for k, v, note in b.check():
            print(f"{k:<14} {v:<12} {note}")
        return 0
    b.run_build(a.ref or pins.SIM_PIN, force=a.force, setup_toolchains=a.setup_toolchains)
    return 0


def _preset(*simls: Path, set_vars=()) -> int:
    """bisrun preset on copies of the files (a setup, and what is laid over it)
    in data_root/sim/build/presets/, so their `use "../../vendor/forever/..."`
    lines name the checkout. set_vars: "name=value" rotation variables to set."""
    from . import harness
    bad = [v for v in set_vars if not v.partition("=")[2].strip()]
    if bad:
        raise SystemExit(f"--var takes NAME=VALUE; got {bad[0]!r}")
    harness.require_built()
    p = paths.current()
    d = p.root / "build" / "presets"
    d.mkdir(parents=True, exist_ok=True)
    names = []
    for siml in simls:
        src = next((x for x in (Path(siml), paths.PRESETS_DIR / siml, p.checkout / siml)
                    if x.is_file()), None)
        if src is None:
            raise SystemExit(f"no such file: {siml} (looked here, in config/presets/ and in "
                             "the sim checkout)")
        shutil.copyfile(src, d / src.name)
        names.append(src.name)
    r = subprocess.run([str(p.bisrun), "preset", *names], cwd=d, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    sys.stderr.write(r.stderr.decode("utf-8", "replace"))
    out = r.stdout
    if set_vars and not r.returncode:
        pairs = (v.partition("=") for v in set_vars)
        try:
            req = harness.set_rotation_vars(json.loads(out), {n.strip(): v.strip() for n, _, v in pairs})
        except harness.SimError as exc:
            raise SystemExit(str(exc)) from exc
        out = (json.dumps(req, indent=1, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(out)
    return r.returncode
