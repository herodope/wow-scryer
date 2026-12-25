import tempfile
import unittest
from pathlib import Path

from scryer.core import config


def write(folder: Path, text: str) -> Path:
    p = folder / config.CONFIG_NAME
    p.write_text(text, encoding="utf-8")
    return p


class FindConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_explicit_env_wins(self):
        p = write(self.root, "")
        found, how = config.find_config({config.CONFIG_ENV: str(p),
                                         "LOCALAPPDATA": str(self.root / "nope")})
        self.assertEqual(found, p)
        self.assertEqual(how, config.CONFIG_ENV)

    def test_explicit_env_missing_file_is_an_error(self):
        with self.assertRaises(config.ConfigError):
            config.find_config({config.CONFIG_ENV: str(self.root / "missing.toml")})

    def test_data_root_env_then_default(self):
        dr = self.root / "dr"
        dr.mkdir()
        p = write(dr, "")
        env = {config.DATA_ROOT_ENV: str(dr), "LOCALAPPDATA": str(self.root)}
        self.assertEqual(config.find_config(env)[0], p)

        local = self.root / "scryer"
        local.mkdir()
        p2 = write(local, "")
        self.assertEqual(config.find_config({"LOCALAPPDATA": str(self.root)})[0], p2)

    def test_none_found(self):
        found, how = config.find_config({"LOCALAPPDATA": str(self.root)})
        self.assertIsNone(found)
        self.assertIn("no scryer.toml", how)


