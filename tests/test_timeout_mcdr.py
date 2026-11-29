import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

from nsum_bridge import installer
from nsum_bridge.mcdr_config import sync_mcdr_config


class RunTimeoutTests(unittest.TestCase):
    def test_run_timeout_kills_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            with self.assertRaises(RuntimeError):
                installer._run([sys.executable, "-c", "import time; time.sleep(10)"],
                               pathlib.Path(tmp), lambda m: None, timeout=1)
            self.assertLess(time.monotonic() - started, 8)

    def test_neoforge_installer_prefers_bmclapi(self):
        with tempfile.TemporaryDirectory() as tmp:
            installer_path = pathlib.Path(tmp) / "neoforge-installer.jar"
            installer_path.write_bytes(b"PK")
            cfg = mock.Mock(java="java", maven_mirrors=[], installer_run_timeout_seconds=600)
            with mock.patch.object(installer, "_patched_installer",
                                   side_effect=lambda p, m, l: p) as patched, \
                 mock.patch.object(installer, "_run") as run:
                installer._run_installer_with_mirrors(installer_path, pathlib.Path(tmp),
                                                      cfg, lambda m: None)
            self.assertEqual(patched.call_args[0][1],
                             "https://bmclapi2.bangbang93.com/maven")
            cmd = run.call_args[0][0]
            self.assertIn("--installServer", cmd)


class ModifyConfigTests(unittest.TestCase):
    def test_modify_mcdr_config_is_used(self):
        class FakeServer:
            def __init__(self):
                self.config = {"handler": "vanilla_handler",
                               "start_command": "echo Hello world from MCDReforged"}
                self.changes = None
            def get_mcdr_config(self):
                return self.config
            def modify_mcdr_config(self, changes):
                self.changes = changes
                self.config.update(changes)
            def save_config(self):
                raise AssertionError("save_config must not be used when modify exists")

        server = FakeServer()
        sync_mcdr_config(server, "neoforge", "neoforge", "java",
                         pathlib.Path("."), log=lambda m: None)
        self.assertEqual(server.changes["handler"], "forge_handler")
        self.assertIn("start_command", server.changes)


if __name__ == "__main__":
    unittest.main()
