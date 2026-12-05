# sim

Local [wowsims/forever](https://github.com/wowsims/forever) gear sims. The
module's behaviour, its commands and its limits are in
[docs/modules/sim.md](../../../docs/modules/sim.md).

| Path | Holds |
|---|---|
| `__init__.py` | `register(host)` (the MCP tools) and `add_cli` (`scryer sim`) |
| `api.py` | the sim questions as compact text, shared by tools and CLI |
| `paths.py`, `pins.py` | where files live in data_root; the sim and toolchain pins |
| `build.py` | `scryer sim build` |
| `harness.py` | runs jobs through bisrun |
| `runner.py` | the detached background job runner |
| `bisrun/` | the Go batch harness source |
| `config/` | spec settings and spec presets (RaidSimRequest JSON) |
