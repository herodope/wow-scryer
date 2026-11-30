"""Install (or update) Scryer's per-addon files in one of the user's addons.

Writes, all of it git-ignored by the addon template except AGENTS.md:

    .luacheckrc                 generated (luacheckrc.py)
    .claude/CLAUDE.md           managed block between <!-- scryer:begin/end -->
                                (rules pointer, addon facts, resolved paths,
                                commands); everything outside it is the user's,
                                including "## Intentional globals"
    .claude/settings.json       PostToolUse hook, additionalDirectories,
                                read-only allow rules, Edit deny rules; the
                                user's own keys are kept and the previous
                                install's entries replaced, not duplicated
    .claude/rules/wow-rules.md  templates/wow-rules.md, rewritten every install
    .claude/agents/*.md         templates/agents/*.md, rendered with this addon's paths
    AGENTS.md                   managed block for non-Claude agents, no machine paths
    .git/hooks/pre-commit       luacheck + scan before each commit (when the
                                addon is a git repo and has no other pre-commit hook)

Idempotent: a re-run replaces only what it manages. Never creates or edits a
root CLAUDE.md, and never registers an MCP server.

.claude/CLAUDE.md is loaded as instructions in every session, so the .toc
values it quotes (## Notes, ## Interface, file names) pass through
common.toc_text: one capped line inside a code span, with no backticks or
angle brackets. The folder name must match common.ADDON_DIR_RE. The MCP tool
installs only into the user's own folders (tool_target_error); the CLI
installs anywhere the user points it.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from scryer.modules.addon import common, luacheckrc

BEGIN, END = "<!-- scryer:begin -->", "<!-- scryer:end -->"
HOOK_SCRIPT = "post_edit.py"
HOOK_TIMEOUT = 60           # post_edit.py runs two checks of up to 20 s each
RULES_FILE = "wow-rules.md"
PRE_COMMIT_MARK = "Installed by Scryer"
MAX_FILES_LISTED = 40
GLOBALS_HEADING = re.compile(r"^## Intentional globals[ \t]*$", re.M | re.I)

# Read-only tools an addon session may call without a prompt, per module.
READ_ONLY_TOOLS = {
    "core": ("doctor", "modules"),
    "api": ("api_lookup", "api_search", "secret_check", "code_rules", "scan_addon"),
    "data": ("data_resolve", "data_query", "data_history", "data_schema"),
    "extract": ("extract_status", "patch_diff", "hotfix_diff"),
    "addon": ("addon_lint",),
    "kb": ("kb_search",),
}

# The names a session sees Scryer's tools under: registered as server `scryer`
# (claude mcp add), or the server `scryer` of the Claude Code plugin `scryer`.
# Allow rules and agent tool lists name both, so they match either install.
TOOL_PREFIXES = ("mcp__scryer__", "mcp__plugin_scryer_scryer__")
_AGENT_TOOL = re.compile(r"\bmcp__scryer__(\w+)")


def write_text(path: Path, text: str) -> bool:
    """Writes only when the content changed, so re-runs leave mtimes alone."""
    path = Path(path)
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return True


def read_json(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


# --- paths every rendered file uses -------------------------------------------


class Paths:
    def __init__(self, cfg, addon_dir: Path):
        self.addon = common.norm(addon_dir)
        self.python = common.norm(cfg.python)
        self.scryer = common.norm(common.REPO)
        self.hooks = common.norm(common.HOOKS)
        self.main = common.norm(common.REPO / "scryer" / "__main__.py")
        self.config = common.norm(cfg.path) if cfg.path else None
        ui = common.ui_source(cfg)
        self.ui_source = common.norm(ui) if ui else None
        ad = common.addons_dir(cfg)
        self.addons = common.norm(ad) if ad else None
        self.luacheck = common.norm(cfg.luacheck) if cfg.luacheck else None
        self.data_root = common.norm(cfg.data_root)

    @property
    def config_args(self) -> list[str]:
        return ["--config", self.config] if self.config else []

    def subs(self) -> dict:
        return {"{{ADDON_DIR}}": self.addon, "{{PYTHON}}": self.python, "{{SCRYER}}": self.scryer,
                "{{HOOKS}}": self.hooks,
                "{{UI_SOURCE}}": self.ui_source or "(none: run scryer api dump)",
                "{{CONFIG_ARGS}}": "".join(f' "{a}"' for a in self.config_args)}


def render(text: str, subs: dict) -> str:
    for k, v in subs.items():
        text = text.replace(k, v)
    return text


# --- .claude/CLAUDE.md --------------------------------------------------------


def managed_block(name: str, toc: Path, meta: dict, files: list[str], p: Paths, cfg) -> str:
    number, source = common.interface(cfg)
    shown = [f"  - `{common.toc_text(f, 120)}`" for f in files[:MAX_FILES_LISTED]]
    if len(files) > MAX_FILES_LISTED:
        shown.append(f"  - ... {len(files) - MAX_FILES_LISTED} more in the .toc")
    file_lines = "\n".join(shown) or "  - (none listed in the .toc yet)"
    sv = ", ".join(f"`{x}`" for x in common.saved_variables(meta)) or "(none)"
    notes = common.toc_text(meta.get("Notes"))
    purpose = f"`{notes}` (the .toc's ## Notes)" if notes else "(add ## Notes to the .toc)"
    toc_iface = meta.get("Interface")
    if toc_iface is None:
        toc_iface = "?"
    elif not re.fullmatch(r"[\d, ]{1,40}", toc_iface):
        toc_iface = "(not a number)"
    link = f" (junctioned as `{p.addons}/{name}`)" if p.addons else ""
    ui = f"`{p.ui_source}`" if p.ui_source else "(none: run `scryer api dump`)"
    lint = f'"{p.python}" "{p.main}"' + "".join(f' "{a}"' for a in p.config_args)
    lc = (f'"{p.luacheck}" --config .luacheckrc --codes --no-color .' if p.luacheck
          else "# luacheck is not configured (luacheck = '...' in scryer.toml)")
    grep = (f"\nGrep the UI source with the Grep tool on `{p.ui_source}/Interface/AddOns`.\n"
            if p.ui_source else "")
    return f"""{BEGIN}
