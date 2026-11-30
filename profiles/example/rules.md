# House rules

Rules for your own addons, added to Scryer's general code rules. Each `##`
section is one topic `code_rules` can return. Keep this file ASCII.

## Options page widgets

Copy the call shape of the nearest existing options row in the same file
before adding a new one.

## Confirmation dialogs

Prefer no dialog. Make a destructive action a two-click button (the first
click relabels it "Click again to confirm"; it reverts when the cursor leaves
the button or the panel closes, never on a timer) or give it an undo.

When a modal is needed, use one small frame of the addon's own, created on
first use, instead of adding entries to Blizzard's `StaticPopupDialogs`.
Blizzard's popup frames are shared with its own dialogs.

## House checklist

Run after the checklist in Scryer's code rules:

- [ ] Options rows copied from an existing row
- [ ] Destructive actions use a two-click button or an undo; a modal is the
      addon's own frame
