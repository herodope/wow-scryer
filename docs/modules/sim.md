# sim module

Gear sims, stat weights, item comparisons and gear optimization for WoW
Forever, run locally on [wowsims/forever](https://github.com/wowsims/forever)
(MIT license; the site is [wowsims.com/forever](https://www.wowsims.com/forever/)).
The sim is built from source on the user's machine by `scryer sim build`;
nothing of it ships in Scryer except the batch harness source and the spec
configuration. MCP tools and the `scryer sim` command give the same answers.

The sim reads its own item database (`assets/database/db.json` in its
checkout), not `wow.db`, and is versioned by the wowsims commit, not by the
WoW build. Every result is `verified: simulated` and names the sim sha, the
spec, the rules profile and its hash, the race, the iterations and the noise.
The envelope's `source` names the sim sha and the item db hash; its `build` is
not set.

The skill `scryer:sim` carries the workflow, the metric definitions and the
gotchas for an agent. The `character:<key>` gear argument comes from the
characters module ([characters.md](characters.md)), which this module
requires.

## Files

| Where | Holds |
|---|---|
| `scryer/modules/sim/bisrun/` | the Go batch harness source (`main.go`, `bulk.go`, `weights.go`, `go.mod`, `go.sum`) |
| `scryer/modules/sim/config/specs/<spec>.toml` | per-spec choices: preset, hands, weights, enchants, screen and seed sets, set toggles |
| `scryer/modules/sim/config/presets/<spec>.json` | base RaidSimRequest per spec (protojson) |
| `scryer/modules/sim/config/presets/<spec>.siml` | the setup each preset JSON is generated from |
| `scryer/modules/sim/config/rules/<faction>.json` | rules profile templates (`horde`, `alliance`) |
| `scryer/modules/sim/config/races.toml` | the original game's race/class pairs, for the "new in WoW Forever" note |
| `<data_root>/sim/vendor/forever/` | the wowsims checkout, at the pin (`pins.py`) |
| `<data_root>/sim/vendor/toolchains/` | Go, protoc, protoc-gen-go, GOPATH, GOCACHE |
| `<data_root>/sim/build/bisrun/` | the harness copy the build compiles |
| `<data_root>/sim/bin/` | `bisrun.exe`, `build_info.json` |
| `<data_root>/sim/rules/<name>.json` | the user's rules profiles |
| `<data_root>/sim/results/<date>_<topic>/` | saved sim results |
| `<data_root>/sim/jobs/<id>/` | background jobs |
| `<data_root>/sim/pool/` | the per-spec item pool cache |
| `<data_root>/sim/state.json` | the rules profile last used per spec |

Disk use after a first build into an empty data_root, measured on one
machine: 803 MB. The checkout is 126 MB, `vendor/toolchains/` 646 MB (Go 236 MB,
GOCACHE 296 MB, the downloaded zips 79 MB, GOPATH 16 MB, protoc 13 MB) and
`bisrun.exe` 31 MB. GOCACHE grows with later rebuilds.

## Build

```
scryer sim build --setup-toolchains   # first time
scryer sim build                      # after moving the pin, or after a Scryer update
scryer sim build --check              # state only
scryer sim build --force              # rebuild everything
```

`--setup-toolchains` downloads Go, protoc and protoc-gen-go into
`vendor/toolchains/` and refuses any zip whose sha256 differs from the hash
pinned in `pins.py` (Go 1.27.3, protoc 36.2 as the sim's CI pins it,
protoc-gen-go matching the sim's `google.golang.org/protobuf`). Every Go
command runs with `GOPATH`, `GOCACHE` and `GOENV` under that folder,
`GOTOOLCHAIN=local` and `CGO_ENABLED=0`, so nothing outside `data_root/sim/`
is written. The zips are Windows builds; on another OS install the same
versions onto `PATH` and skip the flag. `git` must be on `PATH`.

The build:

1. Clones the sim into `vendor/forever` if missing and checks out the pin. It
   refuses a checkout with modified tracked files: upstream is never patched.
2. Checks Go against the `go` line of the sim's `go.mod`.
3. Generates `sim/core/proto/*.pb.go` with protoc (upstream does not track
   them).
4. Copies the shipped harness source to `build/bisrun/` (its `go.mod`
   replaces the sim module with `../../vendor/forever`, the checkout from
   there) and builds `bin/bisrun.exe` with `-tags=with_db` when the sim sha,
   the harness source or `--force` asks for it.
5. Writes `bin/build_info.json` (sim sha, Go version, sha256 of `db.json`,
   `db.bin` and the harness source). When the sim sha or the db changes, the
   pool cache is deleted.

Measured on one machine (12 threads): a first build into an empty data_root,
downloads included, takes 79 s; with the toolchains and checkout in place,
building bisrun takes about 25 s.

A new install has no rules profile, so a sim needs one before it runs (see
[Rules profiles](#rules-profiles)). When the sim is not built either, the
tools say to build first.

To follow upstream, change `SIM_PIN` and rebuild. Sim results simmed on the
old sha then read as stale.

`scryer doctor` reports the build as `sim build`:

| Status | When | Detail names |
|---|---|---|
| ok | `bisrun.exe` is built from the pin, from the checkout's HEAD, from the shipped harness source and from the checkout's current `db.json` | the sim sha and the item db hash; missing toolchains, with `scryer sim build --setup-toolchains` (only a rebuild needs them) |
| warn | not built | `scryer sim build --setup-toolchains`, or `scryer sim build` when the toolchains are in place |
| warn | built from another sha than the pin, the checkout moved, the shipped harness source changed, or `db.json` changed | each reason and the same command |

A sha other than the pin is also listed under doctor's mismatches. The check
runs `git rev-parse` and `go version` and hashes `db.json` (3.4 MB); it never
builds.

## The harness (`bisrun`)

```
bisrun -base <preset>.json [-workers N] < jobs.jsonl
bisrun bulk -base <preset>.json [-workers N] < request.json
bisrun weights -base <preset>.json < request.json
bisrun preset <setup>.siml [<build>.siml | .build.json | .gear.json | .apl.json ...]
bisrun tables [<preset>.json ...]
```

Batch mode reads one JSON job per line and writes one result per line, in
completion order (match by `Name`). Workers default to the CPU count. Each job
clones the base request, applies its overrides, calls `core.ComputeStats` and,
unless `statsOnly`, `core.RunRaidSim` (`core.RunRaidSimConcurrent` with
`concurrent`).

| Job field | Meaning |
|---|---|
| `name` | result key |
| `base` | RaidSimRequest JSON path; default the `-base` file |
| `gear` | `.gear.siml` text, parsed by the sim's own `siml` package |
| `items` | `[{slot, id, enchant, suffix}]` per-slot overrides, applied after `gear` |
| `full` | start from empty gear |
| `bonus` | `{"<stat index>": amount}` added to bonus stats |
| `race`, `talents` | proto Race name; talent string |
| `consumables` | ConsumesSpec protojson; replaces the base's |
| `targets`, `tlevel`, `tmindmg`, `thealth`, `duration` | encounter overrides on the first target, which `targets` copies |
| `tschool` | proto SpellSchool name for every target's melee (magic melee) |
| `iterations`, `seed` | sim options; with `targetErrorPct`, `iterations` is the cap |
| `targetErrorPct`, `targetMetric` | a Target ± run (`SimOptions.precision`): percent of the mean, proto PrecisionMetric name |
| `statsOnly` | ComputeStats only |
| `concurrent` | split iterations over every core |
| `printGear` | return the gear as `.gear.siml` text (`Siml`) |
| `actions` | return what each ability of the player and the pets did (`Actions`) and the mean fight length (`Seconds`) |
| `castLog` | sim one more fight at the job's seed and return the sim's own log of it (`Log`) |

Result: `Name, Dps, Tps, Dtps, Tmi, Cod, Hps, DpsSd, TpsSd, DtpsSd, TmiSd,
Iterations, ErrorPct, Err, Final[], Gear[], Sets[], Items[], Siml, Actions[],
Seconds, Log`. `Final` and `Gear` are indexed by proto `Stat`; `ErrorPct` is a
Target ± run's 95 % interval in percent of the mean.

An `Actions` entry is one action of the sim (`Spell`, `Item` or `Other`, with a
`Tag`, and `Pet` for a pet's) with its `Casts`, `Damage` and `Threat` in a fight, on
average. The sim counts an ability's own effects and many procs as casts too
(Deep Wound, poisons, the hits of Arcane Missiles), so `Pressed` marks what the
rotation cast: bisrun logs 20 more fights and looks for the casts that name an
entry of the rotation. An ability the sim keeps no metrics of, such as a paladin's
Judgement, is counted from those 20 fights. The other results of the job stay the
same. For a 180-second fight, `actions` adds 0.03 to 0.26 s (measured on every spec).

`bulk` (source in `bulk.go`) reads one request: `baseline` and `candidates`
(jobs as above; their own seed and iterations are not read), `metric` (proto
PrecisionMetric name), `rankToBaseline`, `topResults` (0: every candidate),
`targetErrorPct` or `iterations`, and `seed` (not 0). It writes
`{"Progress": ...}` lines while it runs and one `{"Result": ...}`: the
baseline and the rows in rank order, each with `Iterations`, `TieGroup`,
`Cod`, ComputeStats fields and `Metrics` (`Dps`, `Hps`, `Tps`, `Dtps`, `Tmi`:
`Mean`, `Sd`, `Diff`, `DiffSe`), plus `Skipped` candidates whose request
failed, `MaxIterations`, `ObservedErrorPct` and `Seconds`. The ranked metric's
`Diff` and `DiffSe` are upstream's `paired_diff_to_baseline` and
`paired_error_to_baseline`.

`weights` (source in `weights.go`) reads one request: `job` (a job as above;
its seed is the request's), `stats` (proto `Stat` indices), `epReference` (the
stat the DPS and TPS EPs divide by; always weighed), optional `weapons` (proto
`ItemSlot` indices 14 to 16, whose worn weapon is weighed) and `hpsReference`,
`target` (`epCi`, `metrics` as proto StatWeightsTargetMetric names,
`maxMultiplier`) or `iterations`, `seed` (not 0), and `baseTargetPct` and
`baseMetric` for the baseline sim (`noBase` leaves it out). It builds the job like batch mode, hands the
player, raid and encounter to upstream's `core.StatWeightsAsync` as a
StatWeightsRequest, and runs the job itself afterwards, concurrently at the
same seed, for the metrics the weights are measured at. It writes
`{"Progress": ...}` lines and one `{"Result": ...}`: `Rows` (per stat weighed:
`Stat`, `Samples`, `StepLow`, `StepHigh`, and `Weight` and `Stdev` per metric
`Dps`, `Hps`, `Tps`, `Dtps`, `Tmi`), `Weapons` (per hand that holds one: its DPS
and speed, and the rows `AtSpeed`, `Dps`, `Hit` and `SpeedTerm`), `Base` (a batch result), `Dropped`,
`Seconds` and `BaseSeconds`. `Stdev` is per iteration: a weight's standard
error is `Stdev / √Samples`. The stat weights run uses one goroutine per core.

A spec file's `character` entry (`{ class = "paladin", spec = "protection" }`,
the exporter's names) is how a `character:` gear argument picks the spec.

`tables` prints the sim's equip and race tables from
`sim/core/character_constants.go` as JSON, keyed by class id: armor types,
weapon types with whether each can be two-handed, ranged weapon types and
races (`ClassArmorTypeCapabilities`, `ClassWeaponTypeCapabilities`,
`ClassRangedWeaponTypeCapabilities`, `ClassRaceCapabilities`), the specs
that dual wield (`SpecCanDualWieldCapabilities`), every race name, and for each
preset named its player's class, spec, dual-wield capability and race. The
module runs it on the shipped presets once per process and bisrun build.

`preset` turns a full `.siml` setup into the RaidSimRequest JSON the site's
individual sim sends, without the potions and conjured items the site adds for
its APL. A setup whose encounter names no target gets the fight the site starts
in: the sim's preset Raid Target (`Default/Raid Target`, tuned for its content,
block value 54), 180 s with 5 s variation, execute phases at 20% and 35%, in
Hyjal Summit with its area types; what the setup's own encounter section sets
wins. A new spec needs that JSON plus a spec file (see [Specs](#specs)).

`preset` lays each further file over the first setup in turn. A build goes over
it the way the site does when a build is loaded (`ui/app/preset_utils.ts`
`makePresetSettingsHelper`, `applyBuild`): what the build states replaces the
setup's, whole message by whole message (gear, talents, rotation, consumables,
each buff group), and race, professions, buffs, debuffs and encounter it leaves
out stay the setup's. The spec options are one message, so an option the build
leaves out is unset, not the setup's. A build with its own encounter is refused.
A build is a `.siml` file or one of the site's `.build.json` files.
`in_front_of_target` comes from a JSON build and not from a `.siml` one, as on the
site. One of the site's preset gear (`.gear.json`) or rotation (`.apl.json`) files
replaces the gear or the rotation alone, and is read strictly: a field the sim
does not know is an error. Any of them may be named by its path in the sim
checkout.
siml itself cannot do this: two `use` files that both hold a section are an
error.

bisrun reads a base request strictly: a field the sim renamed or retyped since
the JSON was made stops the run with an error naming the file, instead of being
dropped. After moving `SIM_PIN`, regenerate every preset.

A job's Dense sharpening stone or weightstone becomes the one each hand's
weapon takes, as in upstream's Batch: the sim gives a stone its weapon does not
take no effect. Measured on the hunter preset with a staff: 4.0 DPS.

The sim runs APL rotations only. A `defaults.siml` with a `simple:` rotation
(ret's and the hunter's) gets `TypeSimple`, which the site expands into an APL in TypeScript
and `preset` warns about. `config/presets/ret_paladin.siml` uses ret's
`defaults.siml` and `apls/default.apl.siml` with `type apl`. For the default
build (Unsealed Wrath, Retribution Aura, Crusader assigned) the site's
expansion is that APL with its variables unchanged and no cooldown rows.
`config/presets/sv_hunter.siml` does the same with the hunter's files: for the
default toggles (weave, pull range 25, Aimed, Multi and Arcane Shot) the
expansion is `apls/default.apl.siml` with its variables unchanged.
`config/presets/mm_hunter.siml` is upstream's `builds/mm.siml`, a build, laid
over `sv_hunter.siml`. Upstream has no `defaults.siml` for the warlock:
`config/presets/warlock.siml` holds the reaction time and channel clip delay the
site starts a warlock with, and upstream's `builds/aff_wrack.build.json` states
the rest except the encounter, which is the site's default fight. Upstream has no
`.siml` at all for the warrior: its defaults are in TypeScript
(`ui/specs/warrior/dps/presets.ts`, `../shared/presets.ts`) and its gear and
rotations in JSON. `config/presets/fury_warrior.siml` restates the talents,
options, consumables, buffs and debuffs the site starts in, and upstream's
`bis_fury.gear.json` and `fury.apl.json` go over it. The site starts with a simple
rotation; for its default toggles (Sunder Help, Overpower, Rend, Stance Dance and
Hamstring on, Recklessness and the book ranks off) the expansion is
`fury.apl.json` unchanged. `config/presets/fury_2h_warrior.siml` restates the site's
"Fury 2H" build the same way: its own talents, the same setup without the off-hand
stone, with `bis_fury_2h.gear.json` and `fury_2h.apl.json` over it; for a two-hander
the same default toggles expand to `fury_2h.apl.json` unchanged.
`config/presets/arms_warrior.siml` does the same for the "Arms" build, with
`bis_arms.gear.json` and `arms.apl.json`, also unchanged by the default toggles.
`config/presets/prot_warrior.siml` restates the "BiS - Balanced" build of the tank spec
(`ui/specs/warrior/protection/presets.ts`, `spec.ts`), the gear, talents and consumables
the site starts a Protection warrior in, with `bis_balanced.gear.json` and
`default.apl.json`, which has no toggles. The site starts its tanks on Umbrinoth; both tank
presets take the Raid Target instead, with upstream's healing model for it. The
rogue is the same case
(`ui/specs/rogue/dps/presets.ts`, `spec.ts`): `config/presets/sub_rogue.siml`
restates upstream's "Subtlety Death Mark" build, with upstream's `hemo.gear.json`
and `default.apl.json` over it. That build's toggles (Slice and Dice, Backstab,
Expose Armor, a stealth start and the book ranks all off) leave `default.apl.json`
unchanged. `config/presets/combat_rogue.siml` restates the "Combat Venom" build the
same way, with `sinister_ar.gear.json`, the gear the site gives that build. Its
Slice and Dice toggle is on, which sets the rotation's "Use Slice and Dice"
variable: `--var "NAME=VALUE"` does that, and refuses a name the rotation does not
declare. The spec file repeats it in `preset_vars`.
`config/presets/mutilate_rogue.siml` restates the "Mutilate" build in the same way,
with `muti.gear.json` and Slice and Dice on.
The mage's defaults are in TypeScript too (`ui/specs/mage/dps/presets.ts`):
`config/presets/arcane_mage.siml` restates upstream's "Arcane" build, with
upstream's `raidArcane.gear.json` and `arcane.apl.json` over it, and
`config/presets/arcane_fire_mage.siml` its "Arcane Fire" build, with the same gear and
`arcaneFireFill.apl.json`. The cat druid's
defaults are in `ui/specs/druid/feralcat/presets.ts` and `spec.ts`:
`config/presets/feral_cat.siml` restates them, its gear rows (upstream's
`cat.gear.siml`) and its swap set, and uses upstream's `adaptive.apl.siml`. After
moving `SIM_PIN`, compare these `.siml` files with their TypeScript (and
`feral_cat.siml` with `cat.gear.siml`): a change there does not show in a
regenerated preset.
`config/presets/prot_paladin.siml`, `config/presets/shadow_priest.siml`,
`config/presets/enh_shaman.siml`, `config/presets/ele_shaman.siml` and
`config/presets/balance_druid.siml` use their spec's `defaults.siml` unchanged; all
but the paladin's hold a written-out APL.
Regenerate them, from `config/presets/`, with:

```
scryer sim preset prot_paladin.siml > prot_paladin.json
scryer sim preset ret_paladin.siml > ret_paladin.json
scryer sim preset sv_hunter.siml > sv_hunter.json
scryer sim preset sv_hunter.siml mm_hunter.siml > mm_hunter.json
scryer sim preset warlock.siml ui/specs/warlock/dps/builds/aff_wrack.build.json > aff_warlock.json
scryer sim preset shadow_priest.siml > shadow_priest.json
scryer sim preset enh_shaman.siml > enh_shaman.json
scryer sim preset fury_warrior.siml ui/specs/warrior/dps/gear_sets/bis_fury.gear.json ui/specs/warrior/dps/apls/fury.apl.json > fury_warrior.json
scryer sim preset fury_2h_warrior.siml ui/specs/warrior/dps/gear_sets/bis_fury_2h.gear.json ui/specs/warrior/dps/apls/fury_2h.apl.json > fury_2h_warrior.json
scryer sim preset arms_warrior.siml ui/specs/warrior/dps/gear_sets/bis_arms.gear.json ui/specs/warrior/dps/apls/arms.apl.json > arms_warrior.json
scryer sim preset prot_warrior.siml ui/specs/warrior/protection/gear_sets/bis_balanced.gear.json ui/specs/warrior/protection/apls/default.apl.json > prot_warrior.json
scryer sim preset sub_rogue.siml ui/specs/rogue/dps/gear_sets/hemo/hemo.gear.json ui/specs/rogue/dps/apls/default.apl.json > sub_rogue.json
scryer sim preset combat_rogue.siml ui/specs/rogue/dps/gear_sets/sinister/sinister_ar.gear.json ui/specs/rogue/dps/apls/default.apl.json --var "Use Slice and Dice=true" > combat_rogue.json
scryer sim preset mutilate_rogue.siml ui/specs/rogue/dps/gear_sets/muti/muti.gear.json ui/specs/rogue/dps/apls/default.apl.json --var "Use Slice and Dice=true" > mutilate_rogue.json
scryer sim preset ele_shaman.siml > ele_shaman.json
scryer sim preset balance_druid.siml > balance_druid.json
scryer sim preset feral_cat.siml > feral_cat.json
scryer sim preset arcane_mage.siml ui/specs/mage/dps/gear_sets/raidArcane.gear.json ui/specs/mage/dps/apls/arcane.apl.json > arcane_mage.json
scryer sim preset arcane_fire_mage.siml ui/specs/mage/dps/gear_sets/raidArcane.gear.json ui/specs/mage/dps/apls/arcaneFireFill.apl.json > arcane_fire_mage.json
```

Go's JSON output varies its whitespace from run to run, so compare a
regenerated preset by content, not bytes.

`scryer sim preset` runs `bisrun preset` on copies of the files in
`data_root/sim/build/presets/`, where its `use "../../vendor/forever/..."`
lines name the checkout. A bare file name is looked up in `config/presets/`.

## Tools

| MCP tool | CLI | Read-only |
|---|---|---|
| `sim_status` | `scryer sim status` | yes |
| `sim_gear` | `scryer sim sim --gear …` | yes |
| `sim_weights` | `scryer sim weights --gear … [--targets 1,3,5,7]` | yes |
| `sim_compare` | `scryer sim compare --gear … --slot … (--items … \| --top-n N)` | yes |
| — | `scryer sim close-calls --gear …` | — |
| `sim_upgrades` | `scryer sim upgrades --gear … [--source …] [--slots …] [--background auto\|yes\|no]` | **no** (can start a job) |
| `sim_optimize` | `scryer sim optimize --objective … [--sets t05=off] [--wait]` | **no** |
| `sim_job_status`, `sim_job_result` | `scryer sim job [id]`, `scryer sim result <id>` | yes |
| `sim_export` | `scryer sim export <job id \| result/set \| character:<key>>` | yes |
| `sim_results_list`, `sim_results_get` | `scryer sim results [id[/set]]` | yes |
| `sim_results_save` | `scryer sim save <job id> --topic …` | **no** |
| — | `scryer sim rebase-rules <result id>` | — |
| — | `scryer sim rules [show <name> \| new <name> --from <template> --race <race>]` | — |

Gear arguments take `.gear.siml` text, a sim result set id
(`2026-12-05_prot_tps/tps_t05`), an optimize job id, a `.siml` path (CLI),
`character:<key>`, or `preset`. Slots are `head`, `neck`, `shoulder`, `back`,
`chest`, `wrist`, `hands`, `waist`, `legs`, `feet`, `finger1`, `finger2`,
`trinket1`, `trinket2`, `main_hand`, `off_hand`, `ranged`; `libram`, `idol`,
`totem`, `relic`, `wand`, `bow`, `gun`, `crossbow` and `thrown` also name the
ranged slot, `shield` and `held` the off hand. `character:<key>` is one of the user's
characters: its equipped gear, race and talents, with the spec inferred from
it. `sim_compare` with `owned` (CLI `--owned`) tries that character's stored
bag and bank items for the slot. Item arguments take names or ids from the
sim's database. Outputs are short markdown tables.

Every tool takes `spec` (`prot_paladin` by default; the table lists them); the
CLI takes `--spec`, `--rules` and `--race` after the subcommand. The rules
profile defaults to the last one used for that spec, else the spec's
`default_rules`, else a profile that suits the class (a race the class can be,
and not plate only for a class without plate); `sim_compare` and `close-calls` default to the spec's
`default_metric`.

| Spec | Preset | Hands | Default rules | Default metric | Screened slots | Set toggles |
|---|---|---|---|---|---|---|
| `prot_paladin` | prot `defaults.siml` | one-hander and shield | `prot_v3` | `tps` | trinkets, main hand, shield, libram | `t05` (Soulforge), on |
| `ret_paladin` | `ret_paladin.siml` (Unsealed Wrath build, default APL) | two-hander | `ret_v1` | `dps` | trinkets, two-hander, libram | `t05` (Soulforge), on |
| `sv_hunter` | `sv_hunter.siml` (Survival melee weave, default APL, no pet) | two-hander | `hunter_v1` | `dps` | trinkets, two-hander, ranged | `t05` (Beastmaster), on |
| `mm_hunter` | `sv_hunter.siml` + `mm_hunter.siml` (Marksmanship turret, raptor) | two-hander, for its stats | `hunter_v1` | `dps` | trinkets, two-hander, ranged | `t05` (Beastmaster), on |
| `aff_warlock` | `warlock.siml` + upstream's `aff_wrack.build.json` (Affliction, Wrack) | two-hander, or one-hander and held item | `warlock_v1` | `dps` | trinkets, main hand, off hand, wand | `t05` (Deathmist), on |
| `shadow_priest` | priest `defaults.siml` (Shadowform, Mind Flay) | two-hander, or one-hander and held item | `priest_v1` | `dps` | trinkets, main hand, off hand, wand | `t05` (Virtuous, the damage pieces), on |
| `enh_shaman` | shaman enhancement `defaults.siml` (Windfury Weapon, Stormstrike, Maelstrom Weapon) | two-hander | `shaman_v1` | `dps` | trinkets, two-hander, totem | `t05` (The Five Thunders, the melee pieces), on |
| `fury_warrior` | `fury_warrior.siml` + upstream's `bis_fury.gear.json` and `fury.apl.json` (Bloodthirst, dual wield) | a one-hander in each hand | `warrior_v1` | `dps` | trinkets, both weapons, ranged | `t05` (Heroism, the damage pieces), on |
| `fury_2h_warrior` | `fury_2h_warrior.siml` + upstream's `bis_fury_2h.gear.json` and `fury_2h.apl.json` (Bloodthirst, two-hander) | two-hander | `warrior_v1` | `dps` | trinkets, two-hander, ranged | `t05` (Heroism, the damage pieces), on |
| `arms_warrior` | `arms_warrior.siml` + upstream's `bis_arms.gear.json` and `arms.apl.json` (Mortal Strike, Slam) | two-hander | `warrior_v1` | `dps` | trinkets, two-hander, ranged | `t05` (Heroism, the damage pieces), on |
| `prot_warrior` | `prot_warrior.siml` + upstream's `bis_balanced.gear.json` and `default.apl.json` (Shield Slam, Balanced) | one-hander and shield | `warrior_v1` | `tps` | trinkets, main hand, shield, ranged | `t05` (Heroism: the tank pieces for `dtps` and `tmi`, the damage pieces for `tps` and `dps`), on |
| `sub_rogue` | `sub_rogue.siml` + upstream's `hemo.gear.json` and `default.apl.json` (Hemorrhage, Death Mark) | a one-hander in each hand | `rogue_v1` | `dps` | trinkets, both weapons, ranged | `t05` (Darkmantle), on |
| `combat_rogue` | `combat_rogue.siml` + upstream's `sinister_ar.gear.json` and `default.apl.json`, Slice and Dice on (Sinister Strike, Venom) | a one-hander in each hand | `rogue_v1` | `dps` | trinkets, both weapons, ranged | `t05` (Darkmantle), on |
| `mutilate_rogue` | `mutilate_rogue.siml` + upstream's `muti.gear.json` and `default.apl.json`, Slice and Dice on (Mutilate, Venom) | a dagger in each hand | `rogue_v1` | `dps` | trinkets, both weapons, ranged | `t05` (Darkmantle), on |
| `ele_shaman` | shaman elemental `defaults.siml` (Lightning Bolt, Chain Lightning, Flame Shock) | two-hander, or one-hander and shield or held item | `shaman_v1` | `dps` | trinkets, main hand, off hand, totem | `t05` (The Five Thunders, the damage caster pieces), on |
| `balance_druid` | druid balance `defaults.siml` (Moonkin Form, Eclipse) | two-hander, or one-hander and held item | `druid_v1` | `dps` | trinkets, main hand, off hand, idol | `t05` (Feralheart, the damage caster pieces), on |
| `feral_cat` | `feral_cat.siml` (upstream's Cat build, Manual Crowd Pummeler opener) | two-hander | `druid_v1` | `dps` | trinkets, two-hander, idol | `t05` (Feralheart, the cat pieces), on |
| `arcane_mage` | `arcane_mage.siml` + upstream's `raidArcane.gear.json` and `arcane.apl.json` (Arcane) | two-hander, or one-hander and held item | `mage_v1` | `dps` | trinkets, main hand, off hand, wand | `t05` (Sorcerer's Regalia), on |
| `arcane_fire_mage` | `arcane_fire_mage.siml` + upstream's `raidArcane.gear.json` and `arcaneFireFill.apl.json` (Arcane Fire: Arcane Wrath, Pyroblast, Scorch) | two-hander, or one-hander and held item | `mage_v1` | `dps` | trinkets, main hand, off hand, wand | `t05` (Sorcerer's Regalia), on |

A set toggle leaves a set in or out of the items the optimizer and
`sim_compare`'s `top_n` consider: `sets={"t05": "off"}` on the MCP tools,
`--sets t05=off` on the CLI. Unset toggles keep the spec's default.

The default rules names are only defaults: a profile of that name exists only
if the user made one. With no profile at all, or none that suits the class, the
tools say so and how to make one.

- `sim_gear` runs to a Target ±: blocks of 100 iterations until the 95 %
  interval of `metric` (default: the spec's) is at most `target` percent of
  its mean (default 0.1), capped at `iterations` (default 40,000). With
  `iterations` alone it runs that fixed count. It reports each metric with the
  standard error of its mean, the iterations run and the ± reached; a run that
  stops at the cap says the target was not reached.
- `sim_gear` also lists what each ability did, by name, all ranks together: casts
  per minute, DPS and TPS with their shares. Casts/min counts what the rotation cast,
  the white hits and a pet's own abilities; `–` marks what something else sets off.
  A pet's threat is not part of the set's TPS and gets no share. The rows add up to the
  set's DPS and TPS within 2 % (measured on every spec); the shares are of the rows'
  sum. An ability cast less than once in two minutes that does under 1 DPS and TPS is
  left out.
- `cast_order` (CLI `--cast-order SECONDS`) adds the casts of one simmed fight up to
  that second, prepull included: the time, the player's rage, energy, focus or mana
  just before, the cost, and the rotation entry behind it, by the sim's own numbering.
  "(queued)" is the press of an ability that waits for the next swing; the swing is its
  own line. It is one fight at a fixed seed, an example and no average.
- `sim_compare` and `close-calls` rank each alternative against the current
  item on the sim's own Batch ranking (see Ranking). The lists they pick
  themselves (`top_n`, close-calls) can hold more candidates than rows: all are
  simmed, the best are shown.
- Hands change as a whole in `sim_compare` and `close-calls`. A two-hander in `main_hand`
  empties the off hand. `"<one-hander> + <off-hand item>"` in `items` puts a
  pair in. For the specs that take both kinds, a one-hander named alone against a
  worn two-hander gets an off hand beside it: the best the rules allow by a short sim,
  or with `owned` the best the character has stored. The new weapons carry
  the spec's first enchants that fit, if the worn ones are enchanted. An off-hand
  item alone against a worn two-hander is not simmed: name the pair.
- An item named in `items` is simmed only if the class can wear it in that slot,
  by the sim's own class rules; it is listed as not simmed otherwise. A weapon
  kind that the class can use and the spec's pool leaves out is simmed.
- `sim_weights` runs the sim's own stat weights (see Stat weights).
- The MCP server runs these tools in worker threads (the `mcp` package calls
  a plain function through `anyio.to_thread.run_sync`; source-read), so a
  minute-long sim does not block other calls.
- `sim_upgrades` ranks the next upgrades for a set (see Upgrades); a large
  search runs as a background job like `sim_optimize`'s.
- Background jobs and the sims they start run below normal priority: they use
  every core, and give way to a game or another program that wants it.
- `sim_optimize` spawns `runner.py` detached, with the job id and the
  data_root on its command line, and returns a job id. The job writes
  `jobs/<id>/{args.json, state.json, log.txt, result.json}` and keeps running
  if the server stops. On Windows an MCP client can run the server inside a
  job object that kills its whole tree on exit and forbids breakaway (the
  Python `mcp` client does). The runner is then started through WMI
  (`Win32_Process.Create`), which puts it outside that job; `state.json`
  records which way it was started (`spawned_by`). A runner that dies without
  writing its state reads as `died` in `sim_job_status`.

## Ranking

`sim_compare`, `close-calls` and the optimizer's choice among its climbed sets
use upstream's Batch ranking (`sim/core/bulk`, the site's Upgrades ranking)
through `bisrun bulk`. bisrun runs the lanes, one per gear set plus the
baseline, in blocks of 100 iterations at common seeds (block *k* of every lane
at seed + 100·*k*), and after every round hands the ranked metric's values to
upstream's ranking session, which decides which lanes leave and when the run
ends. bisrun also keeps every lane's DPS, TPS, DTPS and TMI and their paired
differences to the baseline, so a row carries every metric's Δ.

- **Target ±.** The baseline (and, when rows rank together, every row) runs
  until its 95 % interval is at most the target percent of its mean. `target`
  sets it. The default depends on the ranked metric: 0.1 on DPS and TPS
  (upstream's site default), 0.5 on DTPS and 1 on TMI. `iterations` alone sets
  a fixed count for the current gear instead; rows ranked together still run on
  until they settle.
- **Settled.** A pair is settled once its Δ passes 3 paired standard errors
  (ahead or behind) or 3 of them fit in the tie margin, the Target ± percent of
  the lower mean (0.1 % with a count): a tie. Pairs that reach the cap
  without either are `unsettled`.
- **DPS and TPS rank to the baseline** (`rank_to_baseline`): each row stops
  once its pair with the current item settles. A row clearly ahead or behind
  stops early, often at the 1,000-iteration floor, so its Δ is only as precise
  as its ±.
- **DTPS and TMI rank every row together** (every candidate a shown row): no
  row stops early; all run until adjacent rows are settled and each meets the
  target, or to the cap. Their per-iteration values are spiky, and an early
  stop can settle on a chance swing. Measured on the prot preset, trinket slot:
  ranked to the baseline, Darkspear Voodoo Seal stopped at 1,500 iterations as
  behind (ΔTMI +0.71 ±0.19), where its Δ at 40,000 iterations is −0.134 ±0.038.
  The optimizer ranks its climbed sets this way for every metric.
- **±** is the paired standard error (1 σ) of a row's mean difference to the
  baseline over the row's own iterations. Rows in one **tie group** are not
  told apart from that group's first row at 3 paired standard errors.
- **Caps.** Upstream's: 40,000 iterations per lane (`BulkRankingMaxIterations`,
  lowered for very many rows), a 1,000-iteration floor, settle z 3.0
  (`BulkRankingSettleZ`). TMI and DTPS vary so much per iteration that at a 0.1 %
  target their rankings run to the cap and say so. Measured on the prot preset,
  trinket slot, six alternatives, iterations over every lane:

  | Metric | Target ± | Iterations | Verdicts |
  |---|---|---|---|
  | DTPS | 0.1 % | 280,000 (the cap) | |
  | DTPS | 0.5 % | 60,900 | one of six differs: a 1.5 DTPS gain (0.4 %) reads as a tie |
  | TMI | 0.1 %, 0.5 % | 280,000 (the cap) | |
  | TMI | 1 % | 181,300 | the same |

  Pass `target=0.1` when a smaller difference decides the answer.
- **Rows with the same values.** Two items the sim gives the same stats and no
  effect (Darkmoon Card: Twisting Nether and Hook of the Master Angler) make
  lanes with the same value in every metric and iteration. Lanes still the same
  at the 1,000-iteration floor, upstream's own test for a duplicate, share one
  run from there; each row reads as if it had run alone, and the note under the
  table counts them.
- **Imbues.** A dense sharpening stone or weightstone is swapped to fit each
  lane's weapon, as on the site; other imbues stay as the preset gives them.

Measured on a 12-thread desktop (prot preset, trinket slot, five
alternatives, Target ±0.1 % on both metrics): TPS ranked to the baseline about 4 s (current
gear 9,400 iterations, rows 1,000-9,400); TMI ranked together about 42 s
(every lane at the 40,000 cap, ±0.37 % reached). The fixed method this
replaced (two seeds × 4,000 iterations) took about 35 s for the same TMI
comparison.

## Upgrades

`sim_upgrades` (CLI `scryer sim upgrades`) answers "what is my next upgrade"
for a gear set, usually `character:<key>`, the way upstream's Drops mode
(`BulkSettings.single_change`) builds its candidates, over the items the
rules profile allows instead of one source's loot:

- **Candidates.** Every pool item the rules allow (with the set toggles) that
  the set does not wear, placed alone on the worn gear in each slot it fits:
  rings and trinkets in either slot, a two-hander in the main hand with the off
  hand left empty. Under a worn two-hander an off-hand or one-hand item makes
  no candidate. A placement that breaks a unique or limit-category rule is
  left out; the slot keeps its enchant, except that a two-hander over a worn
  one-hander takes the spec's first two-hand enchant (a one-hand enchant fits
  it too but is worth less). A random-suffix item takes its best
  suffix by EP (the sim's stat weights at the set, `quick`'s settings), run
  only when a candidate has more than one suffix.
- **Filters.** `slots` limits the slots placed in; `source` keeps items whose
  source text (zone and boss, vendor, quest, reputation, as the Source column
  shows) contains the text, case ignored.
- **Ranking.** Upstream's Batch ranking through `bisrun bulk`, at
  `sim_compare`'s seed, on every metric alike: the `top_n` rows (default 15)
  run together with the current gear until adjacent rows are in settled order
  or measured to the tie margin and each meets the Target ± (defaults as in
  Ranking), or
  to the 40,000 cap; every other placement leaves once it cannot reach those
  rows (upstream's cull, h(C) paired standard errors: about 4.3 for 1,200
  placements). Each row has its Δ ± paired standard error, a verdict against the
  current gear, a tie group, the other metrics' deltas and the item's source.
  The rows are single changes: two rows in different slots add up only
  roughly.
- **Inline or a job.** Up to 150 placements the tool answers at once; past
  that it starts a background job (`sim_job_status`, `sim_job_result`).
  `background` forces either; the CLI runs in place unless `--background auto`
  or `yes`.

Measured on a 12-thread desktop with a prot paladin's own gear, the whole pool
(1,013 items, 1,238 placements): TPS 145 s (shown rows at 32,600 iterations,
±0.4), TMI 159-172 s (shown rows at the cap). Items from Scholomance (38
placements), TPS: 65 s. The same rows through `sim_compare` give identical
numbers where both run the same iterations (TMI: every row at the cap). Those runs
were to Target ±0.1 %. A
`sim_compare` TPS row ranked to the baseline can stop at 1,000-3,000
iterations, so its Δ is only as precise as its ±: measured with fixed sims at
seed 77, Band of the Damned reads +4.6 at 1,700 iterations (where sim_compare
stopped it) and +10.1 at 27,800 (the upgrade row).

Ranking every placement to the baseline instead (upstream's Drops setting,
every candidate a row) took 510 s for the same TPS search and leaves the top
rows at the 1,000-iteration floor (±2.3), so their order is loose.

## Stat weights

`sim_weights` (CLI `scryer sim weights`) runs upstream's stat weights
(`sim/core/statweight.go`, the site's EP dialog) through `bisrun weights`. Per
stat, upstream runs the gear with the stat lowered and raised, at common seeds
with labeled random streams, and the weight is the mean paired difference per
point over both sides.

- **Steps.** 10 points below and above; armor 100; a rating, the amount that
  buys 1 % (crit 14, block rating 5, dodge 12, parry 15 for prot at the pin).
  Hit, expertise, spell penetration and HP5 are weighed above
  only (the Step column shows `+`), as hit and expertise stop counting at a cap.
  A weighed Armor adds an `ArmorNoMods` run, which the table leaves out.
- **Target.** By default each stat runs until its EP's 90 % ± is at most
  `target` (default 0.1, the site's default) in EP of the unit stat, on the
  asked metrics among TPS and DPS, else the spec's default metric, else DPS.
  Every stat starts at 500 iterations per side; the cap is 40,000 per side
  (`iterations` with a target sets the cap; upstream's site has none).
  Upstream's target cannot apply to DTPS or TMI: their columns come from the
  same runs, as far as the targeted metrics took them, so their ± is often
  wide. Ask for a tighter `target` for a tighter TMI column. A targeted metric
  whose unit stat's weight cannot be told from 0 is dropped from the target,
  and the output says so; a stat that stops at the cap is named.
- **Fixed count.** `iterations` alone runs that count per stat, half below and
  half above (an above-only stat runs half of it).
- **Output.** Per stat: the step, `n` (paired iterations over both sides; 0
  when the runs repeat the gear's exactly, which is a cap or a stat that
  changes nothing there), and per metric the weight relative to the unit stat
  with its standard error (1 σ). The base line is the gear's sim at the same
  seed to Target ±0.1 % on the spec's metric.
- **Weapons.** A spec that fights with weapons (`weights.weapons` in its file)
  also gets the worn weapon of each hand, as upstream weighs it. Per hand:
  `DPS at 3.8 s`, a point of weapon DPS on a weapon as fast as the worn one; and that
  split into `DPS` (what white hits make of it), `damage per hit` (what specials
  that add the weapon's damage make of it) and `speed (s)`, or `attacks per s` for the
  ranged slot (procs per hit and the rest that speed changes). A weapon is worth
  DPS × `DPS` + DPS × speed × `damage per hit` + speed × `speed` (1 / speed ×
  `attacks per s` for the ranged slot), plus its stats. Upstream runs the worn weapon's
  DPS 5 lower and higher, at its own speed and at the far end of its kind's speeds
  (two-handers 2.6 to 3.9 s, daggers 1.3 to 2.0, other one-handers 1.5 to 2.9, ranged 1.8
  to 3.3). It is a run of its own, to 3 times the target's EP ± or 5,000
  iterations per side (more for a target below 0.1), so the stats' numbers and time do not
  change; it adds 1 to 9 s. The two-seed method has none.
- **What the weapon weights are for.** A first ranking of weapons; `sim_compare` decides.
  Measured on the 8 weapon specs' preset gear, against full sims of up to 60 weapons of the
  worn one's kind per spec: the correlation with the simmed DPS (prot: TPS) is 0.90
  (`prot_paladin`) to 0.995 (`sv_hunter`) with all three, and 0.41 to 0.90 with the DPS
  weight alone; the median miss is 1 to 18 DPS (12 TPS), up to 66 for weapons with a proc or far from the
  worn one. For `feral_cat` both are 0.996: the form sets its attack speed, and
  `damage per hit` and `speed` read 0. EP still holds no weapon damage: `sim_compare`'s `top_n`, the
  optimizer and `sim_upgrades` rank weapons by sims.
- `method="two-seed"` (CLI `--method two-seed`) runs the older method instead:
  each stat raised by `WEIGHT_DELTAS` (`consts.py`) and simmed with one seed per
  job, at two seeds, the weight their mean and the ± half their spread
  (`iterations`, default 8,000, per job).
- **EP.** The optimizer's EP and the EP candidate lists of `sim_compare`'s
  `top_n` and close-calls use these weights too, on the objective's metric: to
  an EP ± on TPS or DPS, a fixed count per stat on DTPS or TMI (`weight_target`
  and `weight_iters` of the budget; `quick`'s for the candidate lists).
- **Hit and expertise caps.** A finished set sits at or past the hit cap, where
  hit weighs next to nothing: 0 for `enh_shaman` on its preset gear, 0.03 of an
  Agility for `mm_hunter`, 0.47 of a spell damage for `ret_paladin`. The
  optimizer builds from other items, below the cap, so it measures both ratings
  again with 40 rating taken off (80, then 160, while that is still at the cap;
  `CAP_STEPS`). A rating worth 1.25 times as much there (`CAP_RAISE`) gives the
  climb a second candidate list per unscreened slot. Hit past the cap still has
  to win its sim, so sets stop at it. Quick optimizes, without and with the
  second list: `enh_shaman` 1033.3 and 1055.8 DPS, `ret_paladin` 928.0 and 946.2,
  `mm_hunter` 1011.2 and 1024.6, `sv_hunter` 1076.1 and 1080.2 (±0.5 each);
  `shadow_priest` and `prot_paladin` (TPS) the same, for 6 to 45 s more.
  `sim_compare`'s `top_n` and close-calls pick their EP candidates from both
  lists too, so an item with hit is tried where the worn one holds the set's hit.
  Measured on the optimized `ret_paladin` set: the best neck, cloak and ring to
  replace the worn ones come from the second list, 8 to 11 DPS ahead of the best of
  the first.

Measured on a 12-thread desktop, prot preset, 18 stats:

| Run | Time | Notes |
|---|---|---|
| target 0.1 on TPS | 9-10 s (12.5 s with the base sim and startup) | n 500-10,000 per stat |
| target 0.1 on TPS and DPS | 6-7 s | |
| target 0.03 on TPS and DPS | 36-43 s | expertise and block rating stop at the cap |
| 4,000 iterations fixed | 10 s | |
| two-seed, 8,000 × 2 | 41 s | |

Compared with the two-seed method on the same gear (both measured): every
TPS, DPS, DTPS and TMI weight agrees within 3 combined standard errors once the
two-seed method's own spread is measured over 8 seeds (its two-seed ± understates
it: expertise TPS ±0.020 from two seeds, ±0.026 from eight). Expertise reads about
3 % lower on upstream's run (TPS 2.27 ±0.02 vs 2.34 ±0.03; DPS 2.66 vs 2.73),
z 2-2.6; the cause is not isolated. Weights with almost no noise (Str and Armor
DTPS, SP TMI) differ by up to 0.003 per point between the methods, many standard
errors apart: the two differ in step size, in one- or two-sided steps and in
random streams, and which of those causes it is not isolated.

## Optimizer

1. Stat weights at the starting gear, for EP, on the sim's own stat weights
   (see Stat weights): to the budget's EP ± on a TPS or DPS objective, its
   fixed count per stat on DTPS or TMI.
2. Seeds: EP-greedy, or the given start set with disallowed slots refilled;
   plus one seed per forced set of the spec file: each `seed_sets` entry whose
   pieces the rules all allow (the PvP 6pc sets; one version of each piece is
   enough), and per set toggle its
   `on_pieces` while on (tank pieces for `dtps`/`tmi`, the others for
   `tps`/`dps`: Soulforge 8pc) or its `off_seed_sets` while off (Lightforge).
   Over a start set, forced pieces replace its slots, so the seed can reach a
   set bonus a one-slot climb cannot.
3. With a toggle on and no `seed_from`, the newest non-stale sim result with
   the same spec, rules and objective and every toggle off is the start set.
4. Screen: every allowed item of the spec's screen slots simmed in the first
   seed; with mixed hands, weapons are simmed in a set of their own kind (a
   two-hander alone, a one-hander or off-hand item beside the EP-best other).
   Procs, on-use effects and weapon damage do not show up in EP.
   Every candidate runs a fifth of the budget's screen iterations; the best of each
   slot (three times the screen top, for a mixed main hand of each kind), and those
   within a standard error of the last of them, then run all of them, and only that
   score counts. A slot
   whose pair is screened (`trinket2`, `finger2`, `off_hand`) climbs over the
   pair's screen, for the items that fit it. An item that clashes with the first
   seed's other slots, such as its other unique trinket, cannot be screened: the
   climb tries it wherever it fits by then.
5. Climb: per seed, in parallel, slot by slot in a shuffled order. Every
   candidate swap is simmed with one seed, and the best one that beats the
   current score by 0.05% is kept. Armor slots try the top EP candidates, and as
   many again by EP below the hit and expertise caps (see Stat weights);
   screened slots try the top screen results; configured set pieces are always
   tried. A spec whose main hand takes both kinds also tries the other kind
   there: the top two-handers with the off hand emptied, or the top three
   one-handers with each of the top three off-hand items. The new weapons carry
   the spec's first enchant that fits them (`enchant_fits`, upstream's rule).
6. Finish: the best climbed sets by climb score (Finish seeds), each improved a
   change at a time. Every swap of one slot (twice the armor candidates, the
   screened items, the other hand kind, the items of the other climbed sets) runs
   a short sim (Finish iters). The best of them (Finish moves, at most two of one
   slot) and every pair of those are ranked against the set on the Batch ranking
   to the Finish Target ±, and the first row is taken when it is ahead by 0.05 %
   and by 2 paired standard errors. When none is, every two pieces of an item set
   that together switch on a bonus neither does alone are tried the same way,
   whatever each piece is worth alone: a short sim picks the best of them (Finish
   moves), which are ranked to ±0.1 % on every budget. It stops when none of
   those is ahead either, or after 8 changes. The piece counts that give a bonus
   come from the sim.
   Two swaps can gain together what neither gains alone, through a set bonus or
   hit: a climb of one slot at a time stops short of those. For `dtps` and `tmi`,
   whose rankings run to the iterations cap, `standard` and `thorough` score the
   sets at a fixed count instead (3,000 and 5,000).
   `quick` takes four shortcuts. With more than 60 swaps, all run 100 iterations
   first and only the best 60 run Finish iters. After the first change, only those 60 and the
   swaps not tried yet are looked at again (the same goes for the set piece pairs,
   when there are more than 60). A set an earlier climbed set already went
   through, its rings or trinkets in either order, takes that one's result. `dtps`
   and `tmi` changes run on the Batch ranking, to ±0.35 % and ±1 %, and are taken
   when ahead by 0.05 % and by 1 paired standard error; `dtps_min_hp`, whose health
   floor the ranking does not score, stays on a fixed count (2,000, set piece
   pairs 8,000). These shortcuts are **not thoroughly tested**: see the
   measurements below.
7. Rank: the climbed and finished sets (seeds that climbed to the same set share a row)
   are ranked against the starting gear (the `seed_from` set, else the
   preset's) on the Batch ranking, every set a shown row, to the budget's
   final Target ±, until adjacent rows are in a settled order or measured to
   the tie margin. The first row is kept; for `dtps_min_hp`, the best
   objective score of the ranked means (the ranking itself is on DTPS).
   `sim_job_result` shows each set's mean, Δ to the starting gear, tie group
   and iterations.
8. Enchant pass on the kept set: all slots' options simmed in one batch per
   round, two rounds. With `standard` and `thorough`, one more climb pass
   follows with the chosen enchants.
9. Final sim to the budget's final Target ±, capped at 40,000 iterations.

| Budget | Weights: EP ± (TPS, DPS) | Weights: iters (DTPS, TMI) | Climb iters | Passes | Armor cands | Screen top | Screen iters | Enchant iters | Final Target ± | Finish seeds | Finish moves | Finish iters | Finish Target ± |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| quick | 0.1 | 4000 | 400 | 2 | 4 | 5 | 1000 | 2000 | 0.1 % | 2 | 8 | 400 | 0.2 % |
| standard | 0.05 | 8000 | 1500 | 3 | 6 | 7 | 1500 | 4000 | 0.05 % | 3 | 18 | 600 | 0.1 % |
| thorough | 0.03 | 16000 | 2500 | 4 | 8 | 10 | 2500 | 4000 | 0.05 % | 4 | 22 | 1000 | 0.1 % |

The weights step, measured on the prot preset (12 threads, 18 stats): about
6 s, 21 s and 41 s at EP ±0.1, 0.05 and 0.03 on TPS; 10 s, 22 s and 44 s at
4,000, 8,000 and 16,000 iterations per stat.

Measured on a 12-thread desktop: `quick` with T0.5 on takes about 220 s for
TPS and for TMI (the TMI ranking and final sim run to the 40,000-iteration
cap, about 40 s of it); with T0.5 off, TPS took about 160 s before the ranking
step was added (not re-timed). Those runs screened every item at the full count.
With the two-stage screen a `quick` run of `sub_rogue` takes about 200 s, 45 s of it
the screen (543 items, 110 of them at the full count).
Measured on `sub_rogue`, `fury_warrior` and `shadow_priest`: the first stage keeps
every slot's five best items by the full count. The `quick` sets of
`sub_rogue`, `fury_warrior`, `enh_shaman`, `mm_hunter` and `sv_hunter` sim the same
DPS with it as with every item at the full count.
`standard` and `thorough` have not been timed, nor their first stage checked.
The runs timed here and below climbed at 1,000 iterations.

`quick` climbs at 400 iterations, measured against 1,000 (T0.5 on, pre-raid Horde
rules; iterations are the whole run's):

| Spec, objective | Iterations at 1,000 | At 400 | The set found at 400 |
|---|---|---|---|
| `shadow_priest`, DPS | 1.09 M | 0.84 M | the same |
| `sub_rogue`, DPS | 1.89 M | 1.54 M | 0.8 DPS better (0.07 %) |
| `prot_paladin`, TPS | 1.55 M | 1.20 M | 2 TPS worse (0.1 %) |
| `prot_paladin`, DTPS | 2.70 M | 2.40 M | 3 DTPS better (1.2 %) |
| `prot_paladin`, TMI | 4.30 M | 3.90 M | the same |

The finishing pass, measured on `quick` with T0.5 on and pre-raid Horde rules: it
changes the climbed sets of `ret_paladin`, `mm_hunter`, `sv_hunter`, `feral_cat`,
`enh_shaman`, `fury_warrior`, `prot_paladin` (TPS) and `balance_druid`, and finds
nothing to change for the other five specs. From one set of climbed seeds,
`ret_paladin` sims 978.0 DPS with it and 958.7 without, `sv_hunter` 1082.0 and 1075.2,
`mm_hunter` 1024.2 and 1017.4. On the 13 finished sets no single item of the pool
is ahead (`sim_upgrades`). Whole runs took 55 to 95 s for the five casters and 185 to
335 s for the others timed, `ret_paladin` 274 s. Those runs did not try the pairs of
set pieces.

The pairs of set pieces, measured on `quick` with T0.5 on and pre-raid Horde rules,
from one set of climbed seeds with and without them (20,000 iterations, two seeds):

| Spec | DPS gained | Pairs taken on the way to the kept set |
|---|---|---|
| `combat_rogue` | 9.8, 10.3 | Darkmantle chest and wrist |
| `ele_shaman` | 8.0, 7.8 | The Five Thunders head and wrist |
| `ret_paladin` | 3.3, 3.2 | Soulforge wrist and waist |
| `sub_rogue` | 2.8, 1.7 | Darkmantle chest and wrist, then hands and legs |
| `mutilate_rogue` | 1.8, 1.6 | Devilsaur hands and legs |

The other ten specs, and `prot_paladin` on DTPS, keep the set they had. Whole runs
took 74 to 377 s, 3 to 36 s of it the short sims of the pairs.

The measurements of the finishing pass above ran without `quick`'s shortcuts and with
14 finish moves. The shortcuts with 8 finish moves, measured in a prototype against
that pass (T0.5 on, pre-raid Horde rules, from one set of climbed seeds; iterations are
the finishing pass's alone; the difference is that of the finished sets, on two seeds):

| Spec, objective | Iterations without | With | The set found with them |
|---|---|---|---|
| `sub_rogue`, DPS | 758 k | 418 k | the same |
| `ret_paladin`, DPS | 632 k | 320 k | the same |
| `enh_shaman`, DPS | 638 k | 362 k | the same |
| `sv_hunter`, DPS | 441 k | 251 k | the same |
| `prot_paladin`, TPS | 578 k | 337 k | the same |
| `combat_rogue`, DPS | 756 k | 475 k | 0.7 and 0.7 DPS better (±0.3) |
| `ele_shaman`, DPS | 653 k | 462 k | 0.9 and 0.8 DPS better (±0.25) |
| `mm_hunter`, DPS | 696 k | 324 k | 0.8 and 0.5 DPS worse (±0.35) |
| `fury_warrior`, DPS | 838 k | 431 k | 1.3 and 1.9 DPS worse (±0.34) |
| `prot_paladin`, DTPS | 1,583 k | 464 k | the same |
| `prot_paladin`, TMI | 3,142 k | 563 k | the same |
| `prot_warrior`, DTPS | 1,942 k | 403 k | a tie (±1.2) |
| `prot_warrior`, TMI | 1,564 k | 332 k | a tie (±0.02) |

NOT MEASURED: a whole `quick` run with the shortcuts as shipped, its time, the other
specs, `dtps_min_hp`, rules other than pre-raid Horde, and what each shortcut does on
its own.

Objectives: `tps`, `dps`, `dtps` (ties broken by TMI), `tmi` (ties broken by
DTPS), `dtps_min_hp:<N>` (DTPS plus 0.1 per HP below N).

The optimizer and the comparisons enforce what the sim does not, over every
slot of the set: a unique item is worn once, a main-hand or off-hand weapon goes
only in its own hand, no off-hand item is worn beside a two-hander, and a limit category's items are worn up to the category's count
(707 Pix Xizzix trinkets and 710 Watchers signets: one; 708 Artisan's Tier,
legs, hands, shoulders and feet: see below).
The count is the rules profile's `limit_quantity` for the category, else the
item database's `limitQuantity`, else 1. `sim_compare` lists an item that
would break a rule under skipped, with the reason. `sim_job_result` lists items
the rules excluded that rank above the chosen item by EP, with the rule that
excluded each.

Artisan's Tier depends on the character: in game, a special quest unlocks one
piece and Honored a second. Whether the second also needs a crafting
profession is not known. The client's `ItemLimitCategory` 708 states 1, plus
1 under a player condition the client does not ship; upstream's item database
states 2. Set `"limit_quantity": {"708": 1}` in a rules profile for a
character that may wear one.

## Specs

`config/specs/<spec>.toml`, one file per spec, holds only choices; the keys
are commented in `prot_paladin.toml`. What the class can equip, which races it
can be and whether the spec dual wields come from the sim's tables (`bisrun
tables`), read from the class and spec of the spec's preset.

| Key | Holds |
|---|---|
| `label`, `preset`, `preset_source`, `preset_vars`, `character` | name, preset JSON, the `.siml` it is made from (or a list: a setup, then the build, gear or rotation files laid over it), the rotation variables set over that (`{ "Use Slice and Dice" = true }`), the exporter's class and spec and, optionally, a `talent` (`name`, `tree`, `index`) the rotation needs: a character without it is not matched |
| `default_rules`, `default_metric` | defaults when a call names none |
| `[pool]` | `phase`, `max_req_level`, `min_quality`, `min_ilvl`; `main_hand` (`one_hand`, `two_hand`) and `off_hand` (`shield`, `held`, `one_hand`); optionally `weapon_types` (`axe`, `dagger`, `fist`, `mace`, `polearm`, `staff`, `sword`), the only ones the hands take, for a rotation that needs them, and `exclude_items`, item ids the sim overrates for the spec |
| `[weights]` | `stats` measured by `sim_weights` and for EP; `unit`, the stat each metric is normalised to and its EP divides by; `weapons`, the hands (`main_hand`, `off_hand`, `ranged`) whose worn weapon `sim_weights` measures |
| `[enchants]` | enchant effectIds per slot name, the first the default. Only enchants of the `[pool]` phase on that slot: later ones are not in the game yet. Nothing filters them; a unit test checks every spec file against the sim's db |
| `[optimizer]` | `screen_slots`, `close_call_slots`, `seed_sets`, `climb_set_ids` |
| `[toggles.<name>]` | `label`, `set_id`, `default`, `on_pieces.tank` / `.dps`, `off_seed_sets` |

An item fits a slot as upstream's `canEquipItem` decides
(`sim/core/bulk/item_rules.go`): rings and trinkets for everyone; a weapon
when the class uses its weapon type, two-handed only where the class can, an
off-hand weapon only for a dual-wield spec (shields and held items aside); a
ranged item by ranged weapon type; armor up to the class's heaviest type, so
an item the sim's db gives no armor type fits every class. Items with a class
allowlist fit only those classes. The spec file's hands narrow this: the two
tank specs fill a one-hander and a shield, ret, the hunters, `fury_2h_warrior` and
`arms_warrior` a two-hander, so polearms are in their pools, and `fury_warrior` and the rogue a
one-hander in each hand. `weapon_types`
narrows it further: `mutilate_rogue` takes daggers only, because Mutilate cannot be
used without one in each hand. "Plate only" stays a rules choice (`armor_slots_plate_only`): upstream
lets paladins wear every armor type.

The pool cache key holds a hash of the spec's `[pool]` choices and its
class's tables, so a changed spec file recomputes the pool.

## Rules profiles

`<data_root>/sim/rules/<name>.json`, the user's own. Keys are documented one
by one in `scryer/modules/sim/rules.py`; `faction` and `race` are required,
every other key is optional. The race must be one the spec's class can be in
the sim's race table; a pair the original game did not have (Undead paladins,
the Skyborne races) prints with a note that it is valid in WoW Forever. A
profile is hashed as canonical JSON; every result and saved sim result
records the hash.

Two templates ship in `config/rules/`, `horde` and `alliance`:

```
scryer sim rules new my_prot --from horde --race RaceUndead
scryer sim rules show my_prot
```

A template excludes the enemy faction's items by name
(`exclude_enemy_patterns`; `exclude_alliance_patterns` is read the same way)
and the sim db's unsourced epics, and allows everything else; add the
exclusions you want (raid zones, reputations, crafts, random suffixes). The
patterns are substrings, or match the start of the name with a leading `^`
(`^Champion's` leaves the Alliance rank Knight-Champion's alone): at f93a4906
the horde list matches 610 items, 26 of them without a PvP source (crafted
Sentinel's plate among them), and the alliance list 593, 9 without one (such as
Champion's Legplates). The sim db names the
faction that Premier rank gear is sold to, and the other side's is excluded by
that as well as by the `Premier <material>` patterns. Remove a pattern to keep the
other items it matches.

The sim's item database lists no source for some items, including new raid
loot it has not sourced yet: at f93a4906, 22 epics of item level 70-75, such
as Gloves of the Fallen Prophet. `allow_unknown_source` (on by default) admits every
unsourced item, so zone and difficulty exclusions do not reach these.
`exclude_world_boe_epics` with a `max_unsourced_id` above every item id
excludes all unsourced epics; check `sim_job_result`'s "source unknown" rows
after a pin change.

## Saved sim results

Saved results are previous data, never ground truth. A result is **stale**
when the sim sha, the sim's `db.json` hash or its rules profile hash differs
from the current one. Re-sim a stale result before quoting it. The store
starts empty.

A result keeps a snapshot of its rules profile (`rules_snapshot` in
`meta.json`). After a profile edit that only adds exclusions,
`scryer sim rebase-rules <result>` re-stamps it with the new hash, and
refuses unless both hold: every pool item the new profile allows, the old one
allowed too; and no saved set holds a newly excluded item. A set that was
best over the old items and is still allowed is then still best over the new
ones. Any other rules change means a re-sim. For a result with no snapshot,
pass the old profile with `--old-profile`; its hash must match the result's
stamp.

## Sim behaviour the tools account for

- **Seeds.** The sim seeds iteration *i* with `RandomSeed + i`. Seeds 77 and
  78 share all but one iteration and give near-identical results, so a second
  independent seed sits `SEED_STRIDE` (10,000,019) away. The optimizer's
  ranking and final sim use seeds clear of every climb seed's iterations.
  A Target ± run and a ranking lane reproduce a fixed run at the same seed:
  measured, the bulk baseline at 5,400 iterations equals a fixed 5,400-iteration
  sim at that seed to every digit.
- **Repeatability.** Measured: the same command with the same bisrun build,
  rules and seeds gives identical numbers on repeated runs.
- **GearStats** holds what the class makes of an item's stats: attack power from
  Strength, mana from Intellect. A stat weight counts those already, so the pool
  measures the conversions and takes them out. Measured on all 13 specs, items
  without a random suffix: the stats left match the item database's (armor and
  health not compared).
- **GearStats** includes base stats and imbues; item stat vectors subtract the
  empty-gear baseline. Every main hand carries the preset's weapon oil or stone.
- **Enchant effectIds** can serve several slots under different names; names
  are chosen by slot.
- **`limitCategory` is not enforced by the sim**, including an item paired
  with itself (Adaptive Combat Assistant is not unique but is limit category
  707).
- **All potions share one 2 minute cooldown**: offensive (Spellblasting, Frenzy, Mighty Rage),
  defensive (Stoneshield, protection, healing) and mana. Drinking one locks the rest, so
  a preset's `resource_pot`, `defensive_pot` and `offensive_pot` compete for the same
  drink. Measured in the client data (build 1.60.1.71619) and the sim's item db: every
  potion the sim holds is in spell category 4, stated on the item or, as for the
  Spellblasting and Frenzy potions, on its spell. The category cooldown is 120 s, but
  300 s for four draughts (Major and Superior, Healing and Mana). The sim
  applies it, a potion drunk before the pull included: one simmed 180 s `prot_warrior` fight
  drinks Major Frenzy at -1.5 s and 118.9 s and no other potion. Healthstones,
  Demonic and Dark Runes and Thistle Tea are not potions: they share a 2 minute
  cooldown of their own (category 1153).
- The preset boss deals no magic damage; `tschool` models magic melee.
- **TMI counts healing.** A tank's TMI windows take the health healed (the
  player's healing model and regen) from the damage taken, so TMI and the
  chance of death depend on the preset's `healingModel`: both tank presets' is 550 HPS
  against the Raid Target. Overhealing and raises of maximum health stay out.
- **Health per Stamina is 15** beyond the first 20 points, which give 1 each.
- The `trash62` encounter overrides the Raid Target's level, minimum damage,
  health and duration; the target keeps its creature melee damage modifier
  (1.05), which the sim treats as already part of the minimum damage.

## Tests

```
python -m unittest tests.test_sim
```

Objectives, seeds, paths, registration, error envelopes and the job runner
run anywhere. The item database, rules, limits, harness and character tests
read the built sim of the data_root the user's `SCRYER_DATA_ROOT` names,
read-only, and skip without one; everything they write goes to a temporary
data_root, with an invented rules profile and invented characters.

## Limits

- Nineteen specs are configured (`prot_paladin`, `ret_paladin`, `sv_hunter`,
  `mm_hunter`, `aff_warlock`, `shadow_priest`, `enh_shaman`, `fury_warrior`,
  `fury_2h_warrior`, `arms_warrior`, `prot_warrior`, `sub_rogue`, `combat_rogue`,
  `mutilate_rogue`, `ele_shaman`, `balance_druid`, `feral_cat`, `arcane_mage`, `arcane_fire_mage`).
  Others need a preset JSON (`scryer sim preset`) and a spec file in `config/specs/`.
- A one-slot swap does not move between a two-hander and a one-hander with an
  off hand: placing a two-hander beside an off-hand item, or an off-hand item
  beside a two-hander, is refused. `sim_optimize` does weigh one against the
  other for a spec that takes both
  (`aff_warlock`, `shadow_priest`, `ele_shaman`, `balance_druid`, `arcane_mage`,
  `arcane_fire_mage`),
  and `sim_upgrades` tries a two-hander over a worn pair.
- **Howling Hide is left out of both tank specs' pools** (`exclude_items`). Its proc lowers
  the enemy's attack power by 60, and the sim adds that to Demoralizing Shout. In game the
  two do not stack (player-reported, not measured here), and a raid boss has the shout on it.
  Upstream's logs show the debuff landing beside the shout, not whether it lowers the damage.
  Counted as stacking, the cloak sims 7 to 8 DTPS ahead of Cloak of Warding; without
  the proc it is 8 behind. `sim_compare` still sims it when it is named or owned, proc
  included: discount that gain.
- `prot_paladin`'s pre-raid `dtps` set takes 241.5 DTPS with Cloak of Warding (pre-raid Horde
  rules, T0.5 on, Undead, 20,000 iterations). The quick `tps` set sims 1847 TPS and has a
  chance of death of 72 % under the preset's 550 HPS of healing: compare it with a `dtps`
  or `tmi` set before wearing it.
- `ret_paladin` sims the Unsealed Wrath build only. The Holy Shock build
  (`builds/holy_shock.siml` upstream) uses another APL and an item-swap set,
  and has no preset.
- `sv_hunter` sims the melee weave with no pet (Lone Wolf) and weaves with
  whatever is in the main hand. `mm_hunter` sims the turret: every shot from
  12 yards, never a melee swing, with a raptor out. Upstream's other hunter
  builds (Beast Mastery, Survival at range, dual-wield melee) use other APLs,
  pets and consumables and have no preset; a Beast Mastery character has no
  local spec, and a Survival one sims as the weave.
- `mm_hunter`'s pool holds two-handers only, as upstream's turret sets do. On
  the preset gear the best one-hander pair (both with Agility) sims 8 DPS below
  Legionite Glaive, the preset's two-hander.
- `mm_hunter`'s weights for Intellect, Spirit and MP5 follow how short of mana
  the setup runs. On the preset gear Intellect is 0.50 and MP5 0.22 of an
  Agility; without Judgement of Wisdom they are 0.86 and 1.14. They sit below
  the site's published Turret EP (0.81 and 0.66), which upstream measured
  before the turret downranked Aimed Shot on low mana and carried a mana oil;
  with that APL and no oil they are 0.75 and 0.59.
- `aff_warlock` sims upstream's Wrack build only: Wrack channelled over
  Corruption, Bane of Agony and Siphon Life, a succubus out. Upstream's other
  warlock builds (both Demonology builds, Destruction) have no preset,
  and an Affliction character without the Wrack talent is not matched to the
  spec: the rotation fills with Wrack, and SM/Ruin talents sim 399 DPS on it
  against 1099. `spec="aff_warlock"` then sims its gear on the preset's talents.
  Stamina and fire damage weigh 0 for the build and are not measured.
- `shadow_priest` sims upstream's Shadow setup only: Shadow Word: Pain,
  Devouring Plague, Mind Blast and Shadow Word: Death over Mind Flay in
  Shadowform. Holy and Discipline have no preset, and neither does Smite. A
  Shadow character without Mind Flay is not matched to the spec: the preset's
  talents less Mind Flay sim 613 DPS against 1032. Without Shadowform they sim
  771, which the sim runs as it stands.
- `shadow_priest`'s haste weight is slightly negative (-0.17 ±0.05 of a spell
  damage at +10 rating on the preset gear; the site publishes -0.09). It is a
  slope, not a rule: +40 rating gains 7.3 DPS there. Its hit weight falls with
  the hit already worn: 1.06 on upstream's pre-raid gear, 0.69 on the preset's.
- `shadow_priest`'s weights on upstream's pre-raid gear match the site's
  published Shadow EP within 0.15 for every stat but spell penetration (3.21
  against 2.49). Upstream changed how spell penetration works after publishing
  those; whether that is the whole difference is not measured.
- `enh_shaman` sims upstream's Enhancement setup only: a two-hander with Windfury
  Weapon and an Elemental Sharpening Stone, Stormstrike, Lightning Bolt at five Maelstrom Weapon
  stacks, shocks and Fire Nova. Restoration has no preset.
  Upstream's setup carries a Manual Crowd Pummeler swap set, switched off.
- `enh_shaman`'s pool holds two-handers only. The sim's table lets no shaman dual
  wield, and on a pre-raid set the best one-hander with a shield or held item sims
  73 DPS below the best two-hander.
- `enh_shaman`'s preset gear is about 11 rating below the hit cap: +10 rating gains
  19 DPS there, +20 gains 21 and more gains nothing; 10 rating off costs 17. Below
  the cap a point is worth 7 to 8 attack power, at it 0. On upstream's pre-raid gear
  Strength, Agility, Intellect, armor penetration, hit, haste, crit and expertise
  match the site's published EP within 0.2; spell penetration (4.75 against 3.09),
  nature damage (1.00 against 0.69) and spell damage (1.57 against 1.38) are higher,
  Spirit (-0.05 against 0.28) and fire damage (0.57 against 0.69) lower. The cause of
  each difference is not isolated.
- `fury_warrior` sims upstream's dual-wield Fury build only (18/33/0: Bloodthirst,
  Whirlwind and Heroic Strike, with Rend, Overpower and Spearing Strike from
  Battle Stance). A Fury character
  without Dual Wield Specialization is not matched to the spec: the two-hander
  talents sim 1077 DPS on it against 1185. One with Two-Handed Weapon Specialization is
  matched to `fury_2h_warrior`, one with neither to no spec; `spec="fury_warrior"` then
  sims its gear on the preset's talents.
- `fury_warrior`'s hit weight stays high past the 8 % cap of special attacks,
  since white swings with two weapons go on missing: 2.1 attack power per point on
  the preset gear. +40 rating gains 29 DPS there and +200 gains 80. Below the cap it
  is worth more: 40 rating off costs 63 DPS. Optimized sets therefore carry hit past
  8 %, unlike the two-hander specs'.
- `fury_warrior`'s weights on the preset gear match the site's published EP for
  that set within 0.1 for Strength, armor penetration, hit, haste and expertise;
  Agility (1.47 against 1.69) and crit (2.01 against 2.21) are lower. The cause is
  not isolated.
- `fury_2h_warrior` sims upstream's "Fury 2H" build only (20/31/0: Bloodthirst,
  Whirlwind and Heroic Strike with one two-hander, Rend, Overpower and Spearing Strike
  from Battle Stance). A Fury character with Two-Handed Weapon Specialization is matched
  to it. On this rotation and gear the build sims 1122 DPS, without that talent 1066,
  with the dual-wield talents 1074. `fury_warrior`'s preset sims 1185 on its own gear.
- `fury_2h_warrior`'s pool holds two-handers only. `fury_warrior`'s two preset weapons
  sim 1045 DPS on this preset in place of its two-hander.
- `fury_2h_warrior`'s hit stops at the 8 % cap of special attacks, since one weapon has
  no dual-wield miss chance: the preset gear is at it, where +200 rating gains 3.5 DPS and
  40 rating off costs 60. Expertise runs out within 20 rating of the preset gear's: +20
  gains 9 DPS and more gains nothing.
- `fury_2h_warrior`'s weights match the site's published EP within 0.15 for Strength,
  armor penetration, haste, expertise and main-hand DPS, on the preset gear and on
  upstream's pre-raid gear. Agility (1.67 against 1.87, and 1.77 against 1.94) and, on
  the preset gear, crit (2.32 against 2.51) are lower. The cause is not isolated. The
  site's pre-raid hit EP (5.17) is its value below the cap; at the cap a point is worth 0.1.
- `arms_warrior` sims upstream's "Arms" build only (32/18/1: Mortal Strike, Slam after a
  swing, Overpower, Rend and Spearing Strike in Battle Stance; Whirlwind only on two or
  more targets). An Arms character without Mortal Strike is not matched to it: the build
  sims 1184 DPS on the preset gear, without Mortal Strike 1014, with either Fury build's
  talents about 906. `spec="arms_warrior"` then sims its gear on the preset's talents.
- `arms_warrior`'s pool holds two-handers only. `fury_warrior`'s two preset weapons sim
  986 DPS on this preset in place of its two-hander.
- `arms_warrior`'s hit stops at the 8 % cap, as `fury_2h_warrior`'s does: +200 rating
  gains 4 DPS on the preset gear and 40 off costs 64. Expertise gains 11 DPS at +20 rating
  and 12 at most.
- `arms_warrior`'s weights on the preset gear match the site's published EP for that set
  within 0.1 for every stat it lists and for main-hand DPS. On upstream's pre-raid gear expertise
  is higher (2.10 against 1.57); the site measured that set with other talents. Whether
  that is the whole difference is not measured. The site's pre-raid hit EP (5.03) is its
  value below the cap.
- `prot_warrior` sims upstream's rotation for a one-hander and a shield (Shield Slam,
  Revenge, Concussion Blow, Heroic Strike) on its "Balanced" build (4/15/32). A Protection
  character with Shield Slam is matched to it and simmed on its own talents; without the
  talent the preset gear sims 1748 TPS against 2116, and such a character is not matched.
  `spec="prot_warrior"` then sims its gear on the preset's talents.
- Upstream's "Offensive" build has the same rotation and no preset here. On the Balanced
  preset gear its talents sim 2189 TPS and 426 DTPS against 2116 and 390; on its own gear
  2336 TPS and 437 DTPS.
- `prot_warrior`'s hit stops at the 8 % cap: on the preset gear +20 rating gains 21 TPS and
  more gains nothing, 40 off costs 94. Expertise gains 76 TPS at +40 rating and 104 at most.
- `prot_warrior`'s Defense, dodge and parry have negative TPS weights on the preset gear
  (-0.5, -0.2 and -0.1 Strength per point). A set optimized for threat gives them up: pre-raid it
  has a chance of death of 17 % under the preset's 550 HPS of healing. Compare it with a
  `dtps` or `tmi` set before wearing it.
- `prot_warrior`'s quick pre-raid `dtps` set takes 302 DTPS. The best single swap left on the
  quick `tps` set is worth 5 TPS (0.25 %); `sim_upgrades` on the finished set finds it.
- The site's published EP for `prot_warrior` is 0.6 x threat (Strength = 1) plus 1.15 x TMI
  (Stamina = 1), measured on another fight than the preset's: a boss that swings every
  2 s for 2601, not every 3 s for 5085, and 760 HPS of healing. On that fight our weights
  give the site's EP for the preset gear within the noise. On the preset's, expertise is worth more
  (2.0 against 0.8) and Defense, dodge and parry about 0 (against 0.5, 0.2 and 0.2).
- `sub_rogue` sims upstream's "Subtlety Death Mark" build only (13/7/31):
  Hemorrhage and Ghostly Strike for combo points, Garrote out of Ghostly Strike and
  Vanish, Death Mark and Rupture as the finishers, no Slice and Dice, Eviscerate only as the
  fight ends, Deadly Poison on the main hand and Instant on the off hand.
  Upstream's Hemo Seal Fate build has no preset. A Subtlety
  character without Death Mark is not matched to the spec. On this rotation and gear
  the build sims 1311 DPS as an Undead, its Slice and Dice talents 1306, Hemo Seal
  Fate's 1189.
- `sub_rogue` fights from behind the target, and its pool takes every one-hander:
  Hemorrhage and Ghostly Strike have a higher weapon multiplier with a dagger, which
  the sim models, and neither needs one. Backstab and Ambush are not in the rotation.
- `sub_rogue`'s hit keeps its worth past the 8 % cap of special attacks, though less
  than fury's: on the preset gear 1.1 attack power per point, +40 rating gains 17 DPS
  and +120 gains 47, after which it stops. 80 rating off costs 54 DPS.
- `sub_rogue`'s weights match the site's published Subtlety EP for Strength, Agility
  and, on upstream's pre-raid gear, crit within 0.1. Hit (1.10 against 2.12), haste
  (0.79 against 1.43), expertise (1.55 against 2.42), armor penetration (0.25 against
  0.33) and physical damage (5.0 against 6.8) are lower. The site published its
  EP for an earlier Subtlety build and gear set; the cause of each difference is not
  isolated.
- `combat_rogue` sims upstream's "Combat Venom" build only (21/30/0): Sinister Strike
  for combo points, Shank for energy and Venom, Slice and Dice and Eviscerate as the
  finishers, Instant Poison on the main hand and Deadly on the off hand. Upstream's
  Sinister Strike and Backstab builds of Combat take Adrenaline Rush instead of Venom
  and have no preset, and a Combat character without Venom is not matched to the spec.
  On this rotation and gear the build sims 1189 DPS as an Undead, the Sinister
  Strike build's talents 1167 and the Backstab build's 1141. `spec="combat_rogue"` then
  sims its gear on the preset's talents.
- Slice and Dice is worth 45 DPS to `combat_rogue` on the preset gear, and the build's
  poisons 20 over the same two swapped. Its pool takes every one-hander: neither
  Sinister Strike nor Shank needs a dagger or a place behind the target.
- `combat_rogue`'s hit keeps its worth past the 8 % cap of special attacks: the preset
  gear carries 108 rating, 10.8 %, and there a point is worth 1.6 attack power, +40
  rating gains 22 DPS and +120 gains 55, after which it stops. 80 rating off costs 55.
  Expertise is at its cap on that gear and weighs 0; 40 rating off costs 29 DPS.
- `combat_rogue`'s weights on upstream's pre-raid gear match the site's published
  Combat Sinister EP within 0.12 for Strength, Agility, armor penetration and physical
  damage. Crit (1.54 against 1.70), haste (1.42 against 1.72), hit (1.81 against 2.42)
  and expertise (2.12 against 2.55) are lower, spell penetration (0.61 against 0.19)
  higher. The site uses one EP set for both of its Combat builds with Sinister Strike;
  the cause of each difference is not isolated.
- `mutilate_rogue` sims upstream's "Mutilate" build only (31/19/1): Mutilate for
  combo points, Shank for energy and Venom, Slice and Dice and Eviscerate as the
  finishers, Instant Poison on the main hand and Deadly on the off hand. An
  Assassination character without Mutilate is not matched to the spec: upstream's
  other Assassination build, Hemo Seal Fate, has no preset. On this rotation and gear
  the build sims 1185 DPS as an Undead and Hemo Seal Fate's talents 1209.
- Mutilate needs a dagger in both hands, so `mutilate_rogue`'s pool holds no other
  weapon. `sim_compare` still sims another one-hander when it is named, and a
  character's worn one: a sword in either hand of the preset gear takes Mutilate out
  of the rotation and leaves 394 to 417 of the 1185 DPS.
- Slice and Dice is worth 1 DPS to `mutilate_rogue` on the preset gear, and the
  build's poisons 23 over the same two swapped.
- `mutilate_rogue`'s hit keeps its worth past the 8 % cap of special attacks: the
  preset gear carries 128 rating, 12.8 %, and there a point is worth 1.3 attack power,
  +40 rating gains 17 DPS and +120 gains 42, after which it stops. 80 rating off costs
  47. Expertise is just below its cap on that gear: 20 rating more gains 12 DPS and
  any beyond that nothing, 40 off costs 28.
- `mutilate_rogue`'s weights on upstream's pre-raid gear match the site's published
  Assassination EP within 0.1 for Strength, Agility and armor penetration. Crit (1.86
  against 2.02), haste (1.34 against 1.93), hit (1.83 against 2.80), expertise (2.51
  against 2.77) and physical damage (9.7 against 10.6) are lower, spell penetration
  (0.80 against 0.65) higher. The cause of each difference is not isolated.
- `ele_shaman` sims the site's default Elemental setup on one target, with Wizard
  Oil on the weapon and no shaman imbue: Flametongue Weapon adds damage on melee
  hits, and the setup does not melee. Upstream's other talents (Shamanistic Focus)
  sim 1029 DPS on its preset gear against the default's 1016. Shields and held items
  are both in its off-hand pool.
- `balance_druid` sims upstream's one Balance setup (Moonkin Form, Starfire under
  Eclipse, Wrath otherwise). A Balance character without Moonkin Form is matched to
  it too, and sims in caster form.
- `feral_cat` sims upstream's Cat build only: Shred, Rip, Rake, Ferocious Bite and
  Shifting Power, never in Bear Form. Upstream's Hybrid and Bear builds have no
  preset, and neither does Restoration. A Feral character without Blood Frenzy, which
  neither of those builds takes, is not matched to the spec: on the cat's rotation
  and gear Hybrid's talents sim 952 DPS and Bear's 921 against 1009.
- `feral_cat` opens with a Manual Crowd Pummeler from the swap set, as the site
  does, and changes to the simmed main hand about 30 s in. That is worth 8 DPS on the
  preset gear, so a character without one reads that much high, and a main hand counts
  for the rest of the fight only. The optimizer never changes the swap set.
- `feral_cat`'s pool holds two-handers only: in Cat Form the paw takes the weapon's
  damage per second, and the best one-hander tried with a held item sims 993 DPS on the
  preset gear against 1034 for the best two-hander tried. EP counts neither Feral
  Combat skill (six items in the phase 1 pool carry it) nor Wolfshead Helm's energy,
  and the head slot is not screened: sim those with `sim_compare`.
- `arcane_mage` sims upstream's "Arcane" build only, in Mage Armor. Frostfire Bolt,
  Fire and Frost have no preset.
- `arcane_fire_mage` sims upstream's "Arcane Fire" build only (32/16/3), in Mage Armor:
  Arcane Wrath, Pyroblast at three stacks of Heating Up, Fire Blast on cooldown, Arcane
  Blast for its stacks and Scorch as the filler. An Arcane character with Heating Up is
  matched to it, one without it but with Arcane Wrath to `arcane_mage`: both builds have
  Arcane Wrath, and the spec whose file name sorts first wins. On this rotation and gear
  the build sims 1089 DPS and the Arcane build's talents 957; without Heating Up it
  sims 575. On `arcane_mage`'s rotation the two builds' talents sim 969 and 971.
- `arcane_fire_mage`'s hit stops at the spell hit cap: the preset gear is at it, where
  more hit gains nothing and 40 rating off costs 43 DPS. On upstream's pre-raid gear,
  below the cap, a point is worth 1.65 spell damage. Of a point of spell damage there,
  0.62 comes through Arcane and 0.38 through Fire.
- The Scroll of Imbue Precision (14 hit rating) of `arcane_mage` and `arcane_fire_mage`
  goes on a staff only. A one-hander sims without it and without another scroll in its
  place.
- The climb changes one weapon at a time. Replayed on a table of 165 simmed
  weapon pairs with weapons left out at random, that missed the best pair by more
  than 1 DPS in 6 of 2,000 cases, by 4.8 at most. It may put two copies of a
  weapon that is not unique in both hands; a character needs both.
- `quick`'s shortcuts in the finishing pass are not thoroughly tested. They were
  measured in a prototype on ten specs, where the set was at most 0.2 % worse; the shipped
  code has had no full optimize run. `standard` does not use them: check a `quick` set
  that matters with `sim_upgrades` or a `standard` run.
- The finishing pass changes two slots at a time at most. Its pairs are the swaps
  that sim best alone, and two pieces of one set that switch on a bonus. A set bonus
  that needs three or more new pieces at once is reached only by a forced-set seed.
  A pair of set pieces takes each slot's best piece of that set by EP (the best two
  for rings, trinkets and weapons), and counts only when ahead by 2 paired standard
  errors at ±0.1 %: a smaller gain can be missed.
- EP counts no weapon or bow damage: the main hand and ranged slots are
  screened by full sims, and `sim_job_result`'s excluded list, which is by EP,
  understates weapons.
- The sim db marks Signet of the Soulless Rider (284102) neither unique nor
  limit-category, so the optimizer can put it in both ring slots.
- AoE weights use the preset APL, which is mostly single-target.
- Item names come from the sim's database, not from `wow.db`.
- The envelope's `build` is not set: `build_info.json` does not record which
  client build the sim's item database was made from.
