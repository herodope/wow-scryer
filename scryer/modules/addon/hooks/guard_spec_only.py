"""PreToolUse guard for the wow-test-writer subagent
(Write|Edit|MultiEdit|Bash|PowerShell).

Write/Edit/MultiEdit: allowed only under <project>/spec/. The project is
CLAUDE_PROJECT_DIR, else the hook's cwd (the addon folder Claude Code was
opened in).

Bash and PowerShell: allowed only for this list, one command per call (no ;
& | > < backticks, $( or newlines, so an allowed command cannot carry a
second one or redirect output into a source file):
  - running specs:  busted ... | lua5.1 ... | lua ...
  - tool checks:    which <name> | where <name> | Get-Command <name>
  - read-only git:  git status | diff | log | show  (no --output)
API lookups are MCP tools, not Bash. Exit 2 blocks the call and tells Claude
why.

Known gap: busted/lua run the specs this agent wrote, and a spec could open
files itself. The guard stops accidents, not a determined agent.
"""
import json
import os
import re
import shlex
import sys

FORBIDDEN = re.compile(r"[;&|<>`\n\r]|\$\(")
RUNNERS = {"busted", "busted.bat", "busted.exe", "lua", "lua.exe", "lua5.1", "lua5.1.exe"}
GIT_READ = {"status", "diff", "log", "show"}


def block(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 2


def check_write(path: str, project: str) -> int:
    if not os.path.isabs(path):
        path = os.path.join(project, path)
    spec = os.path.normcase(os.path.realpath(os.path.join(project, "spec")))
    target = os.path.normcase(os.path.realpath(path))
    if target == spec or target.startswith(spec + os.sep):
        return 0
    return block(f"wow-test-writer may only write under {os.path.join(project, 'spec')}; blocked: {path}")


def bash_allowed(command: str):
    """None if allowed, else the reason it is blocked."""
    if FORBIDDEN.search(command):
        return "chaining, pipes, redirects and command substitution are not allowed; run one command per call"
    try:
        argv = shlex.split(command.replace("\\", "/"))
    except ValueError as e:
        return f"could not parse the command ({e})"
    if not argv:
        return "empty command"
    prog = os.path.basename(argv[0]).lower()
    if prog in RUNNERS:
        return None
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
        reason = bash_allowed(command)
        if reason is None:
            return 0
        return block(f"wow-test-writer {tool} blocked: {reason}. Allowed: busted/lua spec runs "
                     "(also <runner> --version), which/where/Get-Command, git status/diff/log/show; "
                     f"API lookups are the scryer MCP tools. Command: {command[:200]}")
    path = tool_input.get("file_path") or ""
    if not path:
        return 0
    return check_write(path, project)


if __name__ == "__main__":
    sys.exit(main())
