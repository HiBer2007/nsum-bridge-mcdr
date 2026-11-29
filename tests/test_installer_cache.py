import pathlib
import tempfile
import unittest
from unittest import mock

from nsum_bridge import installer


def _valid_jar(path: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"PK" + b"0" * 60000)


class InstallerCacheTests(unittest.TestCase):
    def test_existing_cache_is_used_without_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = pathlib.Path(tmp) / "server"
            target = server.parent / ".nsum" / "cache" / "neoforge-21.1.266-installer.jar"
            _valid_jar(target)
            with mock.patch.object(installer, "_download") as download:
                result = installer._ensure_installer(["https://example.invalid/a.jar"],
                                                     target, mock.Mock(), lambda m: None)
            self.assertEqual(result, target)
            download.assert_not_called()

    def test_invalid_cache_falls_back_to_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = pathlib.Path(tmp) / "server"
            target = server.parent / ".nsum" / "cache" / "neoforge-21.1.266-installer.jar"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"not a zip")
            calls = []

            def fake_download(url, dest, log, **kwargs):
                calls.append(url)
                _valid_jar(dest)
                return dest

            with mock.patch.object(installer, "_download", side_effect=fake_download):
                installer._ensure_installer(["https://official/a.jar", "https://mirror/a.jar"],
                                            target, mock.Mock(), lambda m: None)
            self.assertEqual(calls, ["https://official/a.jar"])
            self.assertTrue(installer._installer_ok(target))

    def test_mirror_used_when_official_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = pathlib.Path(tmp) / "server"
            target = server.parent / ".nsum" / "cache" / "neoforge-21.1.266-installer.jar"
            calls = []

            def fake_download(url, dest, log, **kwargs):
                calls.append(url)
                if "official" in url:
                    raise OSError("timeout")
                _valid_jar(dest)
                return dest

            with mock.patch.object(installer, "_download", side_effect=fake_download):
                installer._ensure_installer(["https://official/a.jar", "https://mirror/a.jar"],
                                            target, mock.Mock(), lambda m: None)
            self.assertEqual(calls, ["https://official/a.jar", "https://mirror/a.jar"])
            self.assertTrue(installer._installer_ok(target))

    def test_neoforge_uses_local_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = pathlib.Path(tmp) / "server"
            server.mkdir()
            target = server.parent / ".nsum" / "cache" / "neoforge-21.1.266-installer.jar"
            _valid_jar(target)
            instance = mock.Mock(modloader_version="21.1.266")
            config = mock.Mock(java="java", installer_mirrors=[])
            with mock.patch.object(installer, "_run") as run:
                installer.install_neoforge(instance, server, config, lambda m: None)
            run.assert_called_once()
            self.assertIn(str(target), run.call_args[0][0])
