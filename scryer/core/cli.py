"""The `scryer` command.

    scryer doctor [--json]     health and version-mismatch report
    scryer modules [--json]    module states and what each needs
    scryer serve               run the MCP server on stdio
    scryer version
    scryer <module> ...        commands of an active module (scryer api -h)

`--config PATH` (or SCRYER_CONFIG) picks the config file; see scryer.core.config.
A module adds commands by defining add_cli(subparsers, ctx) next to
register(host); each parser it adds sets `_handler(args, ctx) -> exit code`.
A top-level command added without help= is hidden from the usage line and -h.

An elevated (administrator) Scryer runs only `version` and
`hotfix session-copy`, unless `--allow-elevated` is given: other commands
start programs that scryer.toml names (python, luacheck) or that are found by
search (git), and scryer.toml may be writable by other accounts. A flag, not
an environment variable, because the user's unelevated processes can set
the environment an elevated terminal inherits, but not the command line the
administrator types.

With scryer.toml `hotfix_auto_capture = true`, every command except those in
NO_AUTO_CAPTURE first runs the hotfix cache capture and prints a notice about
new hotfix data to stderr, once.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import scryer

# serve captures per tool call; hotfix and sync capture explicitly.
NO_AUTO_CAPTURE = {"serve", "version", "hotfix", "sync", "patchday"}


def _auto_capture(args, ctx) -> None:
    if args.cmd in NO_AUTO_CAPTURE or ctx.config_error:
        return
    from scryer.core.server import hotfix_capture_on
    if not hotfix_capture_on(ctx):
        return
    from scryer.modules.extract import capture
    notice = capture.auto(ctx.config)
    if notice:
        print(f"scryer: {capture.notice_line(notice)}\n"
              "scryer: full report: run `scryer sync --hotfixes` (WTL running; WoW closed, or open "
              "with `scryer hotfix session-copy install` done once), "
              "then ask for hotfix_diff since=<today's date>.", file=sys.stderr)


def _parser(ctx=None) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scryer", description="Scryer: WoW Forever tools for Claude.")
    p.add_argument("--config", type=Path, help="scryer.toml to use")
    p.add_argument("--allow-elevated", action="store_true",
                   help="run a command other than `hotfix session-copy` as administrator (see "
                        "docs/modules/extract.md, Security of the session copy)")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor", help="health and version-mismatch report")
    d.add_argument("--json", action="store_true")
    m = sub.add_parser("modules", help="list modules and their state")
    m.add_argument("--json", action="store_true")
    sub.add_parser("serve", help="run the MCP server on stdio")
    sub.add_parser("version", help="print the version")
    if ctx is not None:
        _module_commands(sub, ctx)
    # A command added without help= is an alias: it runs, but the usage line and
    # `scryer -h` leave it out.
    sub.metavar = "{" + ",".join(a.dest for a in sub._choices_actions) + "}"
    return p


def _module_commands(sub, ctx) -> None:
    from scryer.core import registry
    for spec in ctx.registry.active():
        try:
            mod = registry.import_module_code(spec)
        except Exception as exc:  # noqa: BLE001 - doctor reports broken modules
            print(f"scryer: module {spec.name} failed to load: {exc}", file=sys.stderr)
            continue
        add = getattr(mod, "add_cli", None)
        if callable(add):
            add(sub, ctx)


def _elevated_ok(args) -> bool:
    from scryer.core.registry import is_elevated
    if args.allow_elevated or args.cmd == "version":
        return True
    if args.cmd == "hotfix" and getattr(args, "hotfix_cmd", None) == "session-copy":
        return True
    return not is_elevated()


def _config_arg(argv) -> Path | None:
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", type=Path)
    known, _ = pre.parse_known_args(argv)
    return known.config


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    from scryer.core import context
    ctx = context.load(_config_arg(argv))
    args = _parser(ctx).parse_args(argv)
    if not _elevated_ok(args):
        print("scryer: this terminal runs as administrator. Run Scryer from a normal terminal: as "
              "administrator it would start programs that scryer.toml names, and other accounts may "
              "be able to change that file. Only `scryer hotfix session-copy install|uninstall|status` "
              "is meant to run elevated. To run this command elevated anyway, add --allow-elevated.",
              file=sys.stderr)
        return 2
    if args.cmd == "version":
        print(scryer.__version__)
        return 0
    if args.cmd == "serve":
        from scryer.core import server
        return server.serve(args.config)
    _auto_capture(args, ctx)
    handler = getattr(args, "_handler", None)
    if handler is not None:
        return handler(args, ctx)
    if args.cmd == "doctor":
        from scryer.core import doctor
        report = doctor.run(ctx)
        print(json.dumps(report.as_dict(), indent=2) if args.json else doctor.render(report))
        return 1 if report.worst == "fail" else 0
    if args.cmd == "modules":
        from scryer.core.server import module_listing
        rows = module_listing(ctx)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for r in rows:
                print(f"{r['name']:<10} {r['state']:<9} {r['reason'] or ''}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
