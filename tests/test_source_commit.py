import pathlib
import tempfile
import unittest
from unittest import mock

from nsum_bridge.config import Config
from nsum_bridge.instance import Instance
from nsum_bridge.prepare import prepare


class SourceCommitTests(unittest.TestCase):
    def test_sync_refreshes_source_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            server = base / "server"
            server.mkdir()
            Instance(
                repo="git@example.invalid:owner/repo.git",
                branch="server-HBNS",
                git_branch="main",
                branch_type="server",
                game_version="1.21.1",
                modloader="neoforge",
                modloader_version="21.1.266",
                core="neoforge",
                source_commit="11581e9",
            ).write(server)
            cfg = Config(base, {
                "repo": "git@example.invalid:owner/repo.git",
                "server_dir": "server",
                "git_branch": "main",
                "auto_install_core": False,
            })
            with mock.patch("nsum_bridge.prepare.sync") as sync, \
                 mock.patch("nsum_bridge.prepare._remote_commit",
                            return_value="e381365835cb885234a54572e9677b6a6395a614"):
                prepare(cfg, log=lambda m: None)
            sync.assert_called_once()
            written = Instance.read(server)
            self.assertEqual(written.source_commit,
                             "e381365835cb885234a54572e9677b6a6395a614")
            self.assertEqual(written.source_git_branch, "main")


if __name__ == "__main__":
    unittest.main()
