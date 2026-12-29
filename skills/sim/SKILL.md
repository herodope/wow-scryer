---
name: sim
description: WoW Forever gear sims run locally on wowsims/forever with Scryer's sim tools - best-in-slot optimization, stat weights, item comparisons, AoE weights, sims of the user's own character. Use for any "what's BiS", "which item is better", "what is this stat worth" or "sim my gear" question about WoW Forever. Never answer from memory of other WoW versions or sim sites.
---

# Gear sims (Scryer)

Local wowsims/forever sims through Scryer's `sim_*` tools, or the same
answers from the shell: `scryer sim <command>` (`scryer sim -h`). Reference:
`docs/modules/sim.md`. `sim_status` lists the configured specs with their
default rules profile, metric and set toggles.

## Workflow

1. **Saved results first.** `sim_results_list`, then `sim_results_get` on a
   match. If the result is not stale (same sim sha, sim item db and rules
   profile hash), answer from it and say it is **saved data from <date>**, not
   a fresh sim. If it is stale, re-sim before quoting a number.
2. **Fast tools next.** One item vs another: `sim_compare`. What a stat is
   worth: `sim_weights`. A set's numbers, what each ability does and the order
   of casts: `sim_gear` (`cast_order=30` lists the first 30 seconds of one simmed
   fight). Each takes seconds to a minute. Quote casts per minute from the table;
   the order is one example fight, so never call it the only right order.
3. **The next upgrade, or what to farm: `sim_upgrades`** on the character
   (`gear="character:<key>"`). It tries every item the rules allow, one at a
   time in each slot it fits, and ranks the best `top_n` against the worn gear.
   With `source=` (a dungeon, boss or vendor, e.g. `"Scholomance"`) or `slots=`
   it answers in about a minute; the whole pool (about 3 minutes) starts a job:
   poll `sim_job_status`, then `sim_job_result`. Each row is one item on the
   current gear: two rows in different slots do not simply add up.
4. **`sim_optimize` only for a full set.** It returns a job id; poll
   `sim_job_status` (cheap) until done, then `sim_job_result`. `quick` takes a
   few minutes; `standard` and `thorough` take longer. Offer
   `sim_results_save` for a result worth keeping, and `sim_export` when the
   user wants to import it.
5. **Always state** the budget, the iterations or the Target ± reached, and
   the noise (`±`) of every number you report. A difference inside its `±` is
   a tie: say so instead of ranking. `sim_compare` gives each row a verdict
   against the current item (`ahead`, `behind`, `tie`, `unsettled`) and a tie
   group, from the sim's own ranking rule: quote them, and never rank rows the
   ranking calls tied.

Gear arguments take `.gear.siml` text, a sim result set id (`<id>/<set>`), an
optimize job id, `preset`, or `character:<key>`.

When a tool says the sim is not built, tell the user to run
`scryer sim build --setup-toolchains` once (it downloads Go and protoc into
the data folder and builds; about 800 MB and a minute or two, INSTALL.md
step 7). When it says no rules profile
exists, tell the user to make one from a template (see Rules profiles) and ask
which items they accept.

## The user's own characters

When the question is about the user's character ("my gear", "should I swap
this trinket"), start from the character, not the preset:

1. `character_list` / `character_get` give what the character wears, its
   talents and professions, when each part was saved, and its
   `sim_gear_arg` (`character:<key>`).
2. Pass that as `gear`. The spec comes from the character (a spec `sim_status`
   lists; others need `spec=` or are not configured), and so do the race and,
   for its own spec, the talents. Say the save date.
3. "What do I already own that's better": `sim_compare(gear=..., slot=...,
   owned=true)`. It needs stored bags or bank; if there are none, tell the
   user to type `/snapshot` in game (at an open bank to include the bank),
   then `/reload`.
4. Lines starting `not simmed:` list items, enchants or suffixes the sim's db
   lacks; mention them, since the numbers leave them out.

## Specs

- Pass `spec=` on **every** call about a spec other than the default
  (`prot_paladin`; also `ret_paladin`, `sv_hunter`, `mm_hunter`, `aff_warlock`, `shadow_priest`, `enh_shaman`, `fury_warrior`, `fury_2h_warrior`, `arms_warrior`, `prot_warrior`, `sub_rogue`, `combat_rogue`, `mutilate_rogue`, `ele_shaman`, `balance_druid`, `feral_cat`, `arcane_mage` and `arcane_fire_mage`), results aside. Without it a tool sims the default spec,
  and its gear, rules and results do not carry over.
