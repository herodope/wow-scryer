"""The Claude Code plugin, the Claude Desktop extension and the skills."""
from __future__ import annotations

import importlib.util
import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

import scryer
from scryer.core import doctor, registry

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / ".claude-plugin" / "plugin.json"
MARKET = REPO / ".claude-plugin" / "marketplace.json"
MCPB = REPO / "packaging" / "mcpb" / "manifest.json"


def load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def load_build():
    spec = importlib.util.spec_from_file_location("scryer_build", REPO / "packaging" / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def module_names() -> set[str]:
    return {st.name for st in registry.discover({}, ()).all()
            if st.spec is not None and st.spec.tools and st.state != "parked"}


class TestPlugin(unittest.TestCase):
    def test_one_version_string(self):
        self.assertEqual(load_json(PLUGIN)["version"], scryer.__version__)
        self.assertEqual(load_json(MCPB)["version"], scryer.__version__)
        entries = load_json(MARKET)["plugins"]
        self.assertEqual([e["name"] for e in entries], [load_json(PLUGIN)["name"]])
        self.assertEqual(entries[0]["version"], scryer.__version__)
        self.assertEqual(entries[0]["source"], "./")

    def test_server_launches_this_checkout(self):
        server = load_json(PLUGIN)["mcpServers"]["scryer"]
        self.assertEqual(server["args"], ["${CLAUDE_PLUGIN_ROOT}/scryer/__main__.py", "serve"])
        used = set(re.findall(r"\$\{user_config\.(\w+)\}", json.dumps(server)))
        self.assertEqual(used, set(load_json(PLUGIN)["userConfig"]))

    def test_tool_prefix_matches_addon_install(self):
        from scryer.modules.addon import install
        name = load_json(PLUGIN)["name"]
        server = next(iter(load_json(PLUGIN)["mcpServers"]))
        self.assertIn(f"mcp__plugin_{name}_{server}__", install.TOOL_PREFIXES)
        self.assertIn(f"mcp__{server}__", install.TOOL_PREFIXES)

    def test_skills_match_modules(self):
        declared = set()
        for st in registry.discover({}, ()).all():
            if st.spec is not None:
                declared.update(st.spec.skills)
        dirs = {p.parent.name for p in (REPO / "skills").glob("*/SKILL.md")}
        self.assertEqual(declared, dirs)
        for d in dirs:
            head = (REPO / "skills" / d / "SKILL.md").read_text(encoding="utf-8").split("\n")[:3]
            self.assertIn(f"name: {d}", head)


class TestDesktopExtension(unittest.TestCase):
    def test_manifest_options(self):
        m = load_json(MCPB)
        cfg = m["server"]["mcp_config"]
        used = set(re.findall(r"\$\{user_config\.(\w+)\}", json.dumps(cfg)))
        self.assertEqual(used, set(m["user_config"]))
        toggles = {k[len("SCRYER_MODULE_"):].lower() for k in cfg["env"]
                   if k.startswith("SCRYER_MODULE_")}
        self.assertEqual(toggles, module_names())
        self.assertEqual(m["compatibility"]["platforms"], ["win32"])
        for key, opt in m["user_config"].items():
            if opt["type"] in ("file", "directory"):
                self.assertNotIn("default", opt, f"{key}: an optional path has no default")

    def test_bundle(self):
        build = load_build()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            bundle = build.build_mcpb(out)
            skills = build.build_skills(out)
            with zipfile.ZipFile(bundle) as z:
                names = set(z.namelist())
                m = json.loads(z.read("manifest.json"))
            self.assertIn("scryer/__main__.py", names)
            self.assertIn("scryer/modules/api/data/api.db", names)
            self.assertIn("builds.json", names)
            self.assertFalse([n for n in names if n.startswith((".claude", "tests/", ".git"))])
            self.assertEqual(m["server"]["entry_point"], "scryer/__main__.py")
            from scryer.core import server
            cfg = out / "scryer.toml"        # built-in modules only, whatever this machine loads
            cfg.write_text("", encoding="utf-8")
            srv, _ = server.build(cfg)
            tools = {t["name"] for t in m["tools"]}
            import anyio
            registered = {t.name for t in anyio.run(srv.list_tools)}
            self.assertLessEqual(registered, tools)
            self.assertEqual(len(tools), len(m["tools"]))
            for s in skills:
                with zipfile.ZipFile(s) as z:
                    folder = s.stem
                    text = z.read(f"{folder}/SKILL.md").decode("utf-8")
                self.assertIn(f"\nname: {folder}\n", text)


class TestSkillZips(unittest.TestCase):
    def test_only_tracked_files(self):
        build = load_build()
        probe = REPO / "skills" / "api" / "zz-untracked-probe.md"
        probe.write_text("local notes\n", encoding="utf-8")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                zips = {p.stem: p for p in build.build_skills(Path(tmp))}
                with zipfile.ZipFile(zips["scryer-api"]) as z:
                    names = z.namelist()
        finally:
            probe.unlink()
        self.assertIn("scryer-api/SKILL.md", names)
        self.assertNotIn("scryer-api/zz-untracked-probe.md", names)


class TestReproducible(unittest.TestCase):
    def test_same_files_same_bytes(self):
        build = load_build()
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            for d in (a, b):
                d.mkdir()
            for x, y in zip(build.build_skills(a), build.build_skills(b)):
                self.assertEqual(x.read_bytes(), y.read_bytes(), x.name)


class TestInstallStatus(unittest.TestCase):
    """The report on what Claude Desktop and Claude Code run, against fake install folders."""

    def setUp(self):
        self.build = load_build()
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.out, self.claude, self.home = root / "dist", root / "Claude", root / "home"
        for d in (self.out, self.claude, self.home):
            d.mkdir()
        self.zips = self.build.build_skills(self.out)
        self.bundle = self.out / "fake.mcpb"
        self.bundle.write_bytes(b"bundle")

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, digest: str):
        rec = {"extensions": {"local.mcpb.x.scryer": {
            "version": "0.0.1", "hash": digest, "manifest": {"name": "scryer"}}}}
        (self.claude / "extensions-installations.json").write_text(json.dumps(rec), encoding="utf-8")

    def sync(self, zip_path: Path) -> Path:
        d = self.claude / "rpm" / "a" / "b" / "plugin_x" / "skills" / zip_path.stem
        d.mkdir(parents=True)
        for name, data in self.build.zip_files(zip_path).items():
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_bytes(data)
        return d

    def test_extension(self):
        self.assertEqual(self.build.extension_status(self.bundle, self.claude),
                         ("Claude Desktop not found", False))
        self.install(self.build.sha256(self.bundle))
        self.assertFalse(self.build.extension_status(self.bundle, self.claude)[1])
        self.install("0" * 64)
        self.assertTrue(self.build.extension_status(self.bundle, self.claude)[1])

    def test_extension_manifest_in_folder(self):
        """A record without a manifest: the name comes from the unpacked folder."""
        rec = {"extensions": {"local.mcpb.x.scryer": {"hash": self.build.sha256(self.bundle)}}}
        (self.claude / "extensions-installations.json").write_text(json.dumps(rec), encoding="utf-8")
        self.assertEqual(self.build.extension_status(self.bundle, self.claude)[0], "not installed")
        folder = self.claude / "Claude Extensions" / "local.mcpb.x.scryer"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text('{"name": "scryer", "version": "0.0.1"}',
                                              encoding="utf-8")
        self.assertEqual(self.build.extension_status(self.bundle, self.claude),
                         ("current (0.0.1)", False))

    def test_skills(self):
        first, rest = self.zips[0], self.zips[1:]
        d = self.sync(first)
        rows = {name: upload for name, _, upload in self.build.skill_status(self.zips, self.claude)}
        self.assertFalse(rows[first.stem])
        for z in rest:
            self.assertTrue(rows[z.stem], "never uploaded")
        (d / "SKILL.md").write_text("older text\n", encoding="utf-8")
        rows = {name: upload for name, _, upload in self.build.skill_status(self.zips, self.claude)}
        self.assertTrue(rows[first.stem])

    def test_code(self):
        self.assertIn("no marketplaces", self.build.code_status(self.home))
        plugins = self.home / ".claude" / "plugins"
        plugins.mkdir(parents=True)
        rec = {"wow-scryer": {"installLocation": str(REPO)}}
        (plugins / "known_marketplaces.json").write_text(json.dumps(rec), encoding="utf-8")
        self.assertIn("from this clone", self.build.code_status(self.home))
        rec["wow-scryer"]["installLocation"] = str(self.home)
        (plugins / "known_marketplaces.json").write_text(json.dumps(rec), encoding="utf-8")
        self.assertIn("cache copy", self.build.code_status(self.home))


class TestInstallKind(unittest.TestCase):
    def test_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / ".claude" / "plugins" / "cache" / "wow-scryer" / "scryer" / "0.0.1"
            cache.mkdir(parents=True)
            self.assertEqual(doctor.install_kind(cache), "plugin-cache")
            bundle = root / "ext"
            bundle.mkdir()
            (bundle / "manifest.json").write_text("{}", encoding="utf-8")
            self.assertEqual(doctor.install_kind(bundle), "bundle")
            (root / "plain").mkdir()
            self.assertEqual(doctor.install_kind(root / "plain"), "copy")
        self.assertEqual(doctor.install_kind(REPO), "clone")


if __name__ == "__main__":
    unittest.main()
