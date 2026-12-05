# Secret values and restricted APIs (Midnight)

The single biggest behavioural change in this API generation. Everything below is
taken from the shipped documentation tables - verify specifics with
`api_lookup <name>`.

## Contents
- [The model](#the-model)
- [Operations on a secret in addon code](#operations-on-a-secret-in-addon-code)
- [Which data can be secret](#which-data-can-be-secret)
- [Function-level flags](#function-level-flags-secretarguments)
- [Field-level flags](#field-level-flags)
- [Probing before you read: C_Secrets](#probing-before-you-read-c_secrets)
- [Global helpers](#global-helpers)
- [Wrapping, unwrapping and secret tables](#wrapping-unwrapping-and-secret-tables)
- [Secret predicates](#secret-predicates)
- [Player and pet exemptions](#player-and-pet-exemptions)
- [AuraData fields that are never secret](#auradata-fields-that-are-never-secret)
- [Preconditions](#preconditions)
- [Widget secret aspects](#widget-secret-aspects)
- [Setters that take secrets from addon code](#setters-that-take-secrets-from-addon-code)
- [Secret anchoring and constant accessors](#secret-anchoring-and-constant-accessors)
- [Displaying secret data: durations, curves, booleans](#displaying-secret-data-durations-curves-booleans)
- [ForbiddenAspect](#forbiddenaspect)
- [Practical rules](#practical-rules)
- [Testing](#testing)

## The model

Instead of only tainting execution paths, the client can now hand addons **secret
values**: opaque Lua values that carry their secrecy with them. Arithmetic,
comparison and most other operations on a secret value fail (or themselves
produce secrets) when performed on a tainted code path. Whether a given piece of
data is secret depends on context - combat state, unit disposition, addon
restriction state.

`Enum.SecrecyLevel` describes how a data source behaves:

| Value | Meaning |
|---|---|
| `NeverSecret` (0) | Never yields secret values when queried |
| `AlwaysSecret` (1) | Always yields secret values |
| `ContextuallySecret` (2) | May yield secrets depending on addon restriction state, unit disposition, etc. |

## Operations on a secret in addon code

Addon code always runs tainted. Blizzard's docs flag which APIs produce and
accept secrets but do not list the Lua operations; this table is from
warcraft.wiki.gg's Secret_Values page (unofficial, written for retail 12.x).
A disallowed operation raises a Lua error immediately, which breaks code-style
rule 4 (zero taint risk).

| Allowed on a secret | Raises an error |
|---|---|
| Store it in a local, upvalue or table value | Arithmetic (`+ - * / % ^`, unary `-`) |
| Pass it to a Lua function | Any comparison (`== ~= < <= > >=`) |
| Pass it to an API whose `SecretArguments` is `AllowedWhenTainted` | Boolean test of a *boolean* secret (`if s then`, `not s`, `s and x`) |
| Concatenate it (`..`), `string.format`, `string.join`, `string.concat` | Length `#s` |
| `type(s)` (returns the real type) | Using it as a table key (`t[s]`) |
| Boolean test of a *non-boolean* secret (nil is false, anything else true) | Indexing or assigning through it (`s.x`, `s[1] = v`) |
| | Calling it (`s()`) |
| | Passing it to an `AllowedWhenUntainted` or `NotAllowed` API |

Secret tables: a table can be flagged so that reading it yields secrets
(`issecrettable`), or as inaccessible to tainted code, where indexing,
assigning, `#` and iteration (`pairs`, `ipairs`, `next`) all error. Check
`canaccesstable(t)` before touching a table that came from a secret source.

Results of allowed operations are secret too: `"HP: " .. s` is a secret string.
Pass it on to a setter that accepts secrets; do not test or compare it.

## Function-level flags (`SecretArguments`)

Shown by `api_lookup` as `secret arguments:`. Distribution in this build:

| Flag | Count | Meaning for you |
|---|--:|---|
| `AllowedWhenUntainted` | 3671 | Secret values may be passed only from untainted code |
| `AllowedWhenTainted` | 176 | Secret values may be passed even from tainted code |
| `NotAllowed` | 93 | Secret values may never be passed - scrub first |

`SecretReturns` (19 functions) marks APIs that can hand you a secret value back.
`MayReturnNothing` (667 functions) is separate - those need a nil check.

Notable `NotAllowed` namespaces: `C_CVar.*`, `C_ChatInfo.SendAddonMessage`.
Get the current list with `secret_check flag=SecretArguments value=NotAllowed`.

## Which data can be secret

Blizzard's secret predicates in this build, grouped by what they guard
(`secret_check <Name>` shows the exact predicates for an API,
event or widget method, which `api_lookup` does not print):

| Data | Predicates |
|---|---|
| Auras | `SecretWhenAurasRestricted`, `SecretWhenUnitAuraRestricted` |
| Cooldowns | `SecretWhenCooldownsRestricted` |
| Health | `SecretReturns` on `UnitHealth`; `SecretWhenUnitHealthMaxRestricted` |
| Power | `SecretWhenUnitPowerRestricted`, `SecretWhenUnitPowerMaxRestricted` |
| Unit stats | `SecretWhenUnitStatsRestricted` |
| Identity, names, GUIDs | `SecretWhenUnitIdentityRestricted`, `SecretWhenUnitNameIdentityRestricted` |
| Unit comparison (`UnitIsUnit`) | `SecretWhenUnitComparisonRestricted` |
| Threat | `SecretWhenUnitThreatStateRestricted`, `SecretWhenUnitThreatValuesRestricted` |
| Casts and empowers | `SecretWhenUnitSpellCastRestricted` |
| Loss of control | `SecretWhenLossOfControlRestricted`, `SecretWhenLossOfControlInfoRestricted` (always secret since 1.60.1.70959, including for `player`) |
| Possession / charm | `SecretWhenUnitPossessionRestricted` |
| Totems | `SecretWhenTotemSlotSecret` |
| Situational | `SecretWhenInCombat`, `SecretInChatMessagingLockdown`, `SecretInActivePvPMatch`, `SecretWhenEncounterEvent`, `SecretOnRestrictedMaps` (defined, no API uses it in 1.60.1.70959) |
| Derived values | `SecretWhenCurveSecret`, `SecretWhenNumericFormatterSecret`, `SecretWhenAnchoringSecret`, `SecretWhenLuaTableHasSecretKeys` |
| Event payloads | `SecretPayloads`, the unit predicates above on 85 events (`UNIT_SPELLCAST_*`, ...), and single payload fields flagged `SecretValue` / `ConditionalSecret` (`UNIT_COMBAT` amount, `UNIT_AURA_BLOCKED` auraInstanceID, `UNIT_SPELLCAST_SENT` target) |

Events count: a handler's payload arguments can be secret even when the code
never calls a secret-returning API. `secret_check UNIT_SPELLCAST_START`
lists the event's predicates and per-field flags (`payload:castBarID:
NeverSecret`). `scan_addon` reports registered events with secret payloads.

## Field-level flags

Individual arguments, returns and structure fields carry their own flags, which
`api_lookup` prints in `[brackets]`:

- `NeverSecret` (949 fields) - safe to read and operate on unconditionally
- `SecretValue` (12) - always secret
- `ConditionalSecret` (19) - secret depending on context
- `NeverSecretContents` / `ConditionalSecretContents` - applies to a table's
  contents rather than the table reference

This matters a lot for structures: `AuraData`, unit info and cooldown structs
mix never-secret and conditionally-secret fields in the same table. Check per
field, not per struct.

## Probing before you read: `C_Secrets`

27 predicate functions that let you ask, *before* you branch, whether data will
come back secret. Use them to pick a code path rather than discovering a secret
mid-calculation.

```
C_Secrets.HasSecretRestrictions()                  -- any restrictions active at all
C_Secrets.ShouldAurasBeSecret()
C_Secrets.ShouldCooldownsBeSecret()
C_Secrets.ShouldUnitStatsBeSecret()
C_Secrets.ShouldUnitAuraInstanceBeSecret(unit, auraInstanceID)
C_Secrets.ShouldSpellCooldownBeSecret(spellIdentifier)
C_Secrets.ShouldUnitPowerBeSecret(unit, powerType?)
C_Secrets.ShouldUnitIdentityBeSecret(unit)
C_Secrets.ShouldUnitComparisonBeSecret(unit1, unit2)
C_Secrets.CanCompareUnitTokens(unit1, unit2)
C_Secrets.GetSpellCooldownSecrecy(spellIdentifier) -> SecrecyLevel
```

Full list: `api_search mode=ns C_Secrets`

## Global helpers

In `FrameScript` (global scope, no namespace):

| Function | Does |
|---|---|
| `issecretvalue(v)` | true if `v` is secret |
| `issecrettable(t)` | true if the table is secret **or** flagged so reads produce secrets |
| `hasanysecretvalues(...)` | true if any supplied value is secret |
| `scrubsecretvalues(...)` | returns the values with secrets replaced by `nil` |
| `secretwrap(...)` | converts values *into* secrets, blocking most tainted operations |
| `canaccesssecrets()` | true if the immediate caller may operate on secrets |
| `dropsecretaccess()` | voluntarily drops the caller's secret access |

`scrubsecretvalues` is the standard way to make data safe to pass into a
`NotAllowed` API such as `C_CVar.SetCVar` or `SendAddonMessage`.

## Wrapping, unwrapping and secret tables

All of these are documented globals in `FrameScript`; `get` them for the exact
signature.

- `secretwrap(...)` turns every value it is given into a secret. Use it to
  test your own code paths: feed the result into the code you want to check
  and it fails the same way a real secret would.
- `secretunwrap(...)` is the reverse: it turns secrets back into ordinary
  values. Its secret arguments are `AllowedWhenUntainted`, so addon code
  (tainted) cannot use it to launder a secret it received.
- `issecrettable(t)` is true when the table itself is secret, and also when
  the table is flagged so that reading its fields yields secrets. A false
  result from `issecretvalue(t)` does not make the fields safe; ask
  `issecrettable` as well.
- `canaccesstable(t)` is true only if the caller may index the table: it is
  false when the table value is inaccessible or when taint blocks access to
  its contents.
- `canaccessvalue(v)` / `canaccessallvalues(...)` ask whether the caller may
  operate on the value(s). They are the direct guard before arithmetic or
  comparison.
- `scrub(...)` replaces any value that is secret, or is not a string, number
  or boolean, with `nil`. `scrubsecretvalues(...)` only removes secrets.
- `mapvalues(func, ...)` calls `func` on each value and returns the results.

## Secret predicates

Blizzard's documentation tags each function and event with named
*predicates* (`SecretWhenUnitIdentityRestricted = true`,
`RequiresUnitAuraAccess = true`, ...) and defines them in
`SecretPredicatesDocumentation.lua`. `api_lookup` does not print them, but
the index build stores them in two side tables of `api.db`:
`secret_flags` (full, system, kind, part, flag, value: every predicate, secret
and aspect flag per function, event and field) and `secret_predicates` (name,
type, failure mode, Blizzard's wording). The tables marked "generated" below
are rebuilt from them on every shipped index rebuild (`scryer api build-index
--ship`); `secret_check` reads the same tables.

Predicates come in two types:

- **Secret** predicates say *when* the guarded values become secret.
- **Precondition** predicates say what must hold *before* the call; see
  [Preconditions](#preconditions).

## Player and pet exemptions

Several unit predicates are worded so that they never apply to units the
player controls. For those APIs a literal `"player"` (and `"pet"` where noted)
returns ordinary values even while restrictions are active. This is Blizzard's
wording, read literally; a spell or power type flagged as always secret still
wins over the exemption.

<!-- BEGIN generated: exemptions -->
| Predicate | Blizzard's wording | Exempt (read from the wording) | APIs and events |
|---|---|---|---|
| `SecretWhenUnitIdentityRestricted` | Guarded APIs and events produce secret values when the unit isn't player-controlled or in the party/raid. For compound tokens (eg. 'boss1target'), results are secret if any unit in the chain fails this. | `player`, `pet`, party/raid members | `C_ScenarioInfo.GetUnitCriteriaProgressValues`, `C_SpecializationInfo.GetInspectSpecialization`, `C_Spell.IsActiveSpell`, `UnitClass`, `UnitClassBase`, `UnitCreatureFamily`, `UnitCreatureID`, `UnitCreatureType`, `UnitFullName`, `UnitGUID`, `UnitGetAvailableRoles`, `UnitGroupRolesAssigned`, `UnitGroupRolesAssignedEnum`, `UnitHasEffectivelyTankAura`, `UnitHonorLevel`, `UnitInRaid`, `UnitIsGroupAssistant`, `UnitIsGroupLeader`, `UnitIsOwnerOrControllerOfUnit`, `UnitIsPVP`, `UnitIsRaidOfficer`, `UnitLeadsAnyGroup`, `UnitNameFromGUID`, `UnitNameUnmodified`, `UnitOwnerGUID`, `UnitPVPName`, `UnitPhaseReason`, `UnitRace`, `UnitResistance`, `UnitSex`, `UnitSexBase`, `UnitTokenFromGUID`, event `PARTY_KILL`, event `PLAYER_SOFT_INTERACT_CHANGED`, event `UNIT_DIED` |
| `SecretWhenUnitNameIdentityRestricted` | Guarded APIs and events produce secret values under regular unit identity secrecy rules, except in PvP when the queried unit is a player. | `player`, `pet` (identity rules) | `UnitName` |
| `SecretWhenUnitHealthMaxRestricted` | Guarded APIs and events produce secret values when the unit isn't player-controlled. | `player`, `pet`, other player-controlled units | `UnitHealthMax` |
| `SecretWhenUnitPowerMaxRestricted` | Guarded APIs and events produce secret values when the unit isn't player-controlled. Individual power types may be flagged as never or always secret, which takes priority. | `player`, `pet`, other player-controlled units | `UnitPowerMax` |
| `SecretWhenUnitSpellCastRestricted` | Guarded APIs and events produce secret values if the unit being queried for cast information is not the player or their pet. Individual spells may be flagged as never or always secret, which takes priority. | `player`, `pet` | `GetUnitEmpowerHoldAtMaxTime`, `GetUnitEmpowerMinHoldTime`, `GetUnitEmpowerStageDuration`, `UnitCastingInfo`, `UnitChannelInfo`, event `UNIT_SPELLCAST_CHANNEL_START`, event `UNIT_SPELLCAST_CHANNEL_STOP`, event `UNIT_SPELLCAST_CHANNEL_UPDATE`, event `UNIT_SPELLCAST_DELAYED`, event `UNIT_SPELLCAST_EMPOWER_START`, event `UNIT_SPELLCAST_EMPOWER_STOP`, event `UNIT_SPELLCAST_EMPOWER_UPDATE`, event `UNIT_SPELLCAST_FAILED`, event `UNIT_SPELLCAST_FAILED_QUIET`, event `UNIT_SPELLCAST_INTERRUPTED`, event `UNIT_SPELLCAST_RETICLE_CLEAR`, event `UNIT_SPELLCAST_RETICLE_TARGET`, event `UNIT_SPELLCAST_SENT`, event `UNIT_SPELLCAST_START`, event `UNIT_SPELLCAST_STOP`, event `UNIT_SPELLCAST_SUCCEEDED` |
| `SecretWhenUnitPossessionRestricted` | Guarded APIs and events produce secret values based on aura secrecy, except for unit tokens under the player's direct control. | `player`, `pet` | `UnitIsCharmed`, `UnitIsPossessed` |
<!-- END generated: exemptions -->

Not exempt: loss of control. Up to 1.60.1.70009 the loss-of-control
predicate exempted the active player; from 1.60.1.70959
`SecretWhenLossOfControlRestricted` and `SecretWhenLossOfControlInfoRestricted`
make `C_LossOfControl.GetActiveLossOfControlData*` and the arena crowd-control
data secret for every unit, `player` included, outside spectator mode.

Not exempt: current health and power. `UnitPower` and friends use
`SecretWhenUnitPowerRestricted` (secret for any power type not flagged never
secret), and stat APIs use `SecretWhenUnitStatsRestricted`; neither names a
unit exemption. The two threat predicates exempt *pairs* of units (one of
them the player, pet or an ally), not a single token.

## AuraData fields that are never secret

`AuraData` is not defined in Blizzard's docs (see `api_lookup AuraData kind=type`).
warcraft.wiki.gg's Structure AuraData page marks these fields `NeverSecret`,
so they are safe to read and compare even when the rest of the struct is
secret:

`auraInstanceID`, `isFromPlayerOrPlayerPet`, `isHarmful`, `isHelpful`,
`isNameplateOnly`, `isRaid`

Every other field (name, spellId, duration, expirationTime, applications,
icon, sourceUnit, ...) may be secret. The source is the wiki, not Blizzard;
treat it as unofficial.

## Preconditions

Some APIs check a precondition before doing anything. When it fails they do
not return secrets: they return nothing, or raise an error. Blizzard's
`FailureMode` values:

- `ReturnNothing` - the call returns no values; nil-check the result
- `ReturnWithError` - returns nothing and reports an error
- `Error` - raises a Lua error, which breaks code-style rule 4 (zero taint risk)

<!-- BEGIN generated: preconditions -->
| Precondition | Failure | Blizzard's wording | APIs |
|---|---|---|---|
| `RequiresComparableUnitTokens` | ReturnNothing | Guarded APIs only accept unit token pairs that can be compared with one another. For example, comparisons where either unit is 'player' or 'target' are permitted, but comparisons between 'nameplate3' and 'boss1' are not. | `UnitIsUnit` |
| `RequiresUnitAuraAccess` | Error | Guarded APIs and events require that callers have access to unit aura data. | `C_TooltipInfo.GetUnitAura`, `C_TooltipInfo.GetUnitAuraByAuraInstanceID`, `C_TooltipInfo.GetUnitBuff`, `C_TooltipInfo.GetUnitBuffByAuraInstanceID`, `C_TooltipInfo.GetUnitDebuff`, `C_TooltipInfo.GetUnitDebuffByAuraInstanceID`, `C_UnitAuras.CancelAuraByInstanceID`, `C_UnitAuras.DoesAuraHaveExpirationTime`, `C_UnitAuras.GetAuraApplicationDisplayCount`, `C_UnitAuras.GetAuraBaseDuration`, `C_UnitAuras.GetAuraCasterGUID`, `C_UnitAuras.GetAuraDataByAuraInstanceID`, `C_UnitAuras.GetAuraDataByIndex`, `C_UnitAuras.GetAuraDataBySlot`, `C_UnitAuras.GetAuraDispelTypeColor`, `C_UnitAuras.GetAuraDuration`, `C_UnitAuras.GetAuraSlots`, `C_UnitAuras.GetBuffDataByIndex`, `C_UnitAuras.GetDebuffDataByIndex`, `C_UnitAuras.GetRefreshCarryOverDuration`, `C_UnitAuras.GetRefreshExtendedDuration`, `C_UnitAuras.GetUnitAuraInstanceIDs`, `C_UnitAuras.GetUnitAuras`, `C_UnitAuras.IsAuraFilteredOutByInstanceID` |
| `RequiresValidUnitAuraInstance` | ReturnNothing | - | `C_UnitAuras.DoesAuraHaveExpirationTime`, `C_UnitAuras.GetAuraApplicationDisplayCount`, `C_UnitAuras.GetAuraBaseDuration`, `C_UnitAuras.GetAuraCasterGUID`, `C_UnitAuras.GetAuraDispelTypeColor`, `C_UnitAuras.GetAuraDuration`, `C_UnitAuras.GetRefreshCarryOverDuration`, `C_UnitAuras.GetRefreshExtendedDuration` |
| `RequiresNonSecretAura` | (not given) | Guarded APIs require that that the requested aura be non-secret at the time of the API call. This does not raise a blocked action error - instead, protected APIs will return no values. | `C_UnitAuras.GetAuraDataBySpellName`, `C_UnitAuras.GetPlayerAuraBySpellID`, `C_UnitAuras.GetUnitAuraBySpellID` |
| `RequiresDeclassifiedUnitIdentity` | ReturnWithError | Guarded APIs and events require that callers have access to the identity of a supplied unit token. | `C_CombatText.SetActiveUnit`, `SetModelByUnit` (FrameAPIModelSceneFrameActorBase), `SetUnit` (FrameAPICharacterModelBase) |
| `RequiresUnitIdentityAccess` | ReturnWithError | Guarded APIs and events require that callers have access to unit identity values. This does not raise a blocked action error - instead, protected APIs will return no values. | `UnitCreatureID` |

The build defines 38 preconditions in all; the rest guard non-unit systems (clubs, commentator, CVars, action slots, ...). List the APIs behind any of them with secret_check flag=<Precondition>, for example flag=RequiresClubsInitialized.
<!-- END generated: preconditions -->

**Guards that satisfy a precondition.** Blizzard's docs link exactly one:
`C_Secrets.CanCompareUnitTokens(unit1, unit2)` returns true when
`RequiresComparableUnitTokens` will pass, so check it before `UnitIsUnit`.
For aura access there is no documented guard. The practical approach is to
check `C_Secrets.ShouldAurasBeSecret()` or
`C_Secrets.ShouldUnitAuraInstanceBeSecret(unit, auraInstanceID)` first and
treat any aura call that can `Error` as needing that gate, but this pairing is
inferred, not documented.

## Widget secret aspects

Widget setters accept secret values. When a setter receives one, the widget
gains a secret *aspect* (`Enum.SecretAspect`, `api_lookup SecretAspect kind=type`),
and from then on the matching getters may return secrets. Blizzard tags
setters with `SecretArgumentsAddAspect` and getters with
`SecretReturnsForAspect`; both are in the `secret_flags` table, with the
aspect names as values.

| Aspect | Setters that can add it | Getters that may then return secrets |
|---|---|---|
| Text | `SetText`, `SetFormattedText`, `SetNumber`, `SetTextToFit`, `Insert` | `GetText`, `GetDisplayText`, `GetNumber`, `GetTextData`, ... |
| BarValue | `SetValue`, `SetMinMaxValues` | `GetValue`, `GetMinMaxValues`, `GetInterpolatedValue`, `IsInterpolating` |
| Cooldown | `SetCooldown`, `SetCooldownDuration`, `SetCooldownFromExpirationTime`, `SetCooldownUNIX` | `GetCooldownTimes`, `GetCooldownDuration`, `GetCooldownDisplayDuration` |
| Alpha / VertexColor | `SetAlpha`, `SetVertexColor`, `SetTextColor`, `SetStatusBarColor`, ... | `GetAlpha`, `GetEffectiveAlpha`, `GetVertexColor`, `GetTextColor`, `GetStatusBarColor` |
| Shown | `SetShown` | `IsShown`, `IsVisible` |
| Desaturation | `SetDesaturated`, `SetDesaturation`, `SetStatusBarDesaturated`, ... | `IsDesaturated`, `GetDesaturation`, ... |
| Scale | `SetScale` | `GetScale`, `GetEffectiveScale` |

Other aspects follow the same pattern: ButtonState, CooldownStyle, Cursor,
FrameLevel, ID, MinimumWidth, Padding, RadialProgress, Rotation,
ScrollOffset, SecureText, TexCoords, Toplevel. Some aspects have getters only
(Attributes, Hierarchy, ObjectName, ObjectType, ObjectSecrets,
ObjectSecurity, ScrollRange); no setter call adds them. Query a widget with
`HasSecretAspect` / `HasAnySecretAspect` / `HasSecretValues`.

Practical consequence: if your code passes a possibly-secret value to a
widget, do not read it back from that widget and do math on it. Keep your own
copy, or guard the getter's result with `issecretvalue`. `scan_addon`
reports getters in files that pass non-literal values to the matching setter.

## Setters that take secrets from addon code

In this Forever build most widget setters in the aspect table above are
`AllowedWhenUntainted`: Blizzard code may pass them secrets, addon code may
not. Passing a secret to one from an addon errors. These are
`AllowedWhenUntainted` here even though the retail wiki lists some as
secret-accepting: `SetShown`, `SetScale`, `Button:SetText`,
`EditBox:SetText`, `SetFrameLevel`, `SetFrameStrata`, `Cooldown:SetCooldown` and its variants,
`Cooldown:SetCooldownFromDurationObject`, `StatusBar:SetTimerDuration`.

Widget methods that accept secrets from addon code (`AllowedWhenTainted`):

| Widget | Methods |
|---|---|
| FontString | `SetText`, `SetFormattedText`, `SetTextToFit`, `SetTextColor` |
| GameTooltip | `SetText` |
| StatusBar | `SetValue`, `SetMinMaxValues`, `SetStatusBarColor`, `SetStatusBarDesaturated`, `SetStatusBarDesaturation` |
| Region / Frame | `SetAlpha`, `SetAlphaFromBoolean`, `SetVertexColor`, `SetVertexColorFromBoolean`, `Frame:SetID` |
| Texture | `SetTexture`, `SetAtlas`, `SetColorTexture`, `SetSVG`, `SetTexCoord`, `SetSpriteSheetCell`, `SetRotation`, `SetDesaturated`, `SetDesaturation`, `SetRadialProgressBarPercent` |
| Cooldown | `SetDrawBling`, `SetDrawEdge`, `SetDrawSwipe`, `SetEdgeColor`, `SetSwipeColor` |
| VertexColor animation | `SetStartColor`, `SetEndColor` |

Non-widget APIs that accept secrets from addon code include
`AbbreviateNumbers`, `AbbreviateLargeNumbers`, `BreakUpLargeNumbers`,
`C_StringUtil.*` formatting helpers, `C_ColorUtil.WrapTextInColor*`,
`C_CurveUtil.EvaluateColorFromBoolean`, `C_Intl.*` and most `C_Spell.*`
getters. List them for a new build with
`secret_check flag=SecretArguments value=AllowedWhenTainted`.

The tables in this section are hand-copied from build 1.60.1.70959 (checked
against its index); check them after a rebuild.

## Secret anchoring and constant accessors

A widget can hold secret values without a named aspect. Blizzard flags 23
geometry getters `SecretWhenAnchoringSecret`: `GetWidth`, `GetHeight`,
`GetSize`, `GetRect`, `GetScaledRect`, `GetLeft`, `GetRight`, `GetTop`,
`GetBottom`, `GetCenter`, `GetPoint`, `GetPointByName`, and FontString
`GetStringWidth`, `GetStringHeight`, `GetNumLines`, `GetWrappedWidth`,
`GetUnboundedStringWidth`, and others. Once a region's anchoring is secret
these return secrets. Per the wiki (unofficial), the state propagates to
regions anchored to it, a setter that accepts a secret but adds no aspect
marks the whole object, and clearing the anchor points can reset it.

Check before using geometry: `region:IsAnchoringSecret()` and
`object:HasSecretValues()` (both documented). `ConstSecretAccessor` (46
methods, such as `GetWidth` and `Curve:Evaluate`) marks getters that add no
aspect but return a secret when any argument is secret. Per the wiki,
`SetToDefaults()` is the only way to clear an object's secret aspects.

Practical rule: do layout from your own constants, not from geometry read
back off a frame that displays secret data.

## Displaying secret data: durations, curves, booleans

The intended pattern is to hand secret data straight to the client, which
renders it without the addon ever reading it. Everything below is in this
build's index. Verify the behaviour in game with the restriction console
variables (see [Testing](#testing)).

**Timers and cooldowns: duration objects.** These return a
`LuaDurationObject` instead of numbers:
`C_UnitAuras.GetAuraDuration(unit, auraInstanceID)`,
`C_Spell.GetSpellCooldownDuration(spell, ignoreGCD)`,
`C_Spell.GetSpellChargeDuration`, `C_ActionBar.GetActionCooldownDuration`,
`UnitCastingDuration(unit)`, `UnitChannelDuration(unit)`,
`GetTotemDuration(slot)`, `C_LossOfControl.GetActiveLossOfControlDuration`.
Hand the object to `StatusBar:SetTimerDuration(duration, interpolation,
direction)`, `Cooldown:SetCooldownFromDurationObject(duration, clearIfZero)`,
or a text binding:

```lua
local binding = C_DurationUtil.CreateDurationTextBinding()
binding:SetFontString(fontString)
binding:SetDuration(duration)   -- from GetAuraDuration etc.
```

Those two setters are `AllowedWhenUntainted` for *secret arguments*; a
duration object is an object, not a secret value (it reports secrecy through
`duration:HasSecretValues()`). That reading is inferred from the flags, not
documented: confirm it in game with restrictions forced on.

**Numbers to bar values or colors: curves, evaluated by the API.** Build a
curve once with `C_CurveUtil.CreateCurve()` / `CreateColorCurve()` and
`curve:AddPoint(x, y)`, then pass it to an API that evaluates it internally:
`UnitHealthPercent(unit, usePredicted, curve)`,
`UnitPowerPercent(unit, powerType, unmodified, curve)`,
`C_UnitAuras.GetAuraDispelTypeColor(unit, auraInstanceID, colorCurve)`,
`duration:EvaluateRemainingPercent(curve, modifier)` (and the other
`duration:Evaluate*` methods), heal-prediction `EvaluateCurrentHealthPercent`.
The result (`LuaCurveEvaluatedResult`, a number or color) may be secret: pass
it to `StatusBar:SetValue`, `SetStatusBarColor` or `SetVertexColor`.
Do **not** call `curve:Evaluate(x)` yourself with a secret `x`: `Evaluate` is
`AllowedWhenUntainted`, so it errors from addon code.

**Secret booleans.** You cannot branch on them. Use
`region:SetAlphaFromBoolean(b, alphaIfTrue, alphaIfFalse)`,
`region:SetVertexColorFromBoolean(b, colorIfTrue, colorIfFalse)`, or
`C_CurveUtil.EvaluateColorFromBoolean(b, colorIfTrue, colorIfFalse)` and pass
the color on. Note `SetShown(b)` is `AllowedWhenUntainted` here: use alpha.

**Text.** `FontString:SetText(s)` and `SetFormattedText(fmt, ...)` accept
secrets; concatenation and `string.format` produce secret strings that can be
passed straight on. For numbers, `AbbreviateNumbers`, `BreakUpLargeNumbers`
and `C_StringUtil.TruncateWhenZero` accept secrets.

**Fix order** for a secret-handling finding: (1) pass the value to an
accepting setter, (2) a duration object or curve-taking API from this section,
(3) a `*FromBoolean` helper, (4) probe with `C_Secrets.Should*BeSecret` and
pick a different code path, (5) `scrubsecretvalues` before a boundary,
(6) only then `issecretvalue` and skip the feature while restricted.

## ForbiddenAspect

`Enum.ForbiddenAspect` restricts what tainted code may do to a specific frame or
script object. Bitfield, values 1-16384:

`SetToDefaults`, `ScriptBindings`, `UntrustedScriptExecution`,
`UntrustedLayoutScriptExecution`, `EventRegistrations`, `AlwaysPropagateInput`,
`ScriptedInput`, `QueryFocus`, `ChangeAnimationTarget`, `RemoveSecretAspects`,
`ChangeParent`, `SetTexture`, `QueryRotation`, `QueryAnimationProgress`,
`AddAnimations`

Several propagate to children and to anything anchored to the object. Run
`api_lookup ForbiddenAspect kind=type` for each value's exact wording.

## Practical rules

1. Probe with `C_Secrets.*` before branching on combat/aura/cooldown data.
2. Never do arithmetic or comparison on a value straight out of a
   `SecretReturns` function without checking `issecretvalue` first.
3. Scrub before crossing a boundary - CVars, addon messages, SavedVariables.
4. `UnitTokenRestrictedForAddOns` in a signature is a signal: that unit argument
   is subject to restriction, unlike plain `UnitToken`.
5. Don't try to launder secrets. The restriction is deliberate; design the
   feature around not knowing, or gate it behind `HasSecretRestrictions()`.
6. Pick the display path before writing code: an accepting setter, a duration
   object or a curve-taking API ([Displaying secret data](#displaying-secret-data-durations-curves-booleans)).
7. Only `AllowedWhenTainted` APIs take secrets from addon code. In this build
   that rules out `SetShown`, `SetScale`, `Button:SetText` and `SetCooldown`.
8. Event payloads are data too: check every handler's arguments with
   `secret_check <EVENT>`.
9. Never read values or geometry back from a widget that displays secret
   data; keep your own copy and lay out from constants.
10. Being allowed to call an API is not permission to branch on its result.
    Check its secret returns and predicates separately from its
    `SecretArguments`.
11. Never probe a restricted getter with `pcall`, and never treat a denied or
    missing read as empty data.
12. Storing a secret as a table value is allowed, but does not permit later
    dedupe, caching, sorting or aggregation on it.

## Testing

You do not need to enter combat or an instance to see how your code handles
secrets. Each restriction can be forced on with a console variable:

```
/console addonCombatRestrictionsForced 1
```

| `Enum.AddOnRestrictionType` | Value | Console variable (set to 1) |
|---|--:|---|
| Combat | 0 | `addonCombatRestrictionsForced` |
| Encounter | 1 | `addonEncounterRestrictionsForced` |
| ChallengeMode | 2 | `addonChallengeModeRestrictionsForced` |
| PvPMatch | 3 | `addonPvPMatchRestrictionsForced` |
| Map | 4 | `addonMapRestrictionsForced` |
| Chat | 5 | `addonChatRestrictionsForced` |

The variable name is the restriction name inside `addon...RestrictionsForced`. These variables are
not saved: they reset to off when the client restarts, so set them again
each session (per third-party docs, not confirmed in Blizzard data). To test one value in isolation, pass it through
`secretwrap(...)` instead.

### Offline (busted) tests

busted cannot produce real secrets. A spec helper can approximate them with a
Lua 5.1 userdata proxy (`newproxy(true)`), whose metatable can make the
operations from [Operations on a secret](#operations-on-a-secret-in-addon-code)
raise errors: `__add`, `__sub`, `__mul`, `__div`, `__mod`, `__pow`, `__unm`,
`__lt`, `__le`, `__len`, `__index`, `__newindex`, `__call`, and `__concat`
returning another proxy. Mock `issecretvalue`, `secretwrap`,
`scrubsecretvalues`, `canaccessvalue` and `C_Secrets.*` against it, and have
mocked restricted APIs return proxies while a "restrictions active" flag is
set. Limits: Lua cannot intercept a boolean test, `==` against a non-proxy,
use as a table key or `type()` (which returns `userdata`), so specs catch
arithmetic, ordering, `#`, indexing and calls but not the rest. The in-game
console variables above remain the real test.

CVars are not part of the generated API docs, so `api_lookup` cannot look
these up. The names come from the client's CVar list (Ketho vscode-wow-api
CVar data).