- `preset` gear is the spec's upstream default set: raid drops for every
  spec but `prot_paladin`, `feral_cat` and the hunters. It ignores the rules, so do
  not compare it with an optimized set as if the optimized set were worse.
- Race/class pairs new in WoW Forever (such as Undead paladins) are valid:
  never flag them or re-sim as another race unless asked. The tools print
  such a race with a note, and refuse a race the class cannot be.
- **Set toggles** (`sets`, e.g. `{"t05": "off"}`) leave a set in or out of
  what `sim_optimize` and `sim_compare`'s `top_n` consider. A toggle you do
  not pass keeps the spec's default (`sim_status` lists them); say which
  setting a result used.
- What a spec can equip comes from the sim's own class tables (paladins
  wield polearms and may wear any armor type); "plate only" is a rules choice.
- `sv_hunter` is the Survival melee weave only: a two-hander, no pet, the
  weave rotation. `mm_hunter` is the Marksmanship turret only: every shot from
  range, a raptor out, the two-hander worn for its stats. Say so when the user
  plays another way (Survival at range, dual wield, another pet); Beast
  Mastery is not configured.
- `mm_hunter`'s Intellect, Spirit and MP5 weights depend on the mana the raid
  gives (Judgement of Wisdom above all): say so when quoting them.
- `aff_warlock` is the Affliction Wrack build only; SM/Ruin, Demonology and
  Destruction are not configured. A warlock without the Wrack talent is refused:
  passing `spec="aff_warlock"` sims its gear on the preset's Wrack talents, so
  say that.
- A staff against a one-hander and off hand, for every spec that takes both:
  `sim_compare` with `slot="main_hand"` and `items=["<one-hander> + <off-hand item>"]`.
  A one-hander named alone gets the best off hand the rules allow (with `owned=true`
  the best the character has): name the off hand the row shows. A two-hander
  replaces a worn pair.
- `shadow_priest` is Shadow only (Holy, Discipline and Smite are not
  configured), and needs the Mind Flay talent as the warlock needs Wrack. Spell
  penetration is its best stat per point and haste is worth about nothing: quote
  the measured weights, not Classic's.
- `enh_shaman` is a two-hander with Windfury Weapon: shamans cannot dual wield in
  Forever, and a one-hander with a shield or held item sims far behind. Spell
  damage, spell penetration and Intellect count for it. Restoration is not
  configured. Its hit weight is the highest of all just below the cap (the preset
  gear is 11 rating short) and 0 at it: say where the gear stands.
- `fury_warrior` is dual-wield Fury, `fury_2h_warrior` Fury with a two-hander.
  A Fury warrior is matched by Dual Wield Specialization
  or Two-Handed Weapon Specialization, and one with neither is refused as the warlock
  without Wrack is: say which build a result used. For `fury_warrior`, hit stays worth
  about as much as Strength past the 8 % special cap, because white swings with two
  weapons go on missing: do not tell the user to stop at 8 %. For `fury_2h_warrior`
  hit is worth almost nothing past 8 % and the most of all below it: say where the gear
  stands.
- `arms_warrior` is Arms with a two-hander only (Mortal Strike, Slam, Overpower, Rend); an
  Arms warrior without the Mortal Strike talent is refused as the warlock without Wrack
  is. Hit behaves as for `fury_2h_warrior`: nothing past 8 %, the most of all below it.
- `prot_warrior` is the Protection Warrior with a one-hander and a shield, matched by the
  Shield Slam talent; one without it is refused as the warlock without Wrack is. The preset
  is upstream's Balanced build; its Offensive build is not configured, but a character's own
  talents are used either way. It ranks by TPS unless asked. A threat set gives up Defense
  and health: state its DTPS and CoD, and offer a `dtps` or `tmi` set for survival.
  Hit is worth nothing past 8 %.
- Never recommend Howling Hide to a tank for its proc: the sim stacks its attack power debuff
  with Demoralizing Shout, the game does not. The tank pools leave it out; if `sim_compare`
  shows it ahead, say why that gain is not real in a raid.
