import tempfile
import textwrap
import unittest
from pathlib import Path

import scryer
from scryer.core import registry

V = scryer.__version__


def module(root: Path, name: str, *, status="active", requires=(), tools=(),
           long_running=False, code: str | None = None, version=V, extra="") -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "module.toml").write_text(textwrap.dedent(f"""\
        name = "{name}"
        version = "{version}"
        status = "{status}"
        requires = {list(requires)!r}
        tools = {list(tools)!r}
        long_running = {str(long_running).lower()}
        """).replace("'", '"') + extra, encoding="utf-8")
    if code is not None:
        (d / "__init__.py").write_text(textwrap.dedent(code), encoding="utf-8")
    return d


TOOL_CODE = """\
def register(host):
    @host.tool("{tool}", "test tool")
    def fn() -> dict:
        return {{}}
"""


class Discover(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.empty = self.root / "builtin"
        self.empty.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def discover(self, cfg=None, extra=None):
        return registry.discover(cfg or {}, (extra or self.root / "ext",), builtin_dir=self.empty)

    def test_elevated_loads_no_extra_modules(self):
        """scryer.toml and its extra_paths may be writable by other accounts:
        an administrator Scryer must not run their code."""
        from unittest import mock
        module(self.root / "ext", "planted", code="raise SystemExit('ran')")
        with mock.patch.object(registry, "is_elevated", return_value=True):
            reg = self.discover()
        self.assertNotIn("planted", reg.modules)
        self.assertTrue(any("administrator" in w for w in reg.warnings))
        with mock.patch.object(registry, "is_elevated", return_value=False):
            self.assertIn("planted", self.discover().modules)

    def test_builtin_sim_is_parked_and_long_running(self):
        reg = registry.discover()
        sim = reg.modules["sim"]
        self.assertEqual(sim.state, "parked")
        self.assertTrue(sim.spec.long_running)
        self.assertEqual(sim.spec.tools, ())
        self.assertNotIn(sim.spec, reg.active())

    def test_parked_ignores_config_enable(self):
        module(self.root / "ext", "later", status="parked")
        reg = self.discover({"later": True})
        self.assertEqual(reg.modules["later"].state, "parked")

    def test_parked_module_may_not_declare_tools(self):
        module(self.root / "ext", "later", status="parked", tools=["x"])
        reg = self.discover()
        self.assertEqual(len(reg.invalid), 1)
        self.assertIn("parked", reg.invalid[0].reason)

    def test_disabled_and_blocked(self):
        module(self.root / "ext", "base")
        module(self.root / "ext", "user", requires=["base"])
        module(self.root / "ext", "user2", requires=["user"])
        reg = self.discover({"base": False})
        self.assertEqual(reg.modules["base"].state, "disabled")
        self.assertEqual(reg.modules["user"].state, "blocked")
        self.assertEqual(reg.modules["user2"].state, "blocked")
        self.assertIn("'base'", reg.modules["user"].reason)

    def test_unknown_requirement_and_cycle(self):
        module(self.root / "ext", "a", requires=["b"])
        module(self.root / "ext", "b", requires=["a"])
        module(self.root / "ext", "c", requires=["ghost"])
        reg = self.discover()
        self.assertEqual(reg.modules["a"].state, "blocked")
        self.assertEqual(reg.modules["b"].state, "blocked")
        self.assertIn("unknown module 'ghost'", reg.modules["c"].reason)

    def test_version_mismatch_is_invalid(self):
        module(self.root / "ext", "old", version="0.0.0-old")
        reg = self.discover()
        self.assertEqual(reg.modules["old"].state, "invalid")

    def test_extra_path_may_be_a_module_folder(self):
        d = module(self.root / "ext", "solo")
        reg = registry.discover({}, (d,), builtin_dir=self.empty)
        self.assertEqual(reg.modules["solo"].state, "active")

    def test_bad_manifests(self):
        ext = self.root / "ext"
        module(ext, "named", extra='colour = "blue"\n')
        bad = ext / "broken"
        bad.mkdir()
        (bad / "module.toml").write_text("name = ", encoding="utf-8")
        wrong = ext / "folder"
        wrong.mkdir()
        (wrong / "module.toml").write_text(
            f'name = "other"\nversion = "{V}"\nstatus = "active"\n', encoding="utf-8")
        reg = self.discover()
        self.assertEqual(len(reg.invalid), 3)
        self.assertEqual(reg.modules, {})

    def test_instructions(self):
        module(self.root / "ext", "told", extra='instructions = "  Call told_tool first.  "\n')
        module(self.root / "ext", "silent")
        module(self.root / "ext", "badtext", extra="instructions = 3\n")
        reg = self.discover()
        self.assertEqual(reg.modules["told"].spec.instructions, "Call told_tool first.")
        self.assertEqual(reg.modules["silent"].spec.instructions, "")
        self.assertIn("'instructions' must be a string", reg.invalid[0].reason)

    def test_utf8_bom_manifest(self):
        d = self.root / "ext" / "bom"
        d.mkdir(parents=True)
        (d / "module.toml").write_bytes(
            b"\xef\xbb\xbf" + f'name = "bom"\nversion = "{V}"\nstatus = "active"\n'.encode())
        self.assertEqual(self.discover().modules["bom"].state, "active")

    def test_duplicate_name(self):
        module(self.root / "ext", "dup")
        module(self.root / "ext2", "dup")
        reg = registry.discover({}, (self.root / "ext", self.root / "ext2"), builtin_dir=self.empty)
        self.assertEqual(reg.modules["dup"].state, "active")
        self.assertEqual([m.reason.split(";")[0] for m in reg.invalid], ["duplicate module name"])

    def test_unknown_module_in_config_warns(self):
        reg = self.discover({"nope": True})
        self.assertTrue(any("nope" in w for w in reg.warnings))


class CollectTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.empty = self.root / "builtin"
        self.empty.mkdir()
        self.ext = self.root / "ext"

    def tearDown(self):
        self.tmp.cleanup()

    def test_tools_registered(self):
        module(self.ext, "good", tools=["good_tool"], code=TOOL_CODE.format(tool="good_tool"))
        reg = registry.discover({}, (self.ext,), builtin_dir=self.empty)
        tools = registry.collect_tools(reg)
        self.assertEqual([t.name for t in tools], ["good_tool"])
        self.assertTrue(tools[0].read_only)

    def test_manifest_mismatch_invalidates_and_blocks_dependants(self):
        module(self.ext, "liar", tools=["declared"], code=TOOL_CODE.format(tool="other"))
        module(self.ext, "dep", requires=["liar"], code="def register(host):\n    pass\n")
        reg = registry.discover({}, (self.ext,), builtin_dir=self.empty)
        self.assertEqual(registry.collect_tools(reg), [])
        self.assertEqual(reg.modules["liar"].state, "invalid")
        self.assertEqual(reg.modules["dep"].state, "blocked")

    def test_broken_code_and_missing_register(self):
        module(self.ext, "boom", code="raise RuntimeError('nope')\n")
        module(self.ext, "noreg", code="x = 1\n")
        module(self.ext, "nocode")
        reg = registry.discover({}, (self.ext,), builtin_dir=self.empty)
        registry.collect_tools(reg)
        for name in ("boom", "noreg", "nocode"):
            self.assertEqual(reg.modules[name].state, "invalid", name)

    def test_tool_name_clash(self):
        module(self.ext, "first", tools=["same"], code=TOOL_CODE.format(tool="same"))
        module(self.ext, "second", tools=["same"], code=TOOL_CODE.format(tool="same"))
        reg = registry.discover({}, (self.ext,), builtin_dir=self.empty)
        tools = registry.collect_tools(reg)
        self.assertEqual([(t.module, t.name) for t in tools], [("first", "same")])
        self.assertEqual(reg.modules["second"].state, "invalid")


if __name__ == "__main__":
    unittest.main()


class ElevatedCli(unittest.TestCase):
    """As administrator, only `version` and `hotfix session-copy` run unless
    --allow-elevated is given: other commands start programs scryer.toml names."""

    def ok(self, argv, elevated=True):
        from unittest import mock
        from scryer.core import cli, context
        args = cli._parser(context.load(None)).parse_args(argv)
        with mock.patch.object(registry, "is_elevated", return_value=elevated):
            return cli._elevated_ok(args)

    def test_refused_and_allowed(self):
        self.assertFalse(self.ok(["doctor"]))
        self.assertFalse(self.ok(["hotfix", "status"]))
        self.assertTrue(self.ok(["--allow-elevated", "doctor"]))
        self.assertTrue(self.ok(["version"]))
        self.assertTrue(self.ok(["hotfix", "session-copy", "install"]))
        self.assertTrue(self.ok(["doctor"], elevated=False))
