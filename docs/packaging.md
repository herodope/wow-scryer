# Packaging

Scryer reaches Claude Code as a plugin and Claude Desktop as an extension
(`.mcpb`). Both launch the same server, `scryer/__main__.py serve`, on the
user's own Python (Q8).

## Claude Code plugin

| File | Holds |
|---|---|
| `.claude-plugin/marketplace.json` | marketplace `wow-scryer` with one plugin, `scryer`, source `./` |
| `.claude-plugin/plugin.json` | plugin `scryer`: options `python` and `data_root` (both required), server `scryer` |
| `skills/<name>/SKILL.md` | the plugin's skills, shown as `scryer:<name>` |

The plugin root is the repository root, because a plugin cannot reference
files outside its own folder and the server is the `scryer/` package. Users
add the marketplace from their clone: Claude Code then loads the plugin in
place, and `${CLAUDE_PLUGIN_ROOT}` is the clone. A marketplace added from
GitHub loads a versioned cache copy instead (`~/.claude/plugins/cache/...`);
doctor's `scryer install` check warns about that, because addon projects
render hook paths into the folder Scryer runs from.

The server gets `SCRYER_DATA_ROOT` from the `data_root` option.

Tool names. A session sees the plugin's tools as
`mcp__plugin_scryer_scryer__<tool>`, and a server registered with `claude mcp
add scryer` as `mcp__scryer__<tool>`. Addon installs write both forms into
the allow rules and the agents' `tools:` lists
(`scryer/modules/addon/install.py`, `TOOL_PREFIXES`).

Check the manifests with `claude plugin validate .` (source-read checks only).

## Claude Desktop extension

`packaging/mcpb/manifest.json` is the manifest template (manifest_version
0.3, server type `python`). `python packaging/build.py` writes into `dist/`:

- `scryer-<version>.mcpb`: the manifest with its `tools` list filled in from
  the module registry, plus the git-tracked `scryer/`, `builds.json`,
  `sod_allowlist.json`, `sod_manual.json`, `LICENSE`, `NOTICES.md` and
  `README.md`
- `skills/scryer-<name>.zip`: each skill as a folder `scryer-<name>`, for
  Claude Desktop's skill upload

The extension runs `${user_config.python} ${__dirname}/scryer/__main__.py
serve`. Its options reach the server as environment variables, which win over
`scryer.toml`:

| Option | Variable |
|---|---|
| `data_root` (no default; unset means `%LOCALAPPDATA%\scryer`) | `SCRYER_DATA_ROOT` |
| `client` (no default; unset means `scryer.toml` or auto-detect) | `SCRYER_CLIENT` |
| `module_api`, `module_data`, `module_extract`, `module_kb` (default on), `module_addon` (default off) | `SCRYER_MODULE_<NAME>` = `true` or `false` |

An empty value, or a `${...}` placeholder left unsubstituted, counts as unset
(`scryer/core/config.py`, `env_value`). Optional path options carry no
`default`: an unset option reaches the server as its literal placeholder.

Claude Desktop shows its generic warning that an extension gets access to
everything on the computer for any extension not verified by Anthropic. The
server runs as an ordinary process with the user's rights. Its tools read the
data folder, the client folder and the shipped `api.db`, write only
inside the data folder (`kb.sqlite`, the diff cache in `cache\extract\`),
plus addon projects and the client AddOns folder when the addon module is on,, and reach the network only at the configured WTL address
(`wtl_url`, default localhost). Doctor reports a bundle as `scryer
install: Claude Desktop extension`; addon projects and patch day need a clone.

Check the manifest with `npx @anthropic-ai/mcpb validate <unpacked>/manifest.json`.

## Releasing

1. Set the version in `scryer/__init__.py`, every `module.toml`,
   `.claude-plugin/plugin.json`, the marketplace entry and
   `packaging/mcpb/manifest.json`. `tests/test_packaging.py` fails while they
   differ.
2. Rebuild `api.db` for the newest client build (docs/modules/api.md) and
   commit it.
3. `python -m unittest discover -s tests -t .`
4. `python packaging/build.py`, then attach `dist/scryer-<version>.mcpb` and
   `dist/skills/*.zip` to the GitHub release.

## Known limits

- The bundle needs the user's Python with `mcp` installed. MCPB's `python`
  server type expects bundled dependencies, and `mcp` depends on compiled
  packages (pydantic-core), so the extension cannot carry them.
- Measured: the manifest passes `mcpb validate`, and the bundled server,
  unpacked and started over stdio with the extension's variables (or with
  them left as literal placeholders), serves the expected tools and doctor
  report. NOT MEASURED: installing it in Claude Desktop, and the skill zips'
  upload format.
- Measured: `claude plugin validate .` passes and lists the four skills as
  `scryer:<name>`. NOT MEASURED: an installed plugin's server start,
  `--config` at install, and the `mcp__plugin_scryer_scryer__` names in a
  live session.
