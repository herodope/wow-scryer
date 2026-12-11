import unittest
from unittest import mock

from scryer.core import doctor


class Elevation(unittest.TestCase):
    def check(self, elevated):
        r = doctor.Report()
        with mock.patch.object(doctor, "is_elevated", return_value=elevated):
            doctor.check_elevation(r)
        self.assertEqual(len(r.checks), 1)
        return r.checks[0]

    def test_elevated_warns(self):
        c = self.check(True)
        self.assertEqual((c.name, c.status), ("elevation", "warn"))
        self.assertIn("administrator", c.detail)
        self.assertEqual(c.data, {"elevated": True})

    def test_not_elevated_is_ok(self):
        c = self.check(False)
        self.assertEqual(c.status, "ok")
        self.assertEqual(c.data, {"elevated": False})

    def test_unknown_is_skip_not_ok(self):
        self.assertEqual(self.check(None).status, "skip")

    def test_is_elevated_answers_or_says_unknown(self):
        self.assertIn(doctor.is_elevated(), (True, False, None))
        with mock.patch("ctypes.windll", create=True) as windll:
            windll.shell32.IsUserAnAdmin.side_effect = OSError
            self.assertIsNone(doctor.is_elevated())


if __name__ == "__main__":
    unittest.main()
