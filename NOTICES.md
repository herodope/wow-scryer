# Notices

Scryer's own code is MIT-licensed (see `LICENSE`). World of Warcraft is a
trademark of Blizzard Entertainment. Scryer is not affiliated with or endorsed
by Blizzard.

## The API index (`api.db`)

`api.db` is the one data file in this repo. It is built from:

| Source | License | What is used |
|---|---|---|
| Blizzard's generated API documentation (`Blizzard_APIDocumentationGenerated`) and FrameXML, read from the client's UI files (fallback: the [Gethe/wow-ui-source](https://github.com/Gethe/wow-ui-source) mirror, `forever` branch) | Blizzard | Function, event, type, secret-flag and predicate records (`api`, `secret_flags`, `secret_predicates` tables); FrameXML functions, mixins, methods, templates and child keys, named frames, fonts (source `framexml`) |
| [Ketho/vscode-wow-api](https://github.com/Ketho/vscode-wow-api) | MIT | Struct fields, aliases and enums Blizzard does not define (source `ketho`); script handler names; names of GlobalStrings and color globals, without their values; engine globals from `Annotations/Core/Data/Wiki.lua` (source `ketho-wiki`) |
| [warcraft.wiki.gg](https://warcraft.wiki.gg) | CC BY-SA | Facts only, no prose: structure fields and NeverSecret marks, handler argument names and types, `hooksecurefunc` forms, LEGACY forms of moved APIs (source `wiki`) |
| [TradeSkillMaster/wowlua-ls](https://github.com/TradeSkillMaster/wowlua-ls) | GPL-3 | Nothing copied. Read only to learn where each kind of data comes from; two global names in `known_globals.txt` were taken from its runtime-globals list after confirming them in the Forever source |

Every supplemental record carries its `source` tag, and lookups print it.
Records Scryer classifies itself (primitive types, script objects, the client
frames `UIParent` and `WorldFrame`) have source `curated`. Where a source
disagrees with Blizzard, Blizzard wins; the `api` table is never changed by
supplemental data. The GlobalString names are a retail snapshot and may differ
on Forever.

Each `api.db` records what it was built from in its `scryer_meta` table:
client build of the index and of the FrameXML, the UI source (client dump or
wow-ui-source commit) and the vscode-wow-api commit. `scryer doctor` prints
them.

The MIT license notice for Ketho/vscode-wow-api:

```
MIT License

Copyright (c) 2020 Ketho

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## The WoWDBDefs reader (`scryer/modules/data/dbdefs.py`)

`dbdefs.py` is a Python port of how these projects read WoWDBDefs files, so
that Scryer's fallback answers match WTL's: DBDefsLib's `DBDReader`,
`DBDMReader`, `DBDEnumReader`, `Build` and `BuildRange` (WoWDBDefs `code/`,
BSD-3-Clause), DBCD's `FilesystemEnumProvider` (MIT) and WTL's
`DBDProvider`, `HeaderController` and `MetaController` (MIT). No WoWDBDefs
definition files are included; Scryer reads the user's own clone.

```
WoWDBDefs code: Copyright 2022 WoWDBDefs Contributors

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

DBCD (Copyright (c) 2020 wowdev) and wow.tools.local (Copyright (c) 2022
Martin Benjamins) are MIT-licensed, under the same terms as the MIT notice
above.

## The sim module's presets (`scryer/modules/sim/config/presets/`)

`prot_paladin.json` and `ret_paladin.json` are made with `bisrun preset` from
[wowsims/forever](https://github.com/wowsims/forever)'s spec setups
(`ui/specs/paladin/*/defaults.siml`, ret's `apls/default.apl.siml`). The
harness in `scryer/modules/sim/bisrun/` is Scryer's own code and links
against the user's local checkout of the sim; no other wowsims file is
included. wowsims/forever is Copyright (c) 2022 wowsims team, MIT-licensed,
under the same terms as the MIT notice above.

## Tools used but not included

None of these files are in this repo. Scryer clones or builds them into the
user's `data_root\vendor\`:

| Project | License |
|---|---|
| [wow.tools.local (WTL)](https://github.com/Marlamin/wow.tools.local) | MIT |
| [WoWDBDefs](https://github.com/wowdev/WoWDBDefs) | code BSD-3-Clause, definitions CC BY-SA 4.0 |
| [wowsims](https://github.com/wowsims) | MIT |
| [luacheck](https://github.com/lunarmodules/luacheck) | MIT (downloaded as a binary) |
