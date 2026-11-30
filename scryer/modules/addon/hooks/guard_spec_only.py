"""PreToolUse guard for the wow-test-writer subagent
(Write|Edit|MultiEdit|Bash|PowerShell).

Write/Edit/MultiEdit: allowed only under <project>/spec/. The project is
CLAUDE_PROJECT_DIR, else the hook's cwd (the addon folder Claude Code was
opened in).

Bash and PowerShell: allowed only for this list, one command per call (no ;
& | > < backticks, $( or newlines, so an allowed command cannot carry a
second one or redirect output into a source file):
  - running specs:  lua|lua5.1 <file under spec/> [args]   or  lua -v
                    busted [options] [paths under spec/]
  - tool checks:    which <name> | where <name> | Get-Command <name>
  - read-only git:  git status | diff | log | show  (no --output)
lua takes no options before the script (-e, -l and -i would run code that is
not a spec). busted takes only BUSTED_FLAGS and BUSTED_VALUE_OPTS (no -e,
--helper, --lpath, --cpath, --lua, --config-file, --run or --coverage, which
load or run code from elsewhere), and -o only with a built-in output handler.
API lookups are MCP tools, not Bash. Exit 2 blocks the call and tells Claude
why.

Known gap: busted/lua run the specs this agent wrote, and a spec could open
files or run commands itself; busted also reads a .busted file in the
project root, which this agent cannot write. The guard stops accidents and
code from outside spec/, not a determined agent.
"""
import json
import os
import re
import shlex
import sys

FORBIDDEN = re.compile(r"[;&|<>`\n\r]|\$\(")
LUA = {"lua", "lua.exe", "lua5.1", "lua5.1.exe"}
BUSTED = {"busted", "busted.bat", "busted.exe"}
GIT_READ = {"status", "diff", "log", "show"}
BUSTED_FLAGS = {"-v", "--verbose", "--version", "-l", "--list", "--shuffle", "--shuffle-files",
                "--shuffle-tests", "--sort", "--sort-files", "--sort-tests", "--suppress-pending",
                "--defer-print", "--keep-going", "--no-keep-going", "--no-recursive",
                "--no-auto-insulate", "--no-enable-sound"}
BUSTED_VALUE_OPTS = {"-t", "--tags", "--exclude-tags", "--filter", "--filter-out", "-p", "--pattern",
                     "--exclude-pattern", "--seed", "--repeat", "-o", "--output"}
BUSTED_OUTPUTS = {"utfTerminal", "plainTerminal", "TAP", "json", "gtest"}


def under_spec(path: str, project: str) -> bool:
    if not os.path.isabs(path):
        path = os.path.join(project, path)
    spec = os.path.normcase(os.path.realpath(os.path.join(project, "spec")))
    target = os.path.normcase(os.path.realpath(path))
    return target == spec or target.startswith(spec + os.sep)


def lua_allowed(argv: list[str], project: str):
    if len(argv) == 2 and argv[1] in ("-v", "--version"):
        return None
    if len(argv) < 2 or argv[1].startswith("-"):
        return "lua runs one spec file: lua spec/<name>.lua (no -e, -l, -i or other options)"
    if not argv[1].lower().endswith(".lua") or not under_spec(argv[1], project):
        return f"lua may run only a .lua file under spec/, not {argv[1]!r}"
    return None


def busted_allowed(argv: list[str], project: str):
    i = 1
    while i < len(argv):
        a = argv[i]
        opt, eq, val = a.partition("=")
        if a.startswith("-"):
            if opt in BUSTED_FLAGS and not eq:
                i += 1
                continue
            if opt in BUSTED_VALUE_OPTS:
                if not eq:
                    if i + 1 >= len(argv):
                        return f"busted {opt} needs a value"
                    val = argv[i + 1]
                    i += 1
                if opt in ("-o", "--output") and val not in BUSTED_OUTPUTS:
                    return f"busted {opt} takes a built-in handler ({', '.join(sorted(BUSTED_OUTPUTS))})"
                i += 1
                continue
            return f"busted option {opt!r} is not allowed (it can load or run code from outside spec/)"
        if not under_spec(a, project):
            return f"busted may run only paths under spec/, not {a!r}"
        i += 1
    return None


def block(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 2


def check_write(path: str, project: str) -> int:
    if under_spec(path, project):
        return 0
    return block(f"wow-test-writer may only write under {os.path.join(project, 'spec')}; blocked: {path}")


def bash_allowed(command: str, project: str | None = None):
    """None if allowed, else the reason it is blocked. Spec paths resolve
    against `project` (default: the current directory)."""
    project = project or os.getcwd()
    if FORBIDDEN.search(command):
        return "chaining, pipes, redirects and command substitution are not allowed; run one command per call"
    try:
        argv = shlex.split(command.replace("\\", "/"))
    except ValueError as e:
        return f"could not parse the command ({e})"
    if not argv:
        return "empty command"
    prog = os.path.basename(argv[0]).lower()
    if prog in LUA:
        return lua_allowed(argv, project)
    if prog in BUSTED:
        return busted_allowed(argv, project)
    if prog in ("which", "where", "where.exe", "get-command") and len(argv) == 2:
        return None
    if prog == "git" and len(argv) >= 2 and argv[1] in GIT_READ:
        if any(a.startswith("--output") for a in argv):
            return "git --output writes a file"
        return None
    return f"'{argv[0]}' is not on the wow-test-writer shell allowlist"


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    tool = data.get("tool_name") or ""
    tool_input = data.get("tool_input") or {}
    project = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    if tool in ("Bash", "PowerShell"):
        command = tool_input.get("command") or ""
        reason = bash_allowed(command, project)
        if reason is None:
            return 0
        return block(f"wow-test-writer {tool} blocked: {reason}. Allowed: lua spec/<file>.lua, busted "
                     "[options] [spec paths], lua -v, which/where/Get-Command, git status/diff/log/show; "
                     f"API lookups are the scryer MCP tools. Command: {command[:200]}")
    path = tool_input.get("file_path") or ""
    if not path:
        return 0
    return check_write(path, project)


if __name__ == "__main__":
    sys.exit(main())
