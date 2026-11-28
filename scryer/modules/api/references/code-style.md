# Addon code style (code rules)

These rules apply to every addon written with Scryer. They override
`addon-basics.md` and any general WoW convention where the two conflict. If a
user request would break one, say which rule and ask before doing it.

House rules for the user's own addons (their framework, widgets and popups)
live in their profile; `code_rules house` returns them. Apply them only to
that user's own addons. Never apply this file or the house rules to a
third-party addon being scanned or ported.

This file is ASCII only on purpose. Keep all code you write the same way.

## Contents
1. Zero cost unless enabled
2. Zero behavior change without opt-in
3. Low cost when enabled
4. Zero taint risk
5. WoW Forever only
6. Lua 5.1 only
7. ASCII only
8. Match the surrounding code
9. Fix the cause, not the symptom
10. Exceptions need a decision
11. Pre-submit checklist

---

## 1. Zero cost unless enabled

If a change adds a setting, users who never turn it on pay nothing:

- no event registrations
- no hooks doing work
- no frames created
- no OnUpdate

Build lazily on first enable. Register events only while the feature is active,
and unregister them on disable.

```lua
local frame -- nil until first enable

local function OnEvent(self, event, ...)
    -- feature work
end

function Feature:Enable()
    if not frame then
        frame = CreateFrame("Frame")
        frame:SetScript("OnEvent", OnEvent)
    end
    frame:RegisterEvent("PLAYER_TARGET_CHANGED")
end

function Feature:Disable()
    if frame then
        frame:UnregisterAllEvents()
        frame:Hide()
    end
end
```

Hooks cannot be removed. Install a hook only on first enable, and make its body
return immediately while the feature is off:

```lua
local hooked, active = false, false

function Feature:Enable()
    active = true
    if not hooked then
        hooksecurefunc("SomeBlizzardFunc", function(...)
            if not active then return end
            -- feature work
        end)
        hooked = true
    end
end

function Feature:Disable()
    active = false
end
```

Wrong: creating frames, registering events, or installing hooks at file load
"to be ready".

Disable undoes everything enable started:

- unregister the feature's events
- cancel its `C_Timer.NewTicker` / `NewTimer` handles
- make pending `C_Timer.After` callbacks harmless: check an `active` flag or a
  generation counter at the top of the callback, so a stale one cannot restart
  work after disable or run twice after a re-enable
- installed hooks return early (they cannot be removed)

```lua
local active, generation = false, 0

function Feature:Enable()
    active = true
    generation = generation + 1
    local mine = generation
    C_Timer.After(1, function()
        if not active or mine ~= generation then return end
        -- feature work
    end)
end

function Feature:Disable()
    active = false
    generation = generation + 1
end
```

## 2. Zero behavior change without opt-in

- Every new setting defaults to OFF.
- A feature that appears for everyone after an update is a violation, even if
  it is good.
- Only genuine bug fixes may change behavior without opt-in.

When adding a setting, add its default as `false` (or the off value) in the
defaults table, and check it before calling `Enable()`.

## 3. Low cost when enabled

Opted-in features must still be cheap.

- Event-driven only. Never OnUpdate polling.
- No wall-clock timers as logic gates. Do not decide behavior based on
  elapsed-time checks. If an event fires in bursts, mark state dirty and do the
  work once, rather than gating on time.
- No per-frame or per-event table allocations in hot paths. Reuse tables;
  `wipe()` instead of `= {}` inside handlers.
- Small loops. No scanning all units / all auras / all bags when the event
  payload already says what changed (for example `UNIT_AURA` updateInfo).

```lua
-- wrong: new table every event
local function OnEvent(self, event, unit)
    local list = {}
    ...
end

-- right: one table, reused
local list = {}
local function OnEvent(self, event, unit)
    wipe(list)
    ...
end
```

## 4. Zero taint risk

The rule that gets PRs rejected most often. Not negotiable.

- Any feature that can cause a Lua error in any way will be rejected.
- Never modify, replace, or reskin Blizzard secure frames or protected code
  paths in ways that can spread taint.
- Never touch protected frames or attributes in combat. Check
  `InCombatLockdown()` and defer to `PLAYER_REGEN_ENABLED`.
- Nil-check every API the index flags as `may return nothing`.
- Treat aura, cooldown, power, threat and unit-identity data as possibly
  secret. Read `references/secret-values.md` before touching it.

