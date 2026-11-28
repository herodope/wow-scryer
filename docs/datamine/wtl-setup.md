# Running WTL and the tool stack

Read before launching or reconfiguring WTL, or adding a dependency on another wowdev tool.

---

## Running WTL

```powershell
& <scryer checkout>\scryer\datamine\run-wtl.ps1             # data_root from SCRYER_DATA_ROOT
& <scryer checkout>\scryer\datamine\run-wtl.ps1 -DataRoot <data_root>
# http://localhost:5080
```

WTL lives in `<data_root>\vendor\wow.tools.local`. A first install clones and
builds it there (the .NET 10 SDK on PATH):

```powershell
git clone https://github.com/Marlamin/wow.tools.local <data_root>\vendor\wow.tools.local
```

Then set its `config.json`: `definitionDir` to
`<data_root>\vendor\WoWDBDefs\definitions` (after `scryer extract run
sync_refs`), `wowFolder` to the install root (the folder holding
`.build.info`), `wowProduct` to `wowf`, `region` to your region. `scryer
doctor` warns when `definitionDir` points anywhere else.

- **Close WoW and idle Battle.net first** — CASC file locks will cause a partial
  or failed load.
- `config.json` is read from the **working directory**, which is why it must be
  launched from `vendor/wow.tools.local`. The built exe under `bin/Release/`
  needs its own copy beside it. Use `run-wtl.ps1` and avoid the trap.
- First start downloads definitions and the listfile; expect several minutes and
  3–5 GB RAM.
- It is a **blocking server**. Scripts that depend on it must detect it is not
  running and fail with a clear message rather than hanging.
- ⚠️ The **Manual build** box on the Diff page defaults to product `wow`. It
  must be `wowf` (`wow_classic_beta` for a beta build). Invalid config hashes
  crash WTL outright.

## Tool stack

| Tool | Role | Repo |
|---|---|---|
| wow.tools.local | **Extraction engine + UI.** File browser, DB2 tables, build diffing, model viewer, hotfixes | `github.com/Marlamin/wow.tools.local` |
| TACTSharp | Raw CASC/TACT extraction, CDN-only builds | `github.com/wowdev/TACTSharp` |
| WoWDBDefs | DB2 column definitions — clone locally, set as WTL's DBD dir | `github.com/wowdev/WoWDBDefs` |
| wow-listfile | FDID → path mapping (the release CSV, not a clone) | `github.com/wowdev/wow-listfile` |
| TACTKeys | Decryption keys for encrypted content | `github.com/wowdev/TACTKeys` |
| DBCD | DB2 reader (used internally by WTL) | `github.com/wowdev/DBCD` |
| wago.tools | Remote source for builds not on disk; build history | `wago.tools` |

The **wow.tools website** is deprecated; the **tooling** is not. WTL, TACTSharp,
DBCD and WoWDBDefs are all actively maintained. Site deprecation notices do not
apply to the libraries.
