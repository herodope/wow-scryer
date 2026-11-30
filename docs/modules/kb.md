# kb module

A knowledge base of verified facts that apply to every addon: API quirks,
FrameXML behaviour, in-game test results. It is stored in
`data_root/kb.sqlite` and is the user's own data; nothing in it ships.

Facts about one addon only stay in that addon's
`.claude/rules/patterns-<topic>.md`. The findings record that
`check_findings.py` re-checks on each `scryer sync` (scryer.toml `findings`) stays
a file of its own; the kb does not copy or index it.

## A fact

| Field | Holds |
|---|---|
| `id` | stable number; the handle for `supersedes` and `retire` |
| `claim` | the fact, at most 600 characters |
| `topic` | a short lower-case tag (`frames`, `secret values`), or none |
| `source` | how it was verified: a tool and its arguments, `file:line`, or an in-game test |
| `build` | the client build it was verified on; defaults to the installed client's build |
| `evidence` | `measured` or `source-read` |
| `recorded` | UTC time of the record |

A source that names no verification (`memory`, `none`, anything mentioning
memory or recall) is refused. A current fact with the same claim (case and
spacing ignored) and the same build is not recorded twice.

Facts are never deleted. A fact that changed on a newer build, or was wrong,
is **superseded** by a new record (`supersedes=<id>`); the user **retires** a
wrong fact with no replacement from the CLI. Superseded and retired facts are
hidden from search unless `history=true`.

## Tools

| Tool | Does |
|---|---|
| `kb_search` | full-text search over claim, topic and source (each word also matches as a prefix; all words must match, else any word), ranked; no words: the newest facts and the topic counts. `topic=` and `build=` filter, `history=true` includes superseded and retired facts. 20 facts unless `full=true`. Read-only |
| `kb_record` | records one fact and returns it with up to 3 related current facts, so a contradicting one can be superseded. Writes only `kb.sqlite` |

`kb_search` notes facts verified on a build older than the installed client:
they are leads to re-check with the tools, then record again (with
`supersedes=` when the answer changed). The envelope's `verified` is the
weakest evidence among the facts returned, and `build` is set only when they
share one build.

In addon projects `kb_search` is in the allow list and the
`wow-api-researcher` and `wow-reviewer` agents' tools; `kb_record` asks for
approval. `wow-rules.md` section 6 says which facts go in the kb and which in
the addon's patterns files.

## CLI

```
scryer kb search [WORDS...] [--topic T] [--build B] [--history] [--json]
scryer kb record "CLAIM" --source S --evidence measured|source-read [--build B] [--topic T] [--supersedes ID]
scryer kb show ID
scryer kb retire ID --reason TEXT
scryer kb export [-o FILE] [--history]     # markdown, grouped by topic
scryer kb stats
```

## Storage

- SQLite with an FTS5 index kept in step by triggers; schema version in
  `PRAGMA user_version` (1). A file with another version is refused, not
  migrated.
- Readers open `kb.sqlite` read-only and never create it; the first record
  creates it. Every call opens and closes its own connection, and writes run
  in `BEGIN IMMEDIATE` transactions with a 10 s busy timeout, so several
  Claude sessions can share one file.
- doctor reports the file, the counts and how many current facts were
  verified on builds older than the client; it fails when the Python's SQLite
  has no FTS5.