- `sub_rogue` is Subtlety with Death Mark and Hemorrhage only: Hemo Seal Fate
  is not configured, and a Subtlety rogue without the Death Mark
  talent is refused as the warlock without Wrack is. It casts no Slice and Dice and
  no Backstab, so it needs no dagger. Hit keeps some worth past the 8 % special cap,
  about half of Agility's per point.
- `combat_rogue` is Combat with Venom only (Sinister Strike, Shank, Slice and Dice,
  Eviscerate): the Combat builds with Adrenaline Rush are not configured, and a Combat
  rogue without the Venom talent is refused as the warlock without Wrack is. It needs no
  dagger. Hit stays worth nearly as much as Agility past the 8 % special cap: do not
  tell the user to stop at 8 %. Expertise is worth 0 at its cap and more than hit
  below it: say where the gear stands.
- `mutilate_rogue` is Assassination with Mutilate only (Mutilate, Shank, Slice and
  Dice, Eviscerate): Hemo Seal Fate is not configured, and an Assassination rogue
  without the Mutilate talent is refused as the warlock without Wrack is. Mutilate
  needs a dagger in both hands, so only daggers are in the pool. A sword, mace, axe or
  fist weapon named in `sim_compare`, or worn by a character, sims without Mutilate
  and far lower: say that is why. Hit stays worth more than attack power past the
  8 % special cap: do not tell the user to stop at 8 %. Expertise is worth 0 at its
  cap and more than hit below it: say where the gear stands.
- `ele_shaman` is Elemental on a single target with Wizard Oil, not Flametongue. Its
  T0.5 pieces are the damage caster third of The Five Thunders, not the melee or
  healing ones.
- `balance_druid` is Moonkin Balance. Feralheart is one set id for four roles: only
  the damage caster pieces are its T0.5 pieces.
- `feral_cat` is upstream's Cat build only: Hybrid, Bear and Restoration are not
  configured, and a Feral druid without Blood Frenzy is refused as the warlock without
  Wrack is. Weapon DPS counts in Cat Form and weapon speed does not. The setup opens with a Manual Crowd
  Pummeler from the swap set (8 DPS); say so when the user has none. Weights are per
  point of Strength.
- `arcane_mage` is upstream's Arcane build only (Arcane Wrath, Arcane Blast, Arcane
  Missiles, Fire Blast; Mage Armor). A one-hander loses the staff-only Scroll of Imbue
  Precision.
- `arcane_fire_mage` is upstream's Arcane Fire build only (Arcane Wrath, Pyroblast at
  three stacks of Heating Up, Fire Blast, Arcane Blast, Scorch as the filler; Mage
  Armor). An Arcane mage with the Heating Up talent is matched to it, any other with
  Arcane Wrath to `arcane_mage`: say which build a result used. Frostfire Bolt, Fire and
  Frost are not configured. A one-hander loses the scroll here too.

## Metrics

- **TPS / DPS**: threat and damage per second, higher is better.
- **DTPS** counts **melee damage taken only**. Lower is better; ties are
  broken by TMI.
- **Stamina's DTPS value is 0 by definition**: health does not reduce damage
  taken. Use TMI to value Stamina.
- **TMI** is health-normalised spike damage net of the tank healing in the
  preset (its healing model). Lower is better; ties are broken by DTPS. A set
  with a high CoD (chance of death) dies under that healing: say so.
- `dtps_min_hp:<N>` minimises DTPS with a penalty of 0.1 DTPS per HP below N:
  the middle ground between a DTPS set and a TMI set.
- **The preset boss deals no magic damage.** Use `tschool` (e.g. `shadow`) to
  model magic melee; nothing else in the preset does.

## Rules profiles

The rules decide which items the optimizer may propose. They are the user's
own files in `<data_root>/sim/rules/<name>.json`, each naming a faction and a
race. Templates ship for each faction; the user makes a profile with
`scryer sim rules new <name> --from horde|alliance --race <race>` and adds
exclusions. Never write a profile for the user unasked. Ask which profile
applies, or default to the last one used for the spec (tools default to it,
else the spec's `default_rules`) and name it in the answer. Never sim one
spec under another spec's profile: a profile can carry spec rules (plate
only). When presenting an optimize result, list the items the rules excluded
that would have ranked higher (`sim_job_result` shows them), so the user can
see what the rules cost.

## Presenting

- A compact slot table (slot, item, enchant, source) and one metrics row. No
  raw stat arrays.
