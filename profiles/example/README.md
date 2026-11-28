# Example profile

A profile holds your own house rules: conventions for the addons you write,
beyond the general code rules Scryer ships. Scryer reads it from
`<data_root>/profiles/<name>/`, where `<name>` is `profile` in `scryer.toml`
(default `default`). Copy this folder there and edit it.

| File | Read by | Holds |
|---|---|---|
| `rules.md` | `code_rules` (doc `house`) | house rules as `##` sections |
| `profile.toml` | `scan_addon` | extra STYLE checks, `[[scan.style]]` |

House rules apply to your own addons only. `scan_addon` with
`house_rules=false` (CLI: `scryer api scan <path> --no-house`) leaves them out,
which is the right setting for a third-party addon.
