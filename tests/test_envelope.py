import unittest

from scryer.core import envelope as env


class Envelope(unittest.TestCase):
    def test_minimal_shape(self):
        out = env.envelope([1], source="wow.db", verified="measured", build="1.60.1.70959")
        self.assertEqual(out, {"build": "1.60.1.70959", "source": "wow.db",
                               "verified": "measured", "data": [1]})

    def test_optional_keys_only_when_set(self):
        out = env.envelope(None, source="s", verified="source-read", truncated=True,
                           notes=["n"], next_step="fix it")
        self.assertIs(out["truncated"], True)
        self.assertEqual(out["notes"], ["n"])
        self.assertEqual(out["next_step"], "fix it")
        self.assertIsNone(out["build"])
        bare = env.envelope(None, source="s", verified="unverified")
        for key in ("truncated", "notes", "next_step"):
            self.assertNotIn(key, bare)

    def test_rejects_bad_evidence_and_missing_source(self):
        with self.assertRaises(ValueError):
            env.envelope(1, source="s", verified="yes")
        with self.assertRaises(ValueError):
            env.envelope(1, source="", verified="measured")


class Caps(unittest.TestCase):
    def test_cap_rows(self):
        rows = list(range(5))
        self.assertEqual(env.cap_rows(rows, 3), ([0, 1, 2], True))
        self.assertEqual(env.cap_rows(rows, 5), (rows, False))
        self.assertEqual(env.cap_rows(rows, 3, full=True), (rows, False))

    def test_cap_field(self):
        self.assertEqual(env.cap_field("abcdef", 4), ("abc" + env.ELLIPSIS, True))
        self.assertEqual(env.cap_field("abcd", 4), ("abcd", False))
        self.assertEqual(env.cap_field(12345678, 4), (12345678, False))
        self.assertEqual(env.cap_field("abcdef", 4, full=True), ("abcdef", False))

    def test_cap_table_dicts_lists_tuples(self):
        rows = [{"a": "x" * 10, "b": 1}, ["y" * 10, 2], ("z" * 10,), "w" * 10, {"a": "ok"}]
        out, cut = env.cap_table(rows, max_rows=4, max_field=5)
        self.assertTrue(cut)
        self.assertEqual(len(out), 4)
        self.assertEqual(out[0], {"a": "xxxx" + env.ELLIPSIS, "b": 1})
        self.assertEqual(out[1], ["yyyy" + env.ELLIPSIS, 2])
        self.assertEqual(out[2], ("zzzz" + env.ELLIPSIS,))
        self.assertEqual(out[3], "wwww" + env.ELLIPSIS)

    def test_cap_table_field_cut_alone_sets_truncated(self):
        out, cut = env.cap_table([{"a": "x" * 10}], max_rows=10, max_field=5)
        self.assertTrue(cut)
        out, cut = env.cap_table([{"a": "x" * 10}], max_rows=10, max_field=5, full=True)
        self.assertFalse(cut)
        self.assertEqual(out, [{"a": "x" * 10}])

    def test_defaults(self):
        self.assertEqual(env.MAX_ROWS, 100)
        self.assertEqual(env.MAX_FIELD, 300)


if __name__ == "__main__":
    unittest.main()
