# Target, products and build filtering

Read before changing
`fetch_builds.py`, `config.py`'s product or build constants, `classify_build()`,
or any code that picks, filters or diffs builds.

---

## Target

| | |
|---|---|
| Game | World of Warcraft: Forever (Classic+) |
| Install root | `config.INSTALL_ROOT` — stock Battle.net path by default; override with the `WOW_INSTALL_ROOT` env var |
| Flavor folder | `_forever_` |
| TACT product code | `wowf` (live; `config.PRODUCT_CODE`) |
| Beta product code | `wow_classic_beta`, flavor `_classic_beta_` (`config.BETA_PRODUCT_CODE`) |
| CDN path | `tpr/wow` |
| Beta announced | 2026-09-17 — the **public** start |
| First build on CDN | 2026-09-16 18:23 UTC (build 69876, beta) |
| First `wowf` build | 1.60.1.70245 (2026-10-13, stress test) |

**Bare names belong to `wowf`.** `builds.json` keys, `out/<version>/` and WTL's
`dbcs/<version>/` and `manifests/<version>.wtlm` use the bare build for `wowf`.
Beta builds are `wow_classic_beta:<id>` in `builds.json` and
`wow_classic_beta-<version>` on disk, so no default or previous-build lookup
picks them up. See "Two products on one build ID" in
[sync.md](sync.md).

Storage is **CASC** (not MPQ). Builds predate the announcement by about a day:
69876 and 69893 were both pushed on 09-16. Do not use 2026-09-17 as a lower
bound when looking for builds — it is a press date, not a data date.

`builds.json` is the build index: `buildConfig` / `cdnConfig` per build. These
hashes are the only way to reach a build after Blizzard rotates it off the live
version list. Capture them on every new build, before anything else (`scryer sync` does this first). The index is
two files read as one: the shipped `builds.json` in the repository and the
data folder's `builds.json`, where `fetch_builds.py` writes new captures (a key
in both keeps the shipped entry). `fetch_builds.py --ship` copies the data
folder's captures into the shipped file for the maintainer to commit. 69876 and
69893 are already off the live list and reachable only through WTL's archive
(`GET /build/list`).

> **A `cdnConfig` rotates independently of the build.** The `buildConfig` is
> the stable identity; treat a changed `cdnConfig` for an unchanged
> `buildConfig` as normal, and keep whichever you captured rather than assuming
> one supersedes the other.


## Build filtering

`wowf` has carried only 1.60 builds (✅ measured 2026-11-17 against
wago.tools, 14 builds). The beta's `wow_classic_beta` is a **recycled product
code**. It has previously hosted:

| Version line | Product |
|---|---|
| 1.13.x | Classic 2019 beta |
| 1.14.x / 1.15.x | Classic Era / SoD / Anniversary betas |
| 2.5.x | Burning Crusade Classic beta |
| 3.4.x | Wrath Classic beta |
| 4.4.x | Cataclysm Classic beta |
| 5.5.x | Mists of Pandaria Classic beta |
| **1.60.x** | **Forever** — our target |

**The version regex alone is the discriminator.** ✅ measured 2026-09-20 against
`GET /build/list`: the complete set of version lines that have ever lived on
this product code is **1.13, 1.60, 2.5, 3.4, 4.4 and 5.5**. Only 1.60 is
Forever, and nothing else comes near it. A build belongs to Forever if:

```
version matches  ^1\.6\d\.       (tolerant of a future 1.61 content patch)
```

Anything failing that is a **different game**. Discard it quietly. Never diff
across the boundary — comparing 1.60 against 5.5 produces meaningless noise.
`diff_builds.py` must refuse to run if either build fails this filter.

Do **not** filter on date; wago.tools backfills and re-indexes older builds,
and the beta's public start date is a day later than its first build.

### The build-ID gate is a sanity check with a loud failure mode

`FOREVER_MIN_BUILD_ID` (**69876**, the oldest build observed) is *not* how
Forever is identified. It exists to catch one hypothetical: a future 1.6x
build on a recycled product code that is **not** Forever. That has never
happened.

A build matching the version pattern but falling below the gate is a
**near miss**, and near misses are never silent:

| Verdict | `classify_build()` | Behaviour |
|---|---|---|
| `forever` | version matches, id ≥ gate | proceed |
| `near_miss` | version matches, id < gate | **banner on stderr naming the build**, recorded in `config.NEAR_MISSES`, re-listed in `fetch_builds.py`'s summary with its hashes |
| `foreign` | version does not match | dropped with a one-line log |

A near miss and a different game must never be indistinguishable in the
output. **Never raise the threshold.** If a near miss appears, lower the gate
to match reality and capture the build's `buildConfig`/`cdnConfig`
immediately. A near miss on a *higher* ID than anything seen is impossible by
construction.

## Endpoints

```
https://us.version.battle.net/v2/products/wowf/versions
https://us.version.battle.net/v2/products/wowf/cdns
```

Pipe-delimited, not JSON. The `## seqn` line is a comment, not data. Regions:
`us`, `eu`, `kr`, `tw`, `cn`. Use `us`. Regions can serve different builds
during a rollout: on 2026-11-17 `us` served 70959 while `eu`, `kr`, `tw` and
`cn` still served 70938. `fetch_builds.py --all-regions` captures every one.
