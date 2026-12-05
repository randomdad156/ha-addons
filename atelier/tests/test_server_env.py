"""The add-on reads SUPERVISOR_TOKEN and TZ from s6's container environment when its own is empty."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402


class ContainerEnvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s6 = os.path.join(self.tmp, "container_environment")
        os.makedirs(self.s6)
        for name, value in (("SUPERVISOR_TOKEN", "tok\n"), ("TZ", "Europe/Bucharest")):
            with open(os.path.join(self.s6, name), "w", encoding="utf-8") as f:
                f.write(value)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_variables_come_from_s6(self):
        env = {}
        found = server.load_container_env(env, (os.path.join(self.tmp, "nope"), self.s6))
        self.assertEqual(env, {"SUPERVISOR_TOKEN": "tok", "TZ": "Europe/Bucharest"})
        self.assertEqual(found, {"SUPERVISOR_TOKEN": self.s6, "TZ": self.s6})

    def test_existing_variables_are_kept(self):
        env = {"SUPERVISOR_TOKEN": "mine"}
        found = server.load_container_env(env, (self.s6,))
        self.assertEqual(env["SUPERVISOR_TOKEN"], "mine")
        self.assertEqual(found["SUPERVISOR_TOKEN"], "environment")

    def test_nothing_found(self):
        env = {}
        self.assertEqual(server.load_container_env(env, (os.path.join(self.tmp, "nope"),)), {})
        self.assertEqual(env, {})


if __name__ == "__main__":
    unittest.main()