## 5. WoW Forever only

Target: WoW Forever, Classic+ (1.16), on the Midnight-generation client API.

- One codebase, one client.
- No version gates or compatibility branches (no `WOW_PROJECT_ID` checks, no
  `if C_Foo then ... else <old API> end` fallbacks).
- Never reference APIs or CVars that Midnight replaced. If
  `scan_addon` reports it as MOVED or MISSING, it is not allowed.

## 6. Lua 5.1 only

- No `goto`, no `::labels::`.
- No integer division `//`, no bitwise operators (`&`, `|`, `~`, `<<`, `>>`).
  Use the `bit` library.
- No `<const>` / `<close>` locals.
- Use `select("#", ...)` for vararg counts, and `unpack` (global), not
  `table.unpack`.

For "continue" inside a loop, wrap the body in `repeat ... until true` and use
`break`, or restructure with an `if`.

## 7. ASCII only

In code, comments and strings. Multi-byte characters corrupt in the packaging
pipeline.

- No em dashes or en dashes. Use `-` or `--`.
- No curly quotes. Use `"` and `'`.
- No ellipsis character. Use `...`.
- No non-ASCII symbols (arrows, bullets, check marks). Use a texture or an
  escape sequence if a glyph is needed on screen.

## 8. Match the surrounding code

Before building any options widget (row, slider, swatch, cog popup), find the
nearest existing example in the same file and copy its shape. The codebase is
consistent on purpose. Do not introduce a new pattern when an existing one
covers the case.

If no example exists in the same file, look in the nearest sibling file, and
tell the user which example you copied from.

Copying is the default, not an excuse:

- Never copy an unsafe or wasteful pattern just because it already exists.
  Correctness, secret-safety and sections 1-5 come first.
- If a different approach gives a real gain, stop and show the existing
  pattern, the concrete alternatives, the tradeoffs and your recommendation,
  and let the user decide. No churn or new abstractions for tiny or
  speculative gains.

## 9. Fix the cause, not the symptom

- Before changing code for a bug, name the failing operation, the unexpected
  value or state, and why it arose. Trace where the value came from. Say
  whether the cause is verified or a hypothesis.
- Do not add a nil check, default or guard just to silence the error.
  Nil-checking an API the index flags `may return nothing`, or other genuinely
  optional input, is input handling, not symptom-hiding.
- If the cause cannot be found or fixed and a workaround is the only option,
  stop and explain the evidence and options to the user before writing it.
- A fix that removes the symptom does not prove the diagnosis. Validate the
  fix against the original failure.

## 10. Exceptions need a decision

If a feature genuinely needs to break a rule above (for example per-frame
animation that needs OnUpdate), stop before writing it. Explain why it is
needed, give concrete approaches with their runtime and lifecycle cost, and
recommend one. Do not silently waive a rule, and do not quietly drop intended
behavior to satisfy one.

## 11. Pre-submit checklist

Run through this before presenting any code:

- [ ] Nothing created, registered or hooked until first enable
- [ ] New settings default OFF
- [ ] Events unregistered on disable; timers cancelled or made harmless;
      hooks early-return when off
- [ ] No OnUpdate, no time-based gates, no tables allocated in handlers
- [ ] Every `may return nothing` API nil-checked
- [ ] No protected changes in combat; secret-value data handled
- [ ] Bug fixes address a named cause, not just the symptom
- [ ] No version gates, no replaced APIs (scan_addon MOVED/MISSING)
- [ ] Lua 5.1 syntax only
- [ ] ASCII only (`scan_addon`, STYLE section)
- [ ] Copied an existing example, or got the user's decision to depart from it

Lifecycle checks, for any feature with a setting:

- [ ] Never enabled: no frames, events, hooks, timers or work
- [ ] Enable, disable, enable again: no duplicate registrations, no hook doing
      work twice, no extra tickers
- [ ] After disable: no pending callback restarts work
- [ ] Offline tests run the callbacks they rely on; a no-op `C_Timer` stub
      proves nothing

Report what was checked, in these words: "API index-verified" (looked up in
this index), "supplemental, unverified" (api_lookup status supplemental_only), "scan_addon clean
on <files | whole addon>", and "in-game verified" only when the user confirms
it in the client. A lookup or a clean scan is not in-game validation.

For the user's own addons, also run the house checklist (`code_rules house`).
