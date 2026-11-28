# House rules

Rules for your own addons, added to Scryer's general code rules. Each `##`
section is one topic `code_rules` can return. Keep this file ASCII.

## Options page widgets

Copy the call shape of the nearest existing options row in the same file
before adding a new one.

## Confirmation dialogs

Use your addon's own confirmation helper instead of `StaticPopup_Show`.

## House checklist

Run after the checklist in Scryer's code rules:

- [ ] Options rows copied from an existing row
- [ ] Confirmation dialogs use the house helper
