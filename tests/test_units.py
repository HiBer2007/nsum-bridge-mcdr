import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from nsum_bridge import cores
from nsum_bridge.config import Config, DEFAULT_CONFIG
from nsum_bridge.instance import Instance, normalize_branch_type, normalize_loader
from nsum_bridge.mcdr_config import handler_for, start_command_for, sync_mcdr_config
from nsum_bridge.pluginsync import apply_plugin_folders
from nsum_bridge.gitpath import env_with_git, git_candidates, resolve_git
from nsum_bridge.prepare import prepare
from nsum_bridge.sync import build_command, describe_stage
from nsum_bridge.installer import CORE_INSTALLERS, _looks_installed, _paper_url, _pick_asset
from nsum_bridge import nsumpack


class InstanceTests(unittest.TestCase):
    def test_normalize_loader(self):
        self.assertEqual(normalize_loader("Fabric-Loader"), "fabric")
        self.assertEqual(normalize_loader("neo-forge"), "neoforge")
        self.assertEqual(normalize_loader("vanilla"), "")

    def test_branch_type(self):
        self.assertEqual(normalize_branch_type("server_only"), "server")
        self.assertEqual(normalize_branch_type("Client"), "client")
        self.assertEqual(normalize_branch_type(""), "universal")

    def test_matches(self):
        inst = Instance(game_version="1.21.1", modloader="fabric", modloader_version="0.16.9",
                        installed_game_version="1.21.1", installed_modloader="fabric",
                        installed_loader_version="0.16.9")
        self.assertTrue(inst.matches())
        inst.installed_loader_version = "0.15.11"
        self.assertFalse(inst.matches())

    def test_roundtrip_with_core(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inst = Instance(repo="r", branch="base", branch_type="server",
                            game_version="1.21.1", core="paper", core_version="123",
                            installed_game_version="1.21.1")
            inst.write(root)
            back = Instance.read(root)
            self.assertEqual(back.branch_type, "server")
            self.assertEqual(back.core, "paper")
            self.assertTrue(back.allows_plugin_servers)
            self.assertFalse(back.is_client_only)


class CoreCatalogTests(unittest.TestCase):
    def test_categories_cover_all(self):
        by_category = cores.by_category()
        self.assertIn("vanilla", by_category)
        self.assertIn("plugin", by_category)
        self.assertIn("hybrid", by_category)
        self.assertIn("proxy", by_category)
        self.assertTrue(all(c.category in by_category for c in cores.CORES))

    def test_supports_plugins(self):
        self.assertTrue(cores.supports_plugins("paper"))
        self.assertTrue(cores.supports_plugins("folia"))
        self.assertFalse(cores.supports_plugins("fabric"))
        self.assertFalse(cores.supports_plugins("velocity"))

    def test_describe(self):
        self.assertIn("Paper", cores.describe("paper"))


class HandlerTests(unittest.TestCase):
    def test_handler_mapping(self):
        self.assertEqual(handler_for("paper"), "bukkit_handler")
        self.assertEqual(handler_for("folia"), "bukkit_handler")
        self.assertEqual(handler_for("velocity"), "velocity_handler")
        self.assertEqual(handler_for("bungeecord"), "bungeecord_handler")
        self.assertEqual(handler_for("neoforge"), "forge_handler")
        self.assertEqual(handler_for("fabric"), "fabric_handler")
        self.assertEqual(handler_for("vanilla"), "vanilla_handler")
        self.assertEqual(handler_for("unknown", "fabric"), "fabric_handler")


class EffectiveCoreTests(unittest.TestCase):
    def test_vanilla_core_with_neoforge_uses_neoforge(self):
        self.assertEqual(cores.effective("vanilla", "neoforge"), "neoforge")
        self.assertEqual(cores.effective("", "NeoForge-21.1.266"), "neoforge")
        self.assertEqual(cores.effective("paper", "neoforge"), "paper")
        self.assertEqual(cores.effective("vanilla", ""), "vanilla")

    def test_start_command_for_cores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            self.assertEqual(start_command_for("vanilla", "neoforge", "java", root),
                             "bash run.sh nogui")
            self.assertIn("fabric-server-launch.jar", start_command_for("fabric", "", "java", root))
            self.assertIn("-jar server.jar", start_command_for("paper", "", "java", root))
            self.assertEqual(start_command_for("velocity", "", "/opt/java bin/java", root),
                             "'/opt/java bin/java' -jar server.jar")

    def test_sync_replaces_template_start_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")

            class FakeServer:
                def __init__(self):
                    self.config = {"handler": "vanilla_handler",
                                   "start_command": "echo Hello world from MCDReforged"}
                    self.saved = False
                def get_mcdr_config(self):
                    return self.config
                def save_config(self):
                    self.saved = True

            server = FakeServer()
            handler = sync_mcdr_config(server, "vanilla", "neoforge", "java", root,
                                       log=lambda m: None)
            self.assertEqual(handler, "forge_handler")
            self.assertEqual(server.config["handler"], "forge_handler")
            self.assertEqual(server.config["start_command"], "bash run.sh nogui")
            self.assertTrue(server.saved)

    def test_sync_keeps_custom_start_command(self):
        class FakeServer:
            def __init__(self):
                self.config = {"handler": "forge_handler", "start_command": "java -Xmx4G -jar custom.jar"}
            def get_mcdr_config(self):
                return self.config
            def save_config(self):
                pass

        server = FakeServer()
        sync_mcdr_config(server, "neoforge", "neoforge", "java", Path("."), log=lambda m: None)
        self.assertEqual(server.config["start_command"], "java -Xmx4G -jar custom.jar")

class PluginFolderTests(unittest.TestCase):
    def test_maps_plugin_config_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "plugin" / "EssentialsX" / "config.yml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("x: 1", encoding="utf-8")
            names = apply_plugin_folders(root, log=lambda m: None)
            self.assertEqual(names, ["EssentialsX"])
            self.assertTrue((root / "plugins" / "EssentialsX" / "config.yml").is_file())
            self.assertFalse((root / "plugin").exists())

    def test_no_plugin_folder_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(apply_plugin_folders(Path(tmp), log=lambda m: None), [])


class AssetPickTests(unittest.TestCase):
    def test_pick_asset_filters_sources_and_matches_mc(self):
        assets = [
            ("1.21.1-1.0", "arclight-forge-1.21.1-1.0.4.jar", "http://a"),
            ("1.21.1-1.0", "arclight-forge-1.21.1-1.0.4-sources.jar", "http://b"),
            ("1.20.1-1.0", "arclight-forge-1.20.1-1.0.0.jar", "http://c"),
        ]
        self.assertEqual(_pick_asset(assets, "1.21.1", ("arclight", "forge")), "http://a")
        with self.assertRaises(RuntimeError):
            _pick_asset(assets, "1.19.2", ("arclight", "forge"))

    def test_every_core_has_installer(self):
        for core in cores.CORES:
            self.assertIn(core.id, CORE_INSTALLERS)

class GitPathTests(unittest.TestCase):
    def test_candidate_order(self):
        runtime = Path(tempfile.mkdtemp()) / "NeoServerUpdateModpack.exe"
        paths = [Path(p) for p in git_candidates(runtime)]
        self.assertEqual(paths[0].parts[-3:], ("git", "bin", "git.exe"))
        self.assertEqual(paths[1].parts[-4:], ("git", "mingw64", "bin", "git.exe"))
        self.assertEqual(paths[2].parts[-4:], ("git", "ucrt64", "bin", "git.exe"))
        self.assertEqual(paths[3].parts[-3:], ("git", "cmd", "git.exe"))

    def test_env_prepends_git_dir(self):
        git = Path(tempfile.mkdtemp()) / "tools/git/mingw64/bin/git.exe"
        env = env_with_git(git, {"PATH": "C:/Windows"})
        self.assertTrue(env["PATH"].startswith(str(git.parent)))

    def test_bad_override_returns_none(self):
        self.assertIsNone(resolve_git(Path(tempfile.mkdtemp()), "Z:/no/such/git.exe"))

class SyncAndInstallTests(unittest.TestCase):
    def test_build_command(self):
        runtime = Path(tempfile.mkdtemp()) / "NeoServerUpdateModpack"
        server = Path(tempfile.mkdtemp()) / "mc"
        cmd = build_command(runtime, "git@x/y.git", "base", "main", server)
        self.assertEqual(cmd[:4], [str(runtime), "exec", "build", "--repo"])
        self.assertEqual(cmd[-4:], ["--format", "hmcl", "--export", str(server)])

    def test_build_command_repo_selection(self):
        runtime = Path(tempfile.mkdtemp()) / "NeoServerUpdateModpack"
        server = Path(tempfile.mkdtemp()) / "mc"
        cmd = build_command(runtime, "https://x/y.git", "base", "main", server,
                            repo_preference="ssh", repo_timeout_seconds=30)
        self.assertIn("--repo-preference", cmd)
        self.assertEqual(cmd[cmd.index("--repo-preference") + 1], "ssh")
        self.assertIn("--repo-timeout", cmd)
        self.assertEqual(cmd[cmd.index("--repo-timeout") + 1], "30")

    def test_config_repo_selection(self):
        cfg = Config(base_dir=Path(tempfile.mkdtemp()), raw={
            "repo_preference": "https", "repo_timeout_seconds": "45"})
        self.assertEqual(cfg.repo_preference, "https")
        self.assertEqual(cfg.repo_timeout_seconds, 45)
        bad = Config(base_dir=Path(tempfile.mkdtemp()), raw={
            "repo_preference": "unknown", "repo_timeout_seconds": "bad"})
        self.assertEqual(bad.repo_preference, "auto")
        self.assertEqual(bad.repo_timeout_seconds, 0)

    def test_velocity_version_and_build_selection(self):
        with mock.patch("nsum_bridge.installer._get_json") as get_json:
            get_json.side_effect = [
                {"versions": ["1.20.1", "1.21.1"]},
                {"builds": [{"build": 100}, {"build": 101}]},
            ]
            url = _paper_url("velocity", "1.21.1", "100", lambda m: None)
            self.assertIn("/versions/1.21.1/builds/100/", url)
            self.assertIn("velocity-1.21.1-100.jar", url)

    def test_proxy_missing_version_falls_back(self):
        with mock.patch("nsum_bridge.installer._get_json") as get_json:
            messages = []
            get_json.side_effect = [
                {"versions": ["1.20.1", "1.21.1"]},
                {"builds": [{"build": 101}]},
            ]
            url = _paper_url("velocity", "1.19.4", "", messages.append)
            self.assertIn("/versions/1.21.1/", url)
            self.assertTrue(any("回退" in message for message in messages))

    def test_looks_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(_looks_installed(root, "paper"))
            (root / "server.jar").write_bytes(b"x")
            self.assertTrue(_looks_installed(root, "paper"))


class NsumPackTests(unittest.TestCase):
    def _pack(self, root: Path, manifest: dict, files: dict) -> Path:
        archive = root / "pack.nsumpack"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("nsum.index.json", json.dumps(manifest))
            for name, data in files.items():
                zf.writestr(name, data)
        return archive

    def test_embedded_install_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = b'{"hello": "world"}'
            sha = hashlib.sha256(content).hexdigest()
            manifest = {
                "name": "Server Pack", "version": "1.2.3", "pack_format": 3,
                "gameVersion": "1.21.1", "modloader": "neoforge",
                "modloaderVersion": "21.1.209", "core": "neoforge",
                "instance": {"branch": "server", "branchType": "server",
                             "gitBranch": "main", "repo": "git@example/repo.git"},
                "repository": {"urls": [
                    {"type": "ssh", "url": "git@example/repo.git"},
                    {"type": "https", "url": "https://example/repo.git"}]},
                "embedded": [{"path": "config/server.toml", "sha256": sha}],
            }
            archive = self._pack(root, manifest, {"overrides/config/server.toml": content})
            server = root / "server"
            result = nsumpack.install(archive, server, log=lambda m: None)
            self.assertEqual(result.files, 1)
            self.assertEqual((server / "config/server.toml").read_bytes(), content)
            self.assertEqual(result.instance.repo_urls[0], "git@example/repo.git")
            self.assertEqual(result.instance.pack_format, 3)
            self.assertEqual(result.instance.modloader, "neoforge")
            cache = root / ".nsum" / "cache" / "files" / sha
            self.assertTrue(cache.is_file())

    def test_legacy_overrides_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = {"name": "Legacy", "instance": {"branch": "base", "branchType": "server"}}
            archive = self._pack(root, manifest, {
                "overrides/config/a.txt": b"a",
                "overrides/../outside.txt": b"bad",
            })
            server = root / "server"
            result = nsumpack.install(archive, server, log=lambda m: None)
            self.assertEqual((server / "config/a.txt").read_bytes(), b"a")
            self.assertFalse((root / "outside.txt").exists())

    def test_embedded_traversal_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = {
                "name": "Bad", "instance": {"branch": "base"},
                "embedded": [{"path": "../outside.txt", "sha256": ""}],
            }
            archive = self._pack(root, manifest, {"overrides/../outside.txt": b"bad"})
            server = root / "server"
            result = nsumpack.install(archive, server, log=lambda m: None)
            self.assertTrue(result.warnings)
            self.assertFalse((root / "outside.txt").exists())


class PrepareTests(unittest.TestCase):
    def _config(self, tmp, repo="git@x/y.git"):
        raw = dict(DEFAULT_CONFIG)
        raw.update({"repo": repo, "server_dir": "server"})
        return Config(base_dir=Path(tmp), raw=raw)

    def test_client_only_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp)
            Instance(repo=cfg.repo, branch_type="client").write(cfg.server_dir)
            with self.assertRaises(RuntimeError):
                prepare(cfg, log=lambda m: None)

    def test_plugin_server_requires_server_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp)
            Instance(repo=cfg.repo, branch_type="universal", game_version="1.21.1",
                     core="paper", modloader="").write(cfg.server_dir)
            with mock.patch("nsum_bridge.prepare.sync", return_value=None):
                with self.assertRaises(RuntimeError):
                    prepare(cfg, log=lambda m: None)

    def test_prepare_imports_nsumpack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "server.nsumpack"
            manifest = {
                "name": "Packed", "gameVersion": "1.21.1", "modloader": "neoforge",
                "modloaderVersion": "21.1.209", "instance": {
                    "branch": "server", "branchType": "server", "repo": "https://example/repo.git"}}
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("nsum.index.json", json.dumps(manifest))
                zf.writestr("overrides/config/a.txt", b"a")
            raw = dict(DEFAULT_CONFIG)
            raw.update({"nsumpack": str(archive), "nsumpack_install": "always",
                        "server_dir": "server"})
            cfg = Config(base_dir=root, raw=raw)
            with mock.patch("nsum_bridge.prepare.ensure_core", return_value=True), \
                 mock.patch("nsum_bridge.prepare.sync", return_value=None) as sync_mock:
                prepare(cfg, log=lambda m: None)
            self.assertEqual((cfg.server_dir / "config/a.txt").read_bytes(), b"a")
            self.assertEqual(sync_mock.call_args[0][0].repo, "https://example/repo.git")
            instance = Instance.read(cfg.server_dir)
            self.assertIsNotNone(instance)
            self.assertEqual(instance.modloader, "neoforge")
            self.assertEqual(instance.branch_type, "server")

    def test_prepare_syncs_and_installs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._config(tmp)
            Instance(repo=cfg.repo, branch_type="server", game_version="1.21.1",
                     modloader="fabric", modloader_version="0.16.9").write(cfg.server_dir)
            with mock.patch("nsum_bridge.prepare.ensure_core", return_value=True) as core, \
                 mock.patch("nsum_bridge.prepare.sync", return_value=None) as sync_mock:
                result = prepare(cfg, log=lambda m: None)
            core.assert_called_once()
            sync_mock.assert_called_once()
            self.assertTrue(result.installed)
            self.assertTrue(result.synced)


if __name__ == "__main__":
    unittest.main()