<!-- Managed by Scryer (scryer addon install); regenerated on every install.
     Edit outside this block. -->
Shared rules and the feature workflow: `.claude/rules/wow-rules.md` (rendered
by Scryer on every install; loaded every session).

## Addon: {name}

- Purpose: {purpose}
- Interface: {toc_iface} (Scryer: {number}, {source})
- SavedVariables: {sv}
- Files (from `{common.toc_text(toc.name, 120)}`):
{file_lines}

## Paths

- Project: `{p.addon}`{link}
- Forever UI source: {ui}
- Scryer: `{p.scryer}`

## Tools and commands

The `scryer` MCP server: api_lookup, api_search, secret_check, code_rules,
scan_addon, data_resolve, data_query, data_schema, addon_lint.

```bash
{lint} addon lint "{p.addon}"   # luacheck + scan, as the hooks run them
{lc}
```
{grep}{END}
"""


def globals_span(text: str):
    m = GLOBALS_HEADING.search(text)
    if not m:
        return None
    nxt = re.compile(r"^#{1,2} ", re.M).search(text, m.end())
    return m.start(), nxt.start() if nxt else len(text)


def update_claude_md(addon_dir: Path, block: str, seed_globals: list[str]) -> bool:
    path = common.claude_md(addon_dir)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    if BEGIN in text and END in text:
        pre, rest = text.split(BEGIN, 1)
        text = pre + block.rstrip("\n") + rest.split(END, 1)[1]
    else:
        text = block + ("\n" + text if text.strip() else "")
    if not globals_span(text):
        items = "\n".join(f"- {g} (SavedVariables)" for g in seed_globals)
        text = (text.rstrip("\n") + "\n\n## Intentional globals\n\n"
                "<!-- One `- Name (reason)` per line. Read by the .luacheckrc generator; "
                "anything not listed here or in the .toc is a leak. -->\n"
                + (items + "\n" if items else ""))
    return write_text(path, text)


# --- AGENTS.md (root, shareable) ---------------------------------------------


def agents_block(name: str) -> str:
    return f"""{BEGIN}
