# Decisions

Scryer's fixed design decisions. Change one only by editing this file in the
same commit as the code that follows from it.

## Design decisions

| # | Decision |
|---|---|
| D1 | Name: **Scryer**: CLI `scryer`, MCP server `scryer`, Python package `scryer`, repo `wow-scryer`. MCP tool names have no prefix. Claude Code shows them as `mcp__scryer__<tool>` for a server registered as `scryer`, and as `mcp__plugin_scryer_scryer__<tool>` from the plugin; addon installs name both. |
| D2 | **Windows only.** Mac and Linux are deferred. |
| D3 | **No extracted game data ships**: no DB2 extracts, no ID/name packs. Users run the extraction pipeline (WTL) against their own client, and the data tools work only against that extraction. The one shipped data file is the API index `api.db` (Q6). |
| D4 | The extractor is the **WTL pipeline from wow-datamine**; no other extractor is built. It lives in this repo (`scryer/datamine/`, a plain copy, Q11) and writes to `data_root` (`out/`, `vendor/`). |
| D5 | Targets: **Claude Code** (plugin marketplace) and **Claude Desktop** (`.mcpb`). No claude.ai distribution. Claude Code gets **one plugin**, `scryer` (server and all skills; modules are switched in `scryer.toml`), added from the user's clone. See docs/packaging.md. Other agents get a README note and the agent-neutral checks (tool next-step messages, `AGENTS.md`, pre-commit hook). |
| D6 | **Per-addon rules copies stay**: `.claude/rules/wow-rules.md`, the managed `.claude/CLAUDE.md` block, per-addon agents and settings, `.luacheckrc`. Rules files in the project load every session, headless included, without an import approval prompt; each copy is rendered with that addon's paths; per-addon Edit deny rules protect the client AddOns folder, the toolkit, the UI source and the skill; one template re-rendered by `update` prevents drift. |
| D7 | **Patch-note and hotfix report outputs are retired.** Diffs are queries (`patch_diff`, `hotfix_diff`) that the agent reports from. An output redesign is a separate later project. |
| D8 | **Sim: scaffolding only.** `scryer/modules/sim/` holds a parked `module.toml` and a README, nothing else. No sim code is ported. |
| D9 | Personal content never ships. It lives in **profiles** and **user data outside the repo** (`data_root`). |
| D10 | Claude Code (CLI or Desktop's Code tab) gets everything. Claude Desktop's Chat tab gets MCP tools and skills only: no hooks, subagents or project rules. Develop addons in Claude Code; use Chat for questions. |
| D11 | `sod_tags` and `spell_reach` stay; `build_db.py` writes them. **Retail contamination checks are dropped**: Scryer never calls `contamination.py`. |
| D12 | **One repo**, one version string, all modules including the extraction pipeline. The sim is not absorbed in this project; it moves to a temporary unversioned folder (Q10). |

## Confirmed answers

| # | Question | Answer |
|---|---|---|
| Q1 | `data_root` default | `%LOCALAPPDATA%\scryer`. Any user can point `scryer.toml` at another folder. |
| Q2 | Kinds `data_resolve` covers | spell, item, npc (creature), quest, map, area, faction: ID to name plus 2-4 key fields, read from the user's `wow.db` (no packs, D3). |
| Q3 | kb storage | SQLite in `data_root` (`kb.sqlite`, queryable by tools), with a markdown export command. |
| Q4 | License | MIT. `NOTICES.md` covers what `api.db` is built from: Ketho/vscode-wow-api (MIT), warcraft.wiki.gg facts (CC BY-SA, facts only, per `PROVENANCE.txt`), Blizzard's generated API docs. No WTL (MIT), wowsims (MIT) or WoWDBDefs (code BSD-3, data CC BY-SA 4.0) files are copied into the repo; they are cloned or built into `data_root/vendor/`. |
| Q5 | Repo hosting | Local repo only. No remote and no push until Scryer is tested locally and the maintainer approves. |
| Q6 | API index `api.db` | Shipped in the repo, rebuilt by the maintainer each build. Users can rebuild it locally. |
| Q7 | Findings re-checks | Not ported to the kb. Open findings stay in a local findings record (scryer.toml `findings`) and `check_findings.py` re-checks them on patch day. The kb holds new facts and does not copy the findings (one source per topic). |
| Q8 | MCP server launch | The same Python the extraction pipeline uses (3.12+, `pip install mcp`). No `uv`. |
| Q9 | Build retention | The 3 newest Forever builds keep a full `out/<build>/`. Older Forever builds keep their CSVs and `manifest.json` and drop `wow.db`. Beta builds are dropped. The newest SoD reference build (`^1\.15\.`, currently `1.15.9.69722`) is always kept because `sod_tags` reads it. |
| Q10 | Sim location after wow-datamine is deprecated | A temporary folder named `sim` beside the project checkouts, not a git repo, until Scryer's sim module is unparked; then it is folded into that module. |
| Q11 | Moving the pipeline in Phase 7a | Plain copy, no git history. |

## Evidence rules

Carried over from the datamine and applied to every rule, doc and tool answer:

- Every rule states whether it was **measured** or **source-read**.
- A table or field that was not scanned is reported as **NOT MEASURED**, never 0.
- A fix that works does not confirm its diagnosis.
