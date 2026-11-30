"""kb module: verified facts that apply to every addon, in data_root/kb.sqlite.

MCP tools: kb_search, kb_record.
CLI: scryer kb search|record|show|retire|export|stats (scryer kb -h).

The findings record (scryer.toml `findings`) is not in the kb: it stays a
file of its own, and check_findings.py re-checks it on each scryer sync.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from scryer.core.datamine import version_key as _vkey
from scryer.core.envelope import cap_table, envelope
from scryer.modules.kb import store

SOURCE = "Scryer kb (data_root/kb.sqlite)"
SEARCH_ROWS = 20
RELATED_ROWS = 3
NO_KB = "kb.sqlite does not exist yet: no fact has been recorded."
NO_HIT = "No fact matched. That is not evidence either way: answer from the other tools."
USE_NOTE = ("Each fact holds the source and build it was verified on; quote both when you rely "
            "on one.")


def _cfg(ctx):
    return getattr(ctx, "config", None) if ctx is not None else None


def _err(msg: str, nxt: str | None = None) -> dict:
    return envelope({"error": msg}, source=SOURCE, verified="unverified", next_step=nxt)


def _need_root(ctx) -> Path:
    cfg = _cfg(ctx)
    if cfg is None:
        raise store.KbError(getattr(ctx, "config_error", None) or "no scryer.toml loaded")
    return Path(cfg.data_root)


def client_version(cfg) -> str | None:
    """The installed client's build, the default build of a new fact."""
    from scryer.core import winpaths
    if cfg is None:
        return None
    flavor = cfg.client or winpaths.detect_client()
    cb = winpaths.client_build(flavor) if flavor else None
    return cb.version if cb else None


def _older_note(facts: list[store.Fact], client: str | None) -> list[str]:
    if not client:
        return []
    old = [f for f in facts if _vkey(f.build) and _vkey(f.build) < _vkey(client)]
    if not old:
        return []
    return [f"{len(old)} of these fact(s) were verified on a build older than the client "
            f"({client}): re-check with the tools before relying on them, then record the result "
            "(supersedes= when it changed)."]


def _weakest(facts: list[store.Fact]) -> str:
    return "source-read" if any(f.evidence == "source-read" for f in facts) else "measured"


def _one_build(facts: list[store.Fact]) -> str | None:
    builds = {f.build for f in facts}
    return builds.pop() if len(builds) == 1 else None


def search_envelope(ctx, query: str = "", topic: str = "", build: str = "",
                    history: bool = False, full: bool = False) -> dict:
    try:
        root = _need_root(ctx)
        res = store.search(root, query, topic, build, history, limit=None if full else SEARCH_ROWS)
        if res is None:
            return envelope({"facts": [], "total": 0}, source=SOURCE, verified="measured", notes=[NO_KB])
        facts, total = res
        data: dict = {}
        if not query.strip():
            st = store.stats(root)
            data["topics"] = st["topics"] if st else {}
        rows, cut = cap_table([f.as_dict(history) for f in facts], full=full)
        data.update({"facts": rows, "total": total})
        notes = _older_note(facts, client_version(_cfg(ctx)))
        notes.append(USE_NOTE if facts else NO_HIT)
        return envelope(data, source=SOURCE, verified=_weakest(facts), build=_one_build(facts),
                        truncated=cut or total > len(facts), notes=notes)
    except store.KbError as exc:
        return _err(str(exc))


def record_envelope(ctx, claim: str, source: str, evidence: str, build: str = "",
                    topic: str = "", supersedes: int = 0) -> dict:
    try:
        root = _need_root(ctx)
        build = build.strip() or client_version(_cfg(ctx)) or ""
        if not build:
            raise store.KbError("no client build found to stamp the fact with; pass build= "
                                "(the client version the fact was verified on)")
        fact, created, old = store.record(root, claim, source, evidence, build, topic,
                                          supersedes or None)
    except store.KbError as exc:
        return _err(str(exc))
    notes, related = [], []
    if not created:
        notes.append(f"An identical current fact exists (#{fact.id}); nothing was recorded.")
    if old is not None:
        notes.append(f"#{old.id} is now superseded by #{fact.id}.")
    else:
        try:
            related = [f.as_dict() for f in store.related(root, fact, RELATED_ROWS)]
        except store.KbError:
            related = []
    data = {"fact": fact.as_dict(), "created": created}
    nxt = None
    if related:
        data["related"] = related
        nxt = ("If a related fact says something different for this build, tell the user and "
               "supersede it: kb_record ... supersedes=<its id>.")
    return envelope(data, source=SOURCE, verified=fact.evidence, build=fact.build,
                    notes=notes, next_step=nxt)