- Name the race, the encounter, the rules profile and the sim sha the tools
  report in their header line. Results are `verified: simulated`.
- Hand out `.gear.siml` exports when asked (`sim_export`). Line 2 is a `//`
  comment with provenance; the site and CLI accept it.

## Gotchas

1. **GearStats includes base stats and imbues.** The pool subtracts the
   empty-gear baseline. Every main hand carries the preset's weapon oil or stone, the
   same for each, so it does not change a main-hand ranking.
2. **Enchant ids are effectIds, and one effectId can serve several slots**
   (929 is the bracer, boot and shield Stamina enchant). Name enchants by
   slot; the tools do.
3. **`factionRestriction` is often unset** in the sim's db. Enemy-faction PvP
   and rep items are filtered by name, vendor faction and quest faction.
4. **Class quest rewards are not class-restricted** in the db (Voodoo
   Feathers: Fury Visor, Razorsteel Shoulders). Profiles carry a quest-id
   blocklist.
5. **The sim does not enforce `limitCategory`**: it equips two Warden's
   Signets, or Adaptive Combat Assistant twice (not unique, but limit category
   707). The optimizer and `sim_compare` enforce it and unique items over
   every slot. Artisan's Tier (708) allows one piece after its quest and two
   at Honored: a rules profile's `limit_quantity` sets the character's count.
6. **Some vendors list a Horde and an Alliance NPC** (Soulforge: Mokvar /
   Deliana). Sources show the profile faction's vendor.
7. **Comparisons use common random numbers** and the sim's own Batch ranking.
   On DPS and TPS each row runs until its Δ to the current item is clear (3
   paired standard errors) or measured to the tie margin (the Target ±,
   default 0.1 % of the mean on DPS and TPS, 0.5 % on DTPS, 1 % on TMI); a row clearly behind stops at about 1,000
   iterations, so its Δ is only as precise as its ±. On DTPS and TMI every row
   runs with no early stop, so a DTPS difference under about 0.5 % reads as a tie:
   pass `target=0.1` when one decides the answer (every row then runs to the
   40,000-iteration cap, about 40 s for five items). The output says when the
   target was not reached. `iterations=` alone runs a fixed count.
8. **Objectives and toggles are structured arguments**, never matched by
   substring (`'t05' in 'Tmi_not05'` is True).
9. **Soulforge items have several ilvl variants** (`soulforge_gauntlets_ilvl55`
   vs `_ilvl65`). Forced-set seeds take the highest ilvl of a name.
10. **Weights are local** to the gear they were measured on: hit reads 0 when
    capped (`n` 0: the runs repeat the gear's). Always say which set the
    weights came from. `sim_weights` runs the sim's own stat weights to an EP ±
    (`target`, 90 %, default 0.1) on TPS and DPS only: its DTPS and TMI columns
    ride along and can be wide; quote their ± and pass a smaller `target` when
    a TMI weight decides the answer. A weight's ± is its standard error.
    The worn weapons have a table of their own: `DPS at <speed>` is what a point of weapon
    DPS is worth on a weapon that fast; for a slower or faster one add up its DPS,
    damage per hit and speed terms as the note under the table says. That is a first
    guess (it misses procs and can be tens of DPS off): settle "which weapon" with `sim_compare`.
11. **AoE weights use the preset APL**, which is mostly single-target.
12. **The siml printer's slugs** are what the site and CLI accept.
13. **The sim seeds iteration i with `RandomSeed + i`.** Seeds 77 and 78 share
    all but one iteration, so they are not independent samples. A second seed
    must sit more than the iteration count away; the tools use a stride of
    10,000,019.
14. **Siml item names are pinned in the checkout's `sim/siml/names.json`**
    (`<data_root>/sim/vendor/forever`) and can differ from the db name (Horn of
    Ve'han is `horn_of_veho`). A wrong name fails `sim_gear` / `sim_compare`
    with a bare error; `sim_compare` `items` take ids, so look the id up
    before writing siml.
15. **All potions share one 2 minute cooldown**: offensive (Spellblasting, Frenzy,
    Mighty Rage), defensive (Stoneshield, protection, healing) and mana. Never advise
    one of each, or add up their gains: each drink is a choice of one, and a potion
    before the pull starts the same cooldown. The sim applies this. Healthstones,
    Demonic and Dark Runes and Thistle Tea share a separate 2 minute cooldown, so one
    of them goes beside a potion.