<!-- Managed by Scryer (scryer addon install); regenerated on every install.
     Edit outside this block. -->
# Working on {name}

A World of Warcraft: Forever addon (client 1.60.x, Lua 5.1). On a machine
where Scryer installed it, the rules and feature workflow are in
`.claude/rules/wow-rules.md` and the paths and commands in `.claude/CLAUDE.md`
(both git-ignored). In short:

- Look up every WoW API with the `scryer` MCP tools (`api_lookup`,
  `secret_check`, `code_rules`) before writing it; never from memory.
- Resolve every game-data ID with `data_resolve`; never type one from memory.
- Lint before committing: `addon_lint`, or luacheck with `.luacheckrc` plus
  `scan_addon`. The git pre-commit hook runs both.
- Edit this project folder, never the copy in the client's AddOns folder.
{END}
"""


def update_agents_md(addon_dir: Path, name: str) -> bool:
    path = Path(addon_dir) / "AGENTS.md"
    block = agents_block(name)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    if BEGIN in text and END in text:
        pre, rest = text.split(BEGIN, 1)
        text = pre + block.rstrip("\n") + rest.split(END, 1)[1]
    else:
        text = block + ("\n" + text if text.strip() else "")
    return write_text(path, text)


# --- .claude/settings.json ----------------------------------------------------


def rule_path(p: str) -> str:
    """Absolute path in permission-rule form: Claude Code normalizes Windows
    paths to POSIX before matching (drive X: becomes /x) and '//' anchors at the
    filesystem root."""
    p = common.norm(p).rstrip("/")
    if len(p) > 1 and p[1] == ":":
        p = "/" + p[0].lower() + p[2:]
    return "/" + p


def allow_rules(p: Paths, active: set[str]) -> list[str]:
    lint = f'"{p.python}" "{p.main}"' + "".join(f' "{a}"' for a in p.config_args)
    rules = [f"Bash({lint} addon lint *)"]
    if p.luacheck:
        rules.append(f'Bash("{p.luacheck}" *)')
    # Claude Code on Windows can offer PowerShell as the only shell tool (measured
    # in claude -p with Git Bash installed); Bash(...) rules do not cover it.
    git_read = ["git diff *", "git diff", "git status *", "git status", "git log *", "git show *"]
    rules += [f"{shell}({c})" for shell in ("Bash", "PowerShell") for c in git_read]
    for module, tools in READ_ONLY_TOOLS.items():
        if module == "core" or module in active:
            rules += [f"{prefix}{t}" for prefix in TOOL_PREFIXES for t in tools]
    return rules


def deny_rules(p: Paths) -> list[str]:
    """Edit deny rules (Write/Edit/NotebookEdit and Bash redirects) for what an
    addon session must never change: the client AddOns folder (third-party
    addons, and this addon through its junction), Scryer, and its data_root
    (extracted builds, WTL, UI source, profiles, config)."""
    out = []
    for d in (p.addons, p.scryer, p.data_root):
        if d:
            r = f"Edit({rule_path(d)}/**)"
            if r not in out:
                out.append(r)
    return out


def is_our_hook(entry) -> bool:
    blob = json.dumps(entry)
    return HOOK_SCRIPT in blob and "scryer" in blob.lower()


def _replace(current: list, old: set, new: list) -> list:
    out = [x for x in current if x not in old]
    return out + [x for x in new if x not in out]


def update_settings(addon_dir: Path, p: Paths, prev: dict, active: set[str]) -> tuple[list, list, list]:
    path = Path(addon_dir) / ".claude" / "settings.json"
    s = read_json(path)
    perms = s.setdefault("permissions", {})
    dirs = [d for d in (p.ui_source, p.addons) if d]
    perms["additionalDirectories"] = _replace(perms.get("additionalDirectories", []),
                                              set(prev.get("managed_dirs", [])), dirs)
    allow = allow_rules(p, active)
    perms["allow"] = _replace(perms.get("allow", []), set(prev.get("managed_allow", [])), allow)
    deny = deny_rules(p)
    perms["deny"] = _replace(perms.get("deny", []), set(prev.get("managed_deny", [])), deny)
    hooks = s.setdefault("hooks", {})
    groups = [g for g in hooks.get("PostToolUse", []) if not is_our_hook(g)]
    groups.append({
        "matcher": "Edit|Write|MultiEdit",
        "hooks": [{
            "type": "command",
            "command": p.python,
            "args": [f"{p.hooks}/{HOOK_SCRIPT}", *p.config_args],
            "timeout": HOOK_TIMEOUT,
        }],
    })
    hooks["PostToolUse"] = groups
    write_text(path, json.dumps(s, indent=2) + "\n")
    return dirs, allow, deny


# --- rules, agents, git hook --------------------------------------------------


def render_rules(addon_dir: Path, p: Paths) -> None:
    """Rules files without paths frontmatter load every session with no import
    approval, which an @-import of a file outside the project needs (and a
    headless run cannot give)."""
    text = render((common.TEMPLATES / "wow-rules.md").read_text(encoding="utf-8"), p.subs())
    header = ("<!-- Rendered by Scryer (scryer addon install) from its templates/wow-rules.md;\n"
              "     rewritten on every install. Do not edit this copy. -->\n\n")
    write_text(Path(addon_dir) / ".claude" / "rules" / RULES_FILE, header + text)


def agent_tool_names(text: str) -> str:
    """Each mcp__scryer__<tool> on a frontmatter `tools:` line, under every
    name in TOOL_PREFIXES."""
    def expand(line: str) -> str:
        if not line.startswith("tools:"):
            return line
        return _AGENT_TOOL.sub(
            lambda m: ", ".join(f"{prefix}{m.group(1)}" for prefix in TOOL_PREFIXES), line)
    return "\n".join(expand(line) for line in text.split("\n"))


def render_agents(addon_dir: Path, p: Paths) -> list[str]:
    out = []
    for f in sorted((common.TEMPLATES / "agents").glob("*.md")):
        write_text(Path(addon_dir) / ".claude" / "agents" / f.name,
                   agent_tool_names(render(f.read_text(encoding="utf-8"), p.subs())))
        out.append(f.stem)
    return out


def install_pre_commit(addon_dir: Path, p: Paths) -> str:
    """Writes .git/hooks/pre-commit unless another tool's hook is there.
    Returns a status line."""
    git = Path(addon_dir) / ".git"
    if not git.is_dir():
        return "pre-commit hook: skipped, not a git repository (git init, then install again)"
    hook = git / "hooks" / "pre-commit"
    if hook.is_file() and PRE_COMMIT_MARK not in hook.read_text(encoding="utf-8", errors="replace"):
        return f"pre-commit hook: skipped, {common.norm(hook)} is another tool's hook"
    text = render((common.TEMPLATES / "pre-commit").read_text(encoding="utf-8"), p.subs())
    write_text(hook, text)
    os.chmod(hook, 0o755)
    hooks_path = common.run(["git", "-C", str(addon_dir), "config", "core.hooksPath"]).stdout.strip()
    if hooks_path:
        return (f"pre-commit hook: written, but core.hooksPath is {hooks_path}: git runs it only "
                "if the hooks there chain to the repository's own hook")
    return "pre-commit hook: installed"


# --- main ---------------------------------------------------------------------


def tool_target_error(cfg, addon_dir) -> str | None:
    """Why the addon_install tool must not install into addon_dir, or None.
    The tool installs only into the user's own folders: an addon already in
    the registry (at that path), or a direct child of projects_root. Anything
    else (a downloaded or third-party addon) the user installs from the CLI."""
    addon_dir = Path(os.path.realpath(addon_dir))
    hit = common.find_addon(cfg, addon_dir)
    if hit and common.same_path(os.path.realpath(hit[1]), addon_dir):
        return None
    root = cfg.projects_root
    if root is not None and common.same_path(addon_dir.parent, os.path.realpath(root)):
        return None
    where = f"directly under projects_root ({common.norm(root)})" if root else "under projects_root (not set)"
    return (f"addon_install installs only into a registered addon or a folder {where}; "
            f"{common.norm(addon_dir)} is neither. If it is the user's own addon, the user runs: "
            f'scryer addon install "{common.norm(addon_dir)}"')


def install(cfg, addon_dir, active: set[str] | None = None) -> dict:
    """Installs into addon_dir and records it in the registry. Returns what
    was written."""
    addon_dir = Path(os.path.realpath(addon_dir))
    if not addon_dir.is_dir():
        raise common.AddonError(f"{addon_dir} is not a folder")
    ad = common.addons_dir(cfg)
    if ad and common.same_path(addon_dir.parent, os.path.realpath(ad)):
        raise common.AddonError("give the project folder, not a folder inside the client AddOns directory")
    toc = common.find_toc(addon_dir)
    if toc is None:
        raise common.AddonError(f"no .toc in {addon_dir}")
    active = set(active) if active is not None else set(READ_ONLY_TOOLS)
    name = addon_dir.name
    if not common.ADDON_DIR_RE.match(name):
        raise common.AddonError(f"folder name {common.toc_text(name, 80)!r} has characters Scryer does not "
                                "render (letters, digits, _ ! . + - and spaces only)")
    meta, files = common.parse_toc(toc)
    reg = common.load_registry(cfg)
    prev = reg.get(name, {})
    if prev and not common.same_path(prev["path"], addon_dir):
        raise common.AddonError(f"an addon named {name} is already registered at {prev['path']}")
    p = Paths(cfg, addon_dir)

    update_claude_md(addon_dir, managed_block(name, toc, meta, files, p, cfg), common.saved_variables(meta))
    luacheckrc.write(addon_dir, cfg)      # after CLAUDE.md: it reads "## Intentional globals"
    dirs, allow, deny = update_settings(addon_dir, p, prev, active)
    render_rules(addon_dir, p)
    agents = render_agents(addon_dir, p)
    update_agents_md(addon_dir, name)
    hook = install_pre_commit(addon_dir, p)

    reg[name] = {"path": common.norm(addon_dir), "link": prev.get("link"),
                 "managed_dirs": dirs, "managed_allow": allow, "managed_deny": deny}
    common.save_registry(cfg, reg)
    notes = []
    dropped = [x for x in common.saved_variables_raw(meta) if not common.IDENT.match(x)]
    if dropped:
        notes.append("SavedVariables entries that are not Lua identifiers were left out of .luacheckrc "
                     "and .claude/CLAUDE.md: " + ", ".join(repr(common.toc_text(x, 60)) for x in dropped[:5]))
    if not p.ui_source:
        notes.append("no UI source tree: run scryer api dump (or clone the Gethe fallback)")
    if not p.luacheck:
        notes.append("luacheck is not configured: lint runs scan_addon only")
    return {"name": name, "path": common.norm(addon_dir), "agents": agents, "pre_commit": hook,
            "written": [".luacheckrc", ".claude/CLAUDE.md", ".claude/settings.json",
                        f".claude/rules/{RULES_FILE}", ".claude/agents/", "AGENTS.md"],
            "notes": notes}
