# Extraction pipeline docs

The pipeline in `scryer/datamine/` reads the Forever client through
wow.tools.local (WTL) and writes `<data_root>/out/<build>/`. Start with
[repo-layout.md](repo-layout.md) for where everything lives.

| Doc | Read before |
|---|---|
| [repo-layout.md](repo-layout.md) | anything: pipeline files, data layout, `wow.db`, `manifest.json` values |
| [sync.md](sync.md) | `scryer sync`: a new build, a downtime with hotfixes only, two products on one build ID |
| [wtl-setup.md](wtl-setup.md) | installing, launching or reconfiguring WTL; the tool stack |
| [wtl-api.md](wtl-api.md) | calling a WTL route: what each returns and how it fails silently |
| [target-and-builds.md](target-and-builds.md) | changing build selection, product codes or the near-miss gate |
| [conventions.md](conventions.md) | changing a pipeline script: the working rules with their measurements |
| [key-facts.md](key-facts.md) | FDIDs, layouts, hotfixes, encryption, GameTables |
| [baseline-metrics.md](baseline-metrics.md) | judging whether an extraction's counts are normal |
| [sod-tags.md](sod-tags.md) | SoD tags and player reachability (`sod_tags`, `spell_reach`) |

Build numbers in these docs are the builds a fact was measured on.
