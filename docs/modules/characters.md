# characters module

Keeps a profile of each of the user's WoW Forever characters, read from addon
saved data, and serves the `character:<key>` gear argument the sim tools take.
The profiles are the user's own data in `data_root/characters/`; none ship.

## Sources

Two addons' SavedVariables, from every account's
`<client>/WTF/Account/<account>/SavedVariables/` folder (and each file's
`.bak`). WoW writes them on `/reload` or logout.

### ScryerSnapshot (ships with this module)

`scryer/modules/characters/addon/ScryerSnapshot/`. It saves only when the user
types `/snapshot`: it registers no events, hooks or timers.

| Command | Does |
|---|---|
| `/snapshot` | saves this character: equipped gear, bags, gold, talents, professions; at an open bank, the bank too |
| `/snapshot status` | when each part of this character was last saved |
| `/snapshot forget` | removes this character's snapshot; `/snapshot undo` puts it back until logout |

`ScryerSnapshotDB = { v = 1, chars = { [guid] = snapshot } }`. A snapshot holds
what the game gives, and the module interprets it:

| Part | Saved as | Stored as |
|---|---|---|
| identity | GUID, first name and surname, realm, class and race file names, faction, level, client build | `name` ("First Surname"), `class`, `race` (the sim's name: Scourge is Undead, Skyborne by faction), `level`, `build` |
| equipped | item string per inventory slot 1-19 | `gear`: the sim's 17 slots, each `{id, enchant, random_suffix, gems?, link}` |
| bags | keyring, backpack, bags 1-4, reagent bag: item string and stack count per slot | `bags.items` (with `count`, `bag`, `slot`); `bags.other` counts non-items (battle pets) |
| bank | character bank tabs 1-9 (`Enum.BagIndex.CharacterBankTab_*`), read only while a Banker or CharacterBanker window is open | `bank.items`, as bags |
| talents | rank per TraitDefinition ID of the active config (`C_Traits`) | `talents`: the sim's positional string from the talent trees of the sim module's checkout (`<data_root>/sim/vendor/forever/ui/sim/talents/trees`, whose `definitionId` is the TraitDefinition ID; without a checkout the string stays empty and the sync says so); `talent_ranks`; `spec` by points per tree (the exporter's rules) |
| professions | skill line, name, level, max | `professions`: primary professions by the sim's English name, others by the game's name |
| money | copper | `money` |

A `/snapshot` away from the bank leaves the stored bank as it was, with its
older time. Item strings are taken from the link between `|H` and `|h`.

### WowSimsExporter

[wowsims/exporter](https://github.com/wowsims/exporter) (v3.2.21;
source-read) saves each export of a max-level character to `WSEDB`
(`profiles[<profile>].savedCharacters`, `data` = the export as a JSON string):
gear as the sim's 17 slots, the talent string from its own table of the sim's
trees, spec, race, professions. Auto-save runs after gear, talent or enchant
events. Its gaps, from its source:

- Only characters at `GetMaxPlayerLevel()`, at most 20.
- Bags only in its window ("Export bags", bags 0 to `NUM_BAG_SLOTS`, filtered
  to equippable green-or-better items near the player's level), never saved;
  no bank.
- Its entry key is `UnitName("player") .. "-" .. GetRealmName()`. On Forever
  that is the first name and an empty realm (measured: `"<first name>-"`), so characters
  sharing a first name replace each other in its file.

## Store

`<data_root>/characters/`:

| File | Holds |
|---|---|
| `<key>.json` | the profile; `<key>` is the GUID, lowercased with `_` (`Player-1-0001` is `player_1_0001`) |
| `<key>.history.jsonl` | one line per save whose gear (id, enchant, suffix), talents, primary professions, level, spec or race differ from the stored ones |
| `_sync.json` | size and mtime of each saved-data file at the last sync |

A profile is made of sections, each with its own `saved_at` and `origin`
(`snapshot:<account>/ScryerSnapshot.lua`, `saved:<account>/WowSimsExporter.lua`
or `import`):

| Section | Fields |
|---|---|
| identity | `guid`, `name`, `realm`, `class`, `race`, `level`, `flavor`, `build` |
| gear | `gear` |
| talents | `talents`, `spec`, `talent_ranks`, `glyphs` |
| professions | `professions` |
| bags | `bags` |
| bank | `bank` |
| money | `money` |

A save replaces a section, all of its fields, when it is at least as new as
the stored one, so the newest source wins part by part. Top-level `saved_at`
is the newest section's.

GUID changes: a GUID the store has not seen takes over the profile with the
same full name and class whose level is not above the new one; the old GUID
goes to `previous_guids`, and later saves under it map to the same profile.
That Forever GUIDs can change is from EllesmereUI's source (source-read, NOT
MEASURED); a new character at level 1 never takes over a higher-level
namesake.

Profiles from before GUID keys (schema 1, keyed by name and realm) are
re-keyed by GUID on the first store access, history included.

Every character tool, the CLI and a sim `character:` lookup sync first:
they read each saved-data file that changed since the last sync.

## Tools and CLI

| MCP tool (Scryer) | CLI | Writes |
|---|---|---|
| `character_list` | `scryer characters list` | the store (sync) |
| `character_get` | `scryer characters show <name> [--full]` | the store (sync) |
| `character_import` | `scryer characters import <file\|-> [--character <name>]` | yes |
| | `scryer characters history <name>` | no |
| | `scryer characters sync [--force]` | the store |
| | `scryer characters addon [status\|install\|remove] [--force]` | the client's AddOns folder |

`character_list` reports whether the addon is installed (`snapshot_addon`) and,
when it is not, gives the install step as `next_step`. `character_get` names
items, enchants and random suffixes from the newest extracted wow.db (ids
only when there is none), shows bags, bank, gold and each section's save time
and source, lists recent changes, and gives `sim_gear_arg`. `character_import`
takes a WowSimsExporter character export (any level) or bag export.

### The addon install

`addon install` copies the shipped folder to
`<client>/Interface/AddOns/ScryerSnapshot` and writes Scryer's configured
interface (scryer.toml `interface`, else derived from the client version)
into the copy's `## Interface`; the shipped files are never written. The copy
holds `.scryer-install.json`: the module, version, interface and the SHA-256
of every file it installed.

| What is at that path | `status` says | `install` | `remove` |
|---|---|---|---|
| nothing | not installed | copies | refuses |
| Scryer's copy, matching the shipped files and interface | installed | does nothing | deletes the files it lists |
| Scryer's copy, older version or another interface | out of date, with both versions or interfaces | updates it; deletes files the shipped set dropped | deletes the files it lists |
| Scryer's copy with a listed file changed or missing | names the files | refuses without `--force`, which puts the shipped files back | refuses without `--force` |
| a directory junction (how earlier versions installed) | installed as a link | replaces the link with a copy | removes the link |
| a folder without the marker | a folder Scryer did not install | refuses, even with `--force` | refuses, even with `--force` |

Removing a junction never touches the folder it points at. `remove` keeps
files the marker does not list, and the folder with them. `addon status`
exits 1 for anything but an up-to-date copy. Restart the game after an
install or update: WoW reads an addon's files at startup.

On this client a random suffix is an `ItemBonusList` ID in the item string:
field 13 counts the bonuses and they follow it, as in
`item:12952::::::::60:1486::1:1:12986`. The old suffix field (7) was 0 on every
such item (measured). An `ItemBonus` row of type 5 names the suffix, and
`character_get` shows it as `random_suffix` and `suffix_name`; other bonuses in
the list are not suffixes. The stored `link` is read each time, so older profiles
need no new save.

## In the sim tools

`gear="character:<key>"` (or a name) works in `sim_gear`, `sim_weights`,
`sim_compare`, `sim_upgrades`, `scryer sim close-calls`, `sim_export` and as `sim_optimize`'s
`seed_from`:

- Gear: the equipped items with their enchants and suffixes. An item or
  enchant the sim's db does not hold is left out and listed. A random suffix
  comes from the item string's bonus list, or from `random_suffix` (or its
  negation) in an exporter save. It is kept when the item's sim suffix options
  list it, else left out and listed.
- Spec: the sim spec file (`config/specs/<spec>.toml`) whose `character` matches the profile's
  class and spec. With no match, pass `spec=`; a spec of another class is an
  error.
- Race: the profile's (`Race` + the race name) unless `race=` is given.
- Talents: the profile's talent string when the spec is the character's own;
  for another spec of the class, the preset's.
- Buffs, consumables, rotation and encounter stay the preset's.
- `sim_compare(owned=true)` tries the stored bag and bank items that fit
  the slot for the spec (the sim's class tables and the spec's hands), whatever the rules profile
  says, and lists stored items the sim's db does not hold.

## Setup

1. `scryer characters addon install`, then restart the game. After a Scryer
   update or a client patch, `scryer characters addon status` says whether the
   copy is out of date; `install` again updates it.
2. On each character: `/snapshot`, and once at an open bank; then `/reload` or
   log out so WoW writes the file.
3. `scryer characters list`.

WowSimsExporter needs no setup here: when it is installed, its saves are read
too.

## Known limits

- A profile is the last save of each part, not a live read.
- The bank is as old as the last `/snapshot` made at an open bank.
- The talent string comes from the sim checkout's trees. Points on talents
  those trees do not hold are reported in the sync notes and left out.
- Measured in game (client 1.60.1.71139, 2026-12-02, one level 60 paladin):
  `/snapshot` away from the bank saved no bank and said so; at the bank it
  read tabs 6-11 (48, 16, 16, 14, 14 and 16 slots). Bags: keyring 32 slots,
  reagent bag 14. The talent string from the sim's trees equalled the
  exporter's, and the 17 gear slots matched it item, enchant and suffix.
  `GetNormalizedRealmName()` gave an empty realm. Talent configs on other
  classes and the GUID takeover are NOT MEASURED.
- No currencies, reputations or quest completions are saved.

## Tests

```
python -m unittest tests.test_characters   # store, parsers, addon install, tools
python -m unittest tests.test_sim          # CharacterTest: character gear in the sim
```

`addon_lint` on `scryer/modules/characters/addon/ScryerSnapshot` runs
luacheck and scan_addon on the addon.