class Load(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_without_file(self):
        cfg = config.load(env={"LOCALAPPDATA": str(self.root)})
        self.assertIsNone(cfg.path)
        self.assertEqual(cfg.data_root, self.root / "scryer")
        self.assertEqual(cfg.wtl_url, config.DEFAULT_WTL_URL)
        self.assertEqual(cfg.profile, config.DEFAULT_PROFILE)
        self.assertIsNone(cfg.client)
        self.assertEqual(dict(cfg.modules), {})

    def test_data_root_defaults_to_config_folder(self):
        p = write(self.root, "profile = 'mine'\n")
        cfg = config.load(p, env={})
        self.assertEqual(cfg.data_root, self.root.resolve())
        self.assertEqual(cfg.profile, "mine")

    def test_data_root_env_wins_over_the_file(self):
        chosen, other = self.root / "chosen", self.root / "other"
        chosen.mkdir()
        p = write(chosen, f"data_root = '{other}'\n")
        env = {config.DATA_ROOT_ENV: str(chosen), "LOCALAPPDATA": str(self.root / "nope")}
        self.assertEqual(config.load(env=env).data_root, chosen)             # found through the env var
        self.assertEqual(config.load(p, env=env).data_root, chosen)          # file given explicitly
        self.assertEqual(config.load(p, env={}).data_root, other)            # no env var: the file's key
        self.assertEqual(config.load(p, env={config.DATA_ROOT_ENV: "${user_config.data_root}"}).data_root,
                         other)                                               # unsubstituted placeholder

    def test_full_file(self):
        data = self.root / "data" / "scryer"
        client = self.root / "Games" / "World of Warcraft" / "_forever_"
        p = write(self.root, (
            f"data_root = '{data}'\n"
            f"client = '{client}'\n"
            "findings = 'notes/state-log.md'\n"
            "wtl_url = 'http://localhost:5080/'\n"
            "interface = 16001\n"
            "[modules]\n"
            "kb = false\n"
            "extra_paths = ['ext']\n"))
        cfg = config.load(p, env={})
        self.assertEqual(cfg.data_root, data)
        self.assertEqual(cfg.client, client)
        self.assertEqual(cfg.findings, self.root.resolve() / "notes" / "state-log.md")
        self.assertEqual(cfg.wtl_url, "http://localhost:5080")
        self.assertEqual(cfg.interface, 16001)
        self.assertEqual(dict(cfg.modules), {"kb": False})
        self.assertEqual(cfg.extra_paths, (self.root.resolve() / "ext",))
        self.assertEqual(cfg.warnings, ())

    def test_environment_variables_expand(self):
        import os
        os.environ["SCRYER_TEST_BASE"] = str(self.root)
        try:
            cfg = config.load(write(self.root, "findings = '%SCRYER_TEST_BASE%\\dm'\n"), env={})
        finally:
            del os.environ["SCRYER_TEST_BASE"]
        self.assertEqual(cfg.findings, self.root / "dm")

    def test_unknown_key_is_a_warning(self):
        cfg = config.load(write(self.root, "colour = 'blue'\n"), env={})
        self.assertEqual(cfg.warnings, ("unknown key 'colour'",))

    def test_wrong_types_are_errors(self):
        for text in ("interface = '16001'\n", "interface = true\n", "client = 3\n",
                     "[modules]\nkb = 'off'\n", "[modules]\nextra_paths = 'x'\n",
                     "modules = 1\n", "wtl_url = ''\n"):
            with self.subTest(text=text), self.assertRaises(config.ConfigError):
                config.load(write(self.root, text), env={})

    def test_example_file_loads_without_warnings(self):
        example = Path(__file__).resolve().parent.parent / "scryer.example.toml"
        cfg = config.load(example, env={})
        self.assertEqual(cfg.warnings, ())
        self.assertIsNone(cfg.client)   # auto-detected unless set

    def test_utf8_bom_is_accepted(self):
        p = self.root / config.CONFIG_NAME
        p.write_bytes(b"\xef\xbb\xbfprofile = 'bom'\n")
        self.assertEqual(config.load(p, env={}).profile, "bom")

    def test_launcher_environment_wins_over_file(self):
        client = self.root / "Elsewhere" / "_forever_"
        p = write(self.root, "client = 'file'\n[modules]\nkb = true\naddon = true\n")
        cfg = config.load(p, env={"SCRYER_CLIENT": str(client), "SCRYER_MODULE_KB": "false",
                                  "SCRYER_MODULE_DATA": "True", "SCRYER_MODULE_API": "maybe"})
        self.assertEqual(cfg.client, client)
        self.assertEqual(dict(cfg.modules), {"kb": False, "addon": True, "data": True})
        self.assertEqual(cfg.modules_from_env, {"kb", "data"})
        from scryer.core import registry
        reg = registry.discover(cfg.modules, from_env=cfg.modules_from_env)
        self.assertIn("SCRYER_MODULE_KB", reg.modules["kb"].reason)
        reg = registry.discover({"kb": False})
        self.assertIn("scryer.toml", reg.modules["kb"].reason)
        self.assertEqual(len(cfg.warnings), 1)
        self.assertIn("SCRYER_MODULE_API", cfg.warnings[0])

    def test_blank_and_placeholder_launcher_values_are_unset(self):
        p = write(self.root, "client = 'file'\n")
        for v in ("", "  ", "${user_config.client}"):
            with self.subTest(v=v):
                cfg = config.load(p, env={"SCRYER_CLIENT": v, "SCRYER_MODULE_KB": v})
                self.assertEqual(cfg.client, self.root.resolve() / "file")
                self.assertEqual(dict(cfg.modules), {})
                self.assertEqual(cfg.warnings, ())
        found, how = config.find_config({"SCRYER_CONFIG": "${user_config.config}",
                                         "SCRYER_DATA_ROOT": "${user_config.data_root}",
                                         "LOCALAPPDATA": str(self.root / "none")})
        self.assertIsNone(found)
        self.assertNotIn("user_config", how)

    def test_bad_toml_mentions_quoting(self):
        with self.assertRaises(config.ConfigError) as cm:
            config.load(write(self.root, 'client = "share\\Games"\n'), env={})
        self.assertIn("single quotes", str(cm.exception))


class LogsCache(unittest.TestCase):
    def test_logs_cache_mb(self):
        self.assertEqual(config.from_dict({}, env={}).logs_cache_mb, config.DEFAULT_LOGS_CACHE_MB)
        self.assertEqual(config.from_dict({"logs_cache_mb": 0}, env={}).logs_cache_mb, 0)
        for bad in (-1, True, "200", 1.5):
            with self.subTest(bad), self.assertRaises(config.ConfigError):
                config.from_dict({"logs_cache_mb": bad}, env={})


if __name__ == "__main__":
    unittest.main()