def register(host):
    ctx = host.context

    @host.tool("kb_search", title="Search verified facts", description=(
        "Search Scryer's knowledge base of facts verified earlier that apply to every addon: API "
        "quirks, FrameXML behaviour, in-game test results. Each fact has its claim, source, the "
        "client build it was verified on and measured|source-read. query: words (all must match, "
        "else any); empty lists the newest facts and the topics. topic= and build= filter; "
        "history=true includes superseded and retired facts. The findings record that check_findings re-checks is not here."))
    def kb_search(query: str = "", topic: str = "", build: str = "", history: bool = False,
                  full: bool = False) -> dict:
        return search_envelope(ctx, query, topic, build, history, full)

    @host.tool("kb_record", read_only=False, title="Record a verified fact", description=(
        "Record one fact that applies to every addon, after a tool, a file:line or an in-game "
        "test verified it; never from memory. claim: one or two sentences. source: how it was "
        "verified (tool + arguments, file:line, in-game test). evidence: measured or source-read. "
        "build defaults to the installed client's build. topic: a short tag such as 'frames' or "
        "'secret values'. supersedes=<id> when it replaces a current fact. Addon-specific notes "
        "belong in that addon's patterns files instead."))
    def kb_record(claim: str, source: str, evidence: str, build: str = "", topic: str = "",
                  supersedes: int = 0) -> dict:
        return record_envelope(ctx, claim, source, evidence, build, topic, supersedes)


# --- CLI ----------------------------------------------------------------------


def add_cli(sub, ctx):
    p = sub.add_parser("kb", help="knowledge base: search, record, retire, export")
    s = p.add_subparsers(dest="kb_cmd", required=True)
    q = s.add_parser("search", help="search current facts (no words: newest first)")
    q.add_argument("query", nargs="*")
    q.add_argument("--topic", default="")
    q.add_argument("--build", default="")
    q.add_argument("--history", action="store_true", help="include superseded and retired facts")
    q.add_argument("--json", action="store_true")
    q = s.add_parser("record", help="record a verified fact")
    q.add_argument("claim")
    q.add_argument("--source", required=True, help="tool + arguments, file:line, or in-game test")
    q.add_argument("--evidence", required=True, choices=store.EVIDENCE)
    q.add_argument("--build", default="", help="default: the installed client's build")
    q.add_argument("--topic", default="")
    q.add_argument("--supersedes", type=int, default=0, metavar="ID")
    q = s.add_parser("show", help="one fact, current or not")
    q.add_argument("id", type=int)
    q = s.add_parser("retire", help="mark a wrong fact retired (it stays, hidden from search)")
    q.add_argument("id", type=int)
    q.add_argument("--reason", required=True)
    q = s.add_parser("export", help="write the kb as markdown")
    q.add_argument("-o", "--out", type=Path, help="file to write (default: stdout)")
    q.add_argument("--history", action="store_true", help="include superseded and retired facts")
    s.add_parser("stats", help="fact counts by topic and build")
    p.set_defaults(_handler=_cli)


def _print_fact(f: store.Fact) -> None:
    state = "" if f.current else f"  [{store._why_not_current(f)}]"
    topic = f" [{f.topic}]" if f.topic else ""
    print(f"#{f.id}{topic} {f.claim}{state}")
    print(f"    {f.evidence}, build {f.build}, {f.recorded}; source: {f.source}")


def _cli(args, ctx) -> int:
    try:
        return _run(args, ctx)
    except store.KbError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _run(args, ctx) -> int:
    root = _need_root(ctx)
    c = args.kb_cmd
    if c == "search":
        q = " ".join(args.query)
        if args.json:
            out = search_envelope(ctx, q, args.topic, args.build, args.history, full=True)
            sys.stdout.buffer.write(json.dumps(out, indent=1, ensure_ascii=False).encode("utf-8") + b"\n")
            return 0
        res = store.search(root, q, args.topic, args.build, args.history)
        if res is None:
            print(NO_KB)
            return 0
        for f in res[0]:
            _print_fact(f)
        print(f"{res[1]} fact(s)")
        return 0
    if c == "record":
        out = record_envelope(ctx, args.claim, args.source, args.evidence, args.build,
                              args.topic, args.supersedes)
        if "error" in out["data"]:
            raise store.KbError(out["data"]["error"])
        _print_fact(store.Fact(**{k: out["data"]["fact"].get(k) for k in store.COLUMNS}))
        for n in out.get("notes", []):
            print(f"note: {n}")
        for r in out["data"].get("related", []):
            print(f"related: #{r['id']} {r['claim']}")
        return 0
    if c == "show":
        f = store.get(root, args.id)
        if f is None:
            raise store.KbError(f"fact {args.id} does not exist")
        _print_fact(f)
        return 0
    if c == "retire":
        _print_fact(store.retire(root, args.id, args.reason))
        return 0
    if c == "export":
        text = store.export_markdown(root, history=args.history)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {args.out}")
        else:
            sys.stdout.buffer.write(text.encode("utf-8"))
        return 0
    if c == "stats":
        st = store.stats(root)
        if st is None:
            print(NO_KB)
            return 0
        print(f"{st['current']} current fact(s), {st['superseded_or_retired']} superseded or retired; "
              f"{store.path(root)}")
        for t, n in st["topics"].items():
            print(f"  {t or '(no topic)'}: {n}")
        for b, n in sorted(st["builds"].items(), key=lambda kv: _vkey(kv[0])):
            print(f"  build {b}: {n}")
        return 0
    return 2
