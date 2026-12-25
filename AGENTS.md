# Working on Scryer

Guidance for coding agents working in this repo. Each module's behaviour and
its constraints are in [docs/modules/](docs/modules/); read the module's page
before changing its behaviour.

## Layout

| Path | Holds |
|---|---|
| `scryer/core/` | config, module registry, doctor, result envelope, versions, MCP server, CLI |
| `scryer/modules/<name>/` | one module each (`api`, `data`, `extract`, `addon`, `kb`, `market`, `characters`, `sim`; `logs` is parked), with a `module.toml` |
| `scryer/datamine/` | the extraction pipeline (WTL -> `data_root/out/`), scripts that import each other by bare name |
| `builds.json`, `sod_allowlist.json`, `sod_manual.json` | version-service hashes per build (the shipped copy; users' own captures go to `data_root/builds.json`) and hand-kept SoD tags (pipeline inputs) |
| `skills/` | short skills: when to call which tool (the plugin shows them as `scryer:<name>`) |
| `profiles/example/` | house-rules template; real profiles live in the user's `data_root` |
| `.claude-plugin/` | the Claude Code marketplace and plugin manifests (the repo root is the plugin) |
| `packaging/` | the Claude Desktop `.mcpb` manifest and `build.py` (extension and skill zips into `dist/`) |
| `tests/` | unit tests, question-set eval, regression checks |
| `docs/` | per-module docs, `docs/datamine/` (the pipeline and WTL), packaging |

## Running

From the repo root, without installing:

```
python -m scryer doctor          # health and version-mismatch report
python -m scryer modules         # module states
python -m scryer serve           # MCP server on stdio
python -m scryer api -h          # module commands (lookups, scan, index rebuild)
python -m unittest discover -s tests -t .
python -m tests.eval.check_api   # api questions of tests/eval/questions.toml
python -m tests.eval.check_pipeline   # sod_tags / spell_reach checks on the newest wow.db
python -m tests.eval.check_index      # sandboxed index rebuild vs the shipped api.db (needs lupa, the UI dump)
python packaging/build.py        # dist/: the .mcpb and the skill zips, then which installs are stale
python -m pip lock ".[index]" -o pylock.toml   # refresh the dependency lockfile
claude plugin validate .         # plugin and marketplace manifests
```

`python <repo>/scryer/__main__.py serve` works from any folder, which is how
an MCP client launches it. Config lookup is in `scryer/core/config.py`; every
key is in `scryer.example.toml`. The module contract (`module.toml`,
`register(host)`, states) is in `scryer/core/registry.py`.

## Rules

- Windows only. Python 3.12 or newer.
- `pylock.toml` pins every dependency for security scanning; refresh it whenever
  `pyproject.toml` dependencies change. It is resolved for Windows and the Python
  version that ran `pip lock`.
- No extracted game data in the repo. The shipped data files are `api.db` and
  the sim module's configuration (presets made from upstream's setups, spec
  files, rules templates).
- Users' sim rules profiles, sim results and character profiles live in
  `data_root`, never in the repo.
- No machine-specific data in tracked files: no absolute paths, drive letters,
  user names or emails. Paths come from `scryer.toml` in the user's `data_root`.
- Personal content (house rules, addon lists) goes in a profile in `data_root`,
  never in the repo.
- Do not patch code in `vendor/` checkouts; import or copy it with its license
  notice.
- Every tool returns the envelope `{build, source, verified, data, truncated?}`
  and caps results by default (`full=true` lifts the cap).
- Read-only tools declare `readOnlyHint`.
- Modules call each other in-process, never through the agent.
- A parked module (`status = "parked"`) registers nothing.

## Evidence

- Every rule states whether it was **measured** or **source-read**.
- A number computed by the sim is **simulated**: it carries the iterations and
  the noise it was simmed with, and the sim sha, item db and rules it depends on.
- A table or field that was not scanned is **NOT MEASURED**, never 0.
- A fix that works does not confirm its diagnosis.

## Docs and commits

- Docs and comments describe the current state and how to use it.
- Commit messages say what changed and why, in product terms.
